"""Decide whether a Bash command counts as running a configured verify command.

A passing exit code only proves something if it belongs to the verify
command and the verify command really ran the suite.  Everything here is an
ALLOW-list: a form counts only if every word in it is known to keep the
test command's exit code and the full suite.  Anything else does not count,
and Claude is told why (every rejection of a command that looks like a test
run carries a reason).

Accepted, per tool (the lists are the constants below; the session note
Claude gets is generated from the same constants, see describe()):

- the configured `run` (or an `also_accept` alternative), on its own;
  `python`, `python3` and `python3.N` are the same interpreter word;
- extra arguments from a per-tool list (report, coverage, parallelism,
  warning and output flags), plus directory arguments listed in the
  entry's `test_dirs`, plus the entry's own `allow_flags`;
- equivalent launchers: `<venv>/bin/pytest`, `<venv>/bin/python -m ...`
  (venv = .venv, venv or env inside the project), `coverage run -m
  pytest|unittest`, `tox [-e ENV]` for a Python test entry when the folder
  has a tox config, `npx|pnpm|yarn jest` / `npx|pnpm|yarn vitest run` for a
  package.json whose `test` script is that runner, `cargo nextest run` for
  `cargo test`;
- go/cargo/make flags in any position around the configured arguments;
- `VAR=value` prefixes only for CI, NODE_ENV, FORCE_COLOR, NO_COLOR,
  PYTHONUNBUFFERED, PYTHONDONTWRITEBYTECODE; `timeout <duration>`;
- output redirects (`2>&1`, `> file`);
- a chain joined by `&&` whose other parts are `cd <folder inside the
  project>`, `source <venv>/bin/activate`, or other configured verify
  commands;
- a pipe into `tail`, `tee` or `cat` ONLY after `set -o pipefail;` (or
  `&&`).  Without pipefail bash returns the LAST command's status, so
  `pytest | tail` exits 0 when tests fail.  `head` is refused even with
  pipefail: it stops reading early, which can kill the run.

Each accepted form is run for real against a failing suite in
tests/test_real_exit_codes.py where the tool is installed; forms for tools
that are not installed on the development machine (go, cargo, make, pnpm,
yarn) are covered by matcher tests only.

This is a heuristic, not a shell interpreter.  It errs towards NOT counting
a run; the cost of that is one extra test run, not a false "verified".
Known gaps (see README): it trusts the executables and scripts themselves
(a rewritten `scripts.test`, a `conftest.py` that skips everything, a fake
`python3` earlier on PATH, an edited `.venv/bin/pytest` or `tox.ini`).
The gate flags edits to those files on the receipt (harness changes).

Notes never repeat the command line as typed (it may hold secrets, L1):
they name the configured command and at most one offending argument, with
any `=value` part removed.
"""
from __future__ import annotations

import fnmatch
import json
import os
import re
import shlex

TOP_BAD = {"||", ";", "&", ";;", "(", ")", "&;", ";&", ";;&"}
PIPES = {"|", "|&"}
REDIRECTS = {">", ">>", "<", ">&", "&>", "<&", ">|", "&>>", "<<", "<<<"}

ALLOWED_ENV = ("CI", "NODE_ENV", "FORCE_COLOR", "NO_COLOR", "PYTHONUNBUFFERED", "PYTHONDONTWRITEBYTECODE")
PREFIX_COMMANDS = {"env", "command", "exec", "nice", "nohup", "sudo", "builtin", "stdbuf", "xargs", "time",
                   "eval", "source", ".", "bash", "sh", "zsh"}
PY_RX = re.compile(r"python(?:3(?:\.\d+)?)?")
VENV_DIRS = (".venv", "venv", "env")
VENV_RX = re.compile(r"(?:\./)?(%s)/bin/([A-Za-z0-9_.-]+)" % "|".join(re.escape(d) for d in VENV_DIRS))
PMS = ("npm", "pnpm", "yarn", "bun")
TEST_WORDS = {"pytest", "unittest", "jest", "vitest", "mocha", "tox", "nox", "nextest"}

# ---- pytest
PYTEST_FLAGS = {"-q", "--quiet", "-v", "--verbose", "-x", "--exitfirst", "-s", "--capture=no", "--no-header",
                "--strict-markers", "-pno:cacheprovider", "-l", "--showlocals", "--no-cov", "--cov-branch",
                "--no-cov-on-fail", "--disable-warnings", "--disable-pytest-warnings", "--strict-config"}
PYTEST_SAFE_PLUGINS = ("cacheprovider", "randomly", "random_order", "warnings", "cov", "xdist", "sugar",
                       "rerunfailures", "flaky", "html", "metadata", "json-report", "pretty")
_PLUG = "|".join(re.escape(p) for p in PYTEST_SAFE_PLUGINS)
PYTEST_RX = [re.compile(r"-[qvxs]+"), re.compile(r"-r[fEsxXpPaAwN]+"),
             re.compile(r"--tb=(?:auto|long|short|line|native|no)"), re.compile(r"--color=(?:yes|no|auto)"),
             re.compile(r"--durations=\d+"), re.compile(r"--maxfail=\d+"),
             re.compile(r"--cov=\S+"), re.compile(r"--cov-report=\S+"), re.compile(r"--cov-config=\S+"),
             re.compile(r"--cov-fail-under=\d+(?:\.\d+)?"),
             re.compile(r"-n(?:auto|logical|\d+)"), re.compile(r"--numprocesses=(?:auto|logical|\d+)"),
             re.compile(r"--dist=(?:load|loadscope|loadfile|loadgroup|worksteal|no)"),
             re.compile(r"-W\S+"), re.compile(r"--pythonwarnings=\S+"),
             re.compile(r"--junit-?xml=\S+"), re.compile(r"-pno:(?:%s)" % _PLUG)]
PYTEST_VALUED = {"--tb": re.compile(r"auto|long|short|line|native|no"), "--color": re.compile(r"yes|no|auto"),
                 "--durations": re.compile(r"\d+"), "--maxfail": re.compile(r"\d+"),
                 "-p": re.compile(r"no:(?:%s)" % _PLUG), "-n": re.compile(r"auto|logical|\d+"),
                 "--numprocesses": re.compile(r"auto|logical|\d+"), "-W": re.compile(r"[^-]\S*"),
                 "--pythonwarnings": re.compile(r"[^-]\S*"), "--cov-report": re.compile(r"[^-]\S*"),
                 "--junitxml": re.compile(r"[^-]\S*"), "--junit-xml": re.compile(r"[^-]\S*"),
                 "--dist": re.compile(r"load|loadscope|loadfile|loadgroup|worksteal|no")}
# shown to Claude; each is checked against the matcher by a test
PYTEST_EXAMPLES = ["-q", "-v", "-x", "-s", "-ra", "--tb=short", "--cov", "--cov=src", "--no-cov", "-n auto",
                   "-n 4", "-W error", "--disable-warnings", "-p no:randomly", "--maxfail=1", "--durations=10"]
PYTEST_NOT = "-k, -m, --lf/--last-failed, --sw, --deselect, --ignore, -o/--override-ini, -c, test file or test id " \
             "arguments, folders not in test_dirs"

# ---- unittest
UNITTEST_FLAGS = {"-v", "--verbose", "-q", "--quiet", "-b", "--buffer", "-f", "--failfast", "-c", "--catch",
                  "--locals"}
UNITTEST_EXAMPLES = ["-v", "-q", "-b", "-f"]

# ---- coverage run (before -m)
COVERAGE_FLAGS = {"--branch", "-p", "--parallel-mode", "-a", "--append"}
COVERAGE_RX = [re.compile(r"--(?:source|rcfile|data-file|concurrency|context)=\S+")]
COVERAGE_VALUED = {"--source", "--rcfile", "--data-file", "--concurrency", "--context"}

# ---- node
NODE_REPORTERS = re.compile(r"spec|tap|dot|junit")
NPM_FLAGS = {"--silent", "-s"}
# pnpm runs `pnpm <name>` as `pnpm run <name>` when <name> is a package.json
# script and not one of its own commands (F11: `pnpm typecheck`).  Only
# rewritten when the script exists, so a built-in is never mistaken for one.
PNPM_BUILTINS = {"add", "install", "i", "update", "up", "upgrade", "remove", "rm", "uninstall", "un", "link", "ln",
                 "unlink", "import", "rebuild", "rb", "prune", "fetch", "patch", "patch-commit", "patch-remove",
                 "audit", "list", "ls", "ll", "la", "outdated", "why", "licenses", "exec", "run", "dlx", "create",
                 "publish", "pack", "store", "root", "bin", "env", "setup", "server", "config", "c", "get", "set",
                 "deploy", "doctor", "init", "help", "approve-builds", "ignored-builds", "self-update", "sbom",
                 "view", "info", "show", "version", "cat-file", "cat-index", "find-hash", "dedupe", "catalog",
                 "test", "t", "start", "restart", "stop"}
NPM_LOGLEVEL = re.compile(r"silent|error|warn|info|notice")
JEST_FLAGS = {"--ci", "--runInBand", "-i", "--coverage", "--silent", "--verbose", "--colors", "--no-colors",
              "--no-cache", "--detectOpenHandles", "--forceExit", "--logHeapUsage", "--useStderr",
              "--watchAll=false", "--no-watchman"}
JEST_RX = [re.compile(r"--maxWorkers=\S+"), re.compile(r"--testTimeout=\d+"), re.compile(r"-w=?\d+"),
           re.compile(r"--coverageReporters=\S+"), re.compile(r"--reporters=\S+")]
VITEST_FLAGS = {"--run", "--coverage", "--silent", "--no-color", "--no-file-parallelism", "--no-watch"}
VITEST_RX = [re.compile(r"--reporter=\S+"), re.compile(r"--maxWorkers=\d+"), re.compile(r"--coverage\.\S+")]
JEST_EXAMPLES = ["--ci", "--runInBand", "--coverage", "--silent"]
VITEST_EXAMPLES = ["--run", "--coverage", "--silent"]
NODE_NOT = "-t/--testNamePattern, test file or folder arguments, --testPathPattern, --onlyChanged, --changedSince, " \
           "--passWithNoTests, --watch"

# ---- go / cargo / make / tox
GO_FLAGS = {"-v", "-race", "-cover", "-failfast", "-json", "-x"}
GO_RX = [re.compile(r"-count=\d+"), re.compile(r"-cover(?:mode|profile|pkg)=\S+"), re.compile(r"-timeout=\S+"),
         re.compile(r"-p=\d+"), re.compile(r"-parallel=\d+"), re.compile(r"-shuffle=(?:on|off|\d+)")]
GO_VALUED = {"-count": re.compile(r"\d+"), "-covermode": re.compile(r"set|count|atomic"),
             "-coverprofile": re.compile(r"[^-]\S*"), "-timeout": re.compile(r"[^-]\S*"),
             "-p": re.compile(r"\d+"), "-parallel": re.compile(r"\d+")}
GO_EXAMPLES = ["-v", "-race", "-count=1", "-cover"]
GO_NOT = "-run, -skip, -short, -list, -c, -exec, -args, -vet=off, other package patterns"
CARGO_FLAGS = {"-q", "--quiet", "-v", "--verbose", "--all", "--workspace", "--all-features", "--all-targets",
               "--locked", "--frozen", "--offline", "--release", "--no-fail-fast"}
CARGO_RX = [re.compile(r"-j\d+"), re.compile(r"--jobs=\d+"), re.compile(r"--color=(?:auto|always|never)")]
CARGO_VALUED = {"-j": re.compile(r"\d+"), "--jobs": re.compile(r"\d+"), "--color": re.compile(r"auto|always|never")}
CARGO_HARNESS_FLAGS = {"--nocapture", "--show-output", "-q", "--quiet", "--include-ignored"}
CARGO_HARNESS_RX = [re.compile(r"--test-threads=\d+"), re.compile(r"--color=(?:auto|always|never)")]
NEXTEST_FLAGS = {"--workspace", "--all", "--all-features", "--no-fail-fast", "--cargo-quiet", "--locked",
                 "--release", "-v", "--verbose"}
CARGO_EXAMPLES = ["-q", "--all", "--workspace", "--all-features", "-- --nocapture"]
CARGO_NOT = "test name filters (also after --), --lib/--bins/--test/--doc, --no-run, --ignored, --exact, --skip, " \
            "-p/--package, nextest -E/--profile"
MAKE_FLAGS = {"-s", "--silent", "--quiet", "-k", "--keep-going", "--no-print-directory", "-w"}
MAKE_RX = [re.compile(r"-j\d*"), re.compile(r"--jobs(?:=\d+)?")]
MAKE_VALUED = {"-j": re.compile(r"\d+"), "--jobs": re.compile(r"\d+")}
MAKE_EXAMPLES = ["-s", "-j4"]
MAKE_NOT = "-n/--dry-run, -i/--ignore-errors, -q, -t, VAR=value arguments, other targets, -C/-f"
TOX_FLAGS = {"-q", "-qq", "-v", "-vv", "-r", "--recreate"}
TOX_VALUED = {"-e": re.compile(r"[A-Za-z0-9_.,-]+")}
TOX_NOT = "positional arguments after `--` (they reach the test command and can filter it)"


def _tokens(command: str):
    lex = shlex.shlex(command, posix=True, punctuation_chars=True)
    lex.whitespace_split = True
    lex.commenters = ""
    return list(lex)


def safe_arg(tok) -> str:
    """An argument as it may appear in a note: no `=value` part, no long or
    odd strings, nothing that is not printable (L1)."""
    tok = str(tok)
    if "=" in tok:
        tok = tok.split("=", 1)[0] + "=..."
    if not re.fullmatch(r"[A-Za-z0-9_./:@,+-]{1,48}(?:=\.\.\.)?", tok):
        return "<argument>"
    return tok


def _strip_redirects(seg: list) -> list:
    out, skip = [], False
    for tok in seg:
        if skip:
            skip = False
            continue
        if tok in REDIRECTS:
            if out and out[-1].isdigit():
                out.pop()  # "2>&1": the fd number before the operator
            skip = True
            continue
        out.append(tok)
    return out


def _strip_prefixes(seg: list):
    """Drop allowed `VAR=value` assignments and `timeout <duration>`.
    Returns (rest, problem)."""
    i, problem = 0, ""
    while i < len(seg):
        tok = seg[i]
        m = re.match(r"([A-Za-z_][A-Za-z0-9_]*)=", tok)
        if m:
            if m.group(1) not in ALLOWED_ENV:
                problem = ("the environment variable %s before the command is not accepted (it can change what the "
                           "test run does); only %s are" % (safe_arg(m.group(1)), ", ".join(ALLOWED_ENV)))
            i += 1
            continue
        if tok == "timeout" and i + 1 < len(seg) and re.fullmatch(r"\d+(?:\.\d+)?[smhd]?", seg[i + 1]):
            i += 2
            continue
        if tok in PREFIX_COMMANDS:
            problem = ("`%s` before the command is not accepted (it can change the environment or the program "
                       "that runs)" % tok)
            i += 1
            continue
        break
    return seg[i:], problem


def _split(toks: list, ops: set) -> list:
    out, cur = [], []
    for t in toks:
        if t in ops:
            out.append(cur)
            cur = []
        else:
            cur.append(t)
    out.append(cur)
    return out


def _real(here: str, d: str) -> str:
    return os.path.realpath(d if os.path.isabs(d) else os.path.join(here, d))


def _inside(path: str, root: str) -> bool:
    try:
        return os.path.commonpath([path, root]) == root
    except ValueError:
        return False


def _eq(c: str, h: str) -> bool:
    """Token equality, with python/python3/python3.N as one word."""
    return c == h or (PY_RX.fullmatch(c) is not None and PY_RX.fullmatch(h) is not None)


def _prefix(head: list, ctoks: list) -> bool:
    return len(head) >= len(ctoks) and all(_eq(c, h) for c, h in zip(ctoks, head))


def _tool_kind(ctoks: list) -> str:
    if "pytest" in ctoks:
        return "pytest"
    if "unittest" in ctoks and "-m" in ctoks:
        return "unittest"
    if ctoks and os.path.basename(ctoks[0]) == "node" and "--test" in ctoks:
        return "node-test"
    if ctoks and ctoks[0] in PMS:
        return "npm"
    if ctoks[:2] == ["go", "test"]:
        return "go"
    if ctoks[:2] == ["cargo", "test"]:
        return "cargo"
    if ctoks and ctoks[0] == "make":
        return "make"
    return "other"


def _pkg_scripts(here: str) -> dict:
    try:
        with open(os.path.join(here, "package.json"), encoding="utf-8") as fh:
            pkg = json.load(fh)
    except (OSError, ValueError):
        return {}
    s = pkg.get("scripts") if isinstance(pkg, dict) else None
    return s if isinstance(s, dict) else {}


def _pnpm_short(name: str, here: str) -> bool:
    """Is `pnpm <name>` the same as `pnpm run <name>` here?"""
    return bool(name) and not name.startswith("-") and name not in PNPM_BUILTINS and name in _pkg_scripts(here)


def _read_test_script(here: str):
    """(runner, ok) from package.json scripts.test in `here`: runner is
    'jest' or 'vitest' when the script is that runner with only flags that
    keep the full suite, else None."""
    try:
        with open(os.path.join(here, "package.json"), encoding="utf-8") as fh:
            pkg = json.load(fh)
        script = ((pkg.get("scripts") or {}).get("test") or "").strip()
        toks = _tokens(script)
    except (OSError, ValueError, AttributeError):
        return None
    if not toks or toks[0] not in ("jest", "vitest"):
        return None
    runner, rest = toks[0], toks[1:]
    if runner == "vitest" and rest[:1] == ["run"]:
        rest = rest[1:]
    if all(_runner_flag_ok(runner, t) for t in rest):
        return runner
    return None


def _runner_flag_ok(runner: str, tok: str) -> bool:
    if runner == "jest":
        return tok in JEST_FLAGS or any(rx.fullmatch(tok) for rx in JEST_RX)
    if runner == "vitest":
        return tok in VITEST_FLAGS or any(rx.fullmatch(tok) for rx in VITEST_RX)
    return False


def _tox_config(here: str) -> bool:
    if os.path.isfile(os.path.join(here, "tox.ini")) or os.path.isfile(os.path.join(here, "tox.toml")):
        return True
    try:
        with open(os.path.join(here, "pyproject.toml"), encoding="utf-8", errors="replace") as fh:
            return "[tool.tox" in fh.read(256 * 1024)
    except OSError:
        return False


class _Extra:
    """Walk the extra arguments of one matched command."""

    def __init__(self, extra, entry, root, here, kind):
        self.extra, self.entry, self.root, self.here, self.kind = extra, entry, root, here, kind
        self.user = [p for p in entry.get("allow_flags") or [] if isinstance(p, str)]
        self.ctoks = []

    def user_ok(self, tok):
        return any(fnmatch.fnmatchcase(tok, p) for p in self.user)

    def is_test_dir(self, d):
        full = _real(self.here, d)
        if full == self.here:
            return True
        return any(full == _real(self.root, td) for td in self.entry.get("test_dirs") or [] if isinstance(td, str))

    def dir_reason(self, tok):
        tds = [td for td in self.entry.get("test_dirs") or [] if isinstance(td, str)]
        shown = safe_arg(tok) if os.path.exists(_real(self.here, tok)) or "/" in tok else "<argument>"
        return ("the argument '%s' is not one of this command's test_dirs (%s), so it may run only part of the "
                "suite; if that folder holds all the tests, the user can add it to \"test_dirs\" in "
                ".donereceipt.json" % (shown, ", ".join(tds) or "none configured"))

    def flag_reason(self, tok):
        return ("`%s` is not on the list of %s arguments DoneReceipt accepts (it may skip tests, or not run them "
                "at all); if it is safe, the user can add it to \"allow_flags\"" % (safe_arg(tok), self.kind))

    def check(self, policy):
        if policy == "any":
            return True, ""
        if policy == "none":
            return (not self.extra), ("extra arguments are not accepted for this command" if self.extra else "")
        fn = getattr(self, "_" + self.kind.replace("-", "_"), self._other)
        return fn()

    def _other(self):
        for tok in self.extra:
            if not self.user_ok(tok):
                return False, self.flag_reason(tok)
        return True, ""

    def _pytest(self):
        x, i = self.extra, 0
        while i < len(x):
            t = x[i]
            nxt = x[i + 1] if i + 1 < len(x) else None
            if self.user_ok(t) or t in PYTEST_FLAGS or any(rx.fullmatch(t) for rx in PYTEST_RX):
                i += 1
            elif t == "--cov":
                # pytest-cov: --cov takes an OPTIONAL value; a following word
                # that is not a flag is that value (the source to measure).
                i += 2 if nxt is not None and not nxt.startswith("-") else 1
            elif t in PYTEST_VALUED and nxt is not None and PYTEST_VALUED[t].fullmatch(nxt):
                i += 2
            elif t == "-p" or t.startswith("-pno:"):
                return False, ("disabling or loading that pytest plugin is not accepted (it can skip tests); only "
                               "`-p no:<name>` for %s is" % ", ".join(PYTEST_SAFE_PLUGINS))
            elif not t.startswith("-"):
                if not self.is_test_dir(t):
                    return False, self.dir_reason(t)
                i += 1
            else:
                return False, self.flag_reason(t)
        return True, ""

    def _unittest(self):
        x, i = self.extra, 0
        discover = "discover" in (self.ctoks or [])
        if not discover and x and x[0] == "discover":
            discover, i = True, 1
        positional = 0
        start = "."
        while i < len(x):
            t = x[i]
            val = x[i + 1] if i + 1 < len(x) else None
            if self.user_ok(t) or t in UNITTEST_FLAGS:
                i += 1
            elif discover and t in ("-s", "--start-directory") and val is not None:
                if not self.is_test_dir(val):
                    return False, self.dir_reason(val)
                start = val
                i += 2
            elif discover and t in ("-t", "--top-level-directory") and val is not None:
                if _real(self.here, val) != self.here:
                    return False, "`%s` changes the import root; only `-t .` is accepted" % safe_arg(t)
                i += 2
            elif discover and t in ("-p", "--pattern") and val is not None:
                if not self._same_selection(start, val, x):
                    return False, ("the pattern given with `%s` selects fewer test files than the default "
                                   "'test*.py'" % t)
                i += 2
            elif not t.startswith("-") and discover:
                positional += 1
                if positional == 1:
                    if not self.is_test_dir(t):
                        return False, self.dir_reason(t)
                    start = t
                if positional == 2 and not self._same_selection(start, t, x):
                    return False, "the pattern argument selects fewer test files than the default 'test*.py'"
                if positional == 3 and _real(self.here, t) != self.here:
                    return False, "the top-level folder argument changes the import root"
                if positional > 3:
                    return False, "too many arguments for discover"
                i += 1
            elif not t.startswith("-"):
                return False, ("an argument names specific tests, so only part of the suite runs; run `%s` with no "
                               "test names" % self.entry.get("run"))
            else:
                return False, self.flag_reason(t)
        return True, ""

    def _same_selection(self, start, pattern, args):
        """True if `pattern` selects the same test files as unittest's
        default 'test*.py' under the start folder (checked on disk)."""
        if pattern == "test*.py":
            return True
        if not re.fullmatch(r"[A-Za-z0-9_*?.\-\[\]]+\.py", pattern):
            return False
        # the start folder may come later on the line (`-p X -s tests`)
        for j, a in enumerate(args):
            if a in ("-s", "--start-directory") and j + 1 < len(args):
                start = args[j + 1]
        base = _real(self.here, start)
        default, given, seen = set(), set(), 0
        for dirpath, dirnames, filenames in os.walk(base):
            dirnames[:] = [d for d in dirnames if not d.startswith(".") and d not in ("node_modules", "venv")]
            for f in filenames:
                seen += 1
                if seen > 5000:
                    return False
                rel = os.path.join(dirpath, f)
                if fnmatch.fnmatch(f, "test*.py"):
                    default.add(rel)
                if fnmatch.fnmatch(f, pattern):
                    given.add(rel)
        return bool(default) and default == given

    def _node_test(self):
        x, i = self.extra, 0
        while i < len(x):
            t = x[i]
            if self.user_ok(t):
                i += 1
            elif t.startswith("--test-reporter=") and NODE_REPORTERS.fullmatch(t.split("=", 1)[1]):
                i += 1
            elif t == "--test-reporter" and i + 1 < len(x) and NODE_REPORTERS.fullmatch(x[i + 1]):
                i += 2
            elif not t.startswith("-"):
                if not self.is_test_dir(t):
                    return False, self.dir_reason(t)
                i += 1
            else:
                return False, self.flag_reason(t)
        return True, ""

    def _forwarded(self, args, runner):
        """Arguments that reach the test runner (after `--`)."""
        for r in args:
            if self.user_ok(r) or (runner and _runner_flag_ok(runner, r)):
                continue
            if runner is None:
                return False, ("arguments after `--` go to the test script, and DoneReceipt could not tell which "
                               "runner it is (package.json scripts.test is not plain jest or vitest), so `%s` is "
                               "not accepted" % safe_arg(r))
            return False, ("`%s` after `--` is not on the list of %s arguments DoneReceipt accepts (it may filter "
                           "tests); accepted: %s" % (safe_arg(r), runner,
                                                     " ".join(JEST_EXAMPLES if runner == "jest" else VITEST_EXAMPLES)))
        return True, ""

    def _npm(self):
        x, i = self.extra, 0
        pm = self.ctoks[0] if self.ctoks else "npm"
        runner = _read_test_script(self.here)
        while i < len(x):
            t = x[i]
            if t == "--":
                return self._forwarded(x[i + 1:], runner)
            if self.user_ok(t) or t in NPM_FLAGS:
                i += 1
            elif t.startswith("--loglevel=") and NPM_LOGLEVEL.fullmatch(t.split("=", 1)[1]):
                i += 1
            elif t == "--loglevel" and i + 1 < len(x) and NPM_LOGLEVEL.fullmatch(x[i + 1]):
                i += 2
            elif pm in ("pnpm", "yarn") and runner and _runner_flag_ok(runner, t):
                i += 1   # pnpm and yarn pass arguments after the script name on to the script
            else:
                return False, self.flag_reason(t)
        return True, ""

    def _go(self):
        return self._flags(GO_FLAGS, GO_RX, GO_VALUED)

    def _make(self):
        return self._flags(MAKE_FLAGS, MAKE_RX, MAKE_VALUED)

    def _cargo(self):
        x = self.extra
        if "--" in x:
            k = x.index("--")
            ok, why = self._flags(CARGO_FLAGS, CARGO_RX, CARGO_VALUED, x[:k])
            if not ok:
                return ok, why
            for t in x[k + 1:]:
                if not (self.user_ok(t) or t in CARGO_HARNESS_FLAGS or any(rx.fullmatch(t) for rx in CARGO_HARNESS_RX)):
                    return False, ("`%s` after `--` goes to the test binary and may filter or skip tests"
                                   % safe_arg(t))
            return True, ""
        return self._flags(CARGO_FLAGS, CARGO_RX, CARGO_VALUED)

    def _nextest(self):
        return self._flags(NEXTEST_FLAGS, [], {})

    def _tox(self):
        x = self.extra
        if "--" in x:
            return False, "arguments after `--` reach the test command inside tox and can filter it"
        return self._flags(TOX_FLAGS, [], TOX_VALUED)

    def _flags(self, flags, rxs, valued, x=None):
        x = self.extra if x is None else x
        i = 0
        while i < len(x):
            t = x[i]
            if self.user_ok(t) or t in flags or any(rx.fullmatch(t) for rx in rxs):
                i += 1
            elif t in valued and i + 1 < len(x) and valued[t].fullmatch(x[i + 1]):
                i += 2
            elif not t.startswith("-"):
                return False, ("the extra argument '%s' may select only part of the suite or a different target"
                               % safe_arg(t))
            else:
                return False, self.flag_reason(t)
        return True, ""


def _candidates(entry: dict):
    cands = []
    for c in [entry.get("run")] + list(entry.get("also_accept") or []):
        if isinstance(c, str) and c.strip():
            try:
                cands.append((c, _tokens(c)))
            except ValueError:
                continue
    cands.sort(key=lambda ct: len(ct[1]), reverse=True)  # longest first: `unittest discover` before `unittest`
    return cands


# ---------------------------------------------------------------- launchers

def _normalize(head: list, root: str, here: str, info: dict):
    """Rewrite equivalent launchers to the configured form.  Returns
    (head, alias) where alias is None or one of 'tox', 'jest', 'vitest',
    'nextest' (matched against entries separately).  Records launcher files
    that live inside the project in info['launchers'] (the gate checks
    whether they changed during the turn)."""
    if not head:
        return head, None
    h = list(head)
    m = VENV_RX.fullmatch(h[0])
    if m:
        if not _inside(_real(here, m.group(1)), root):
            return head, None
        info.setdefault("launchers", []).append(os.path.join(here, h[0]))
        word = m.group(2)
        h[0] = "python3" if PY_RX.fullmatch(word) else word
    # python3 -I -m X / python3 -B -u -m X: interpreter flags that do not change
    # which tests run (v0.2.0 re-benchmark: `python3 -I -m unittest discover`)
    if PY_RX.fullmatch(h[0]):
        k = 1
        while k < len(h) and re.fullmatch(r"-[IBuEsPqb]+", h[k]):
            k += 1
        if k > 1 and h[k:k + 1] == ["-m"]:
            h = [h[0]] + h[k:]
    # python -m coverage run ...  ->  coverage run ...
    if len(h) >= 3 and PY_RX.fullmatch(h[0]) and h[1] == "-m" and h[2] == "coverage":
        h = ["coverage"] + h[3:]
    if len(h) >= 2 and h[0] == "coverage" and h[1] == "run":
        i = 2
        while i < len(h) and h[i] != "-m":
            t = h[i]
            if t in COVERAGE_FLAGS or any(rx.fullmatch(t) for rx in COVERAGE_RX):
                i += 1
            elif t in COVERAGE_VALUED and i + 1 < len(h):
                i += 2
            else:
                info["coverage_problem"] = "`coverage run` option `%s` is not accepted" % safe_arg(t)
                return head, None
        if i + 1 < len(h) and h[i + 1] in ("pytest", "unittest"):
            h = ["python3", "-m"] + h[i + 1:]
            info["coverage"] = True
        else:
            info["coverage_problem"] = "only `coverage run -m pytest` or `coverage run -m unittest` is accepted"
            return head, None
    # npm -s test / pnpm --silent test: output flags before the subcommand
    if h[0] in PMS:
        while len(h) > 1 and (h[1] in NPM_FLAGS or re.fullmatch(r"--loglevel=(?:%s)" % NPM_LOGLEVEL.pattern, h[1])):
            del h[1]
    if h[0] == "pnpm" and len(h) >= 2 and _pnpm_short(h[1], here):
        h = ["pnpm", "run"] + h[1:]
    if h[0] == "tox":
        return h, "tox"
    if h[:2] == ["cargo", "nextest"] and h[2:3] == ["run"]:
        return h, "nextest"
    for pre in (["npx"], ["pnpm"], ["pnpm", "exec"], ["yarn"], ["yarn", "exec"], ["bunx"]):
        n = len(pre)
        if h[:n] == pre and len(h) > n and h[n] in ("jest", "vitest"):
            return h, h[n]
    return h, None


def _match_alias(alias: str, head: list, entries: list, root: str, here: str):
    """tox / npx jest / npx vitest run / cargo nextest run: count for an
    entry of the matching kind in this folder."""
    why = ""
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        want_dir = os.path.realpath(os.path.join(root, entry.get("dir") or "."))
        kinds = {_tool_kind(ct) for _, ct in _candidates(entry)}
        if alias == "tox":
            if not kinds & {"pytest", "unittest"}:
                continue
            if here != want_dir:
                why = "`tox` ran in %s, but `%s` is configured for %s" % (_show(here, root), entry.get("run"),
                                                                        _show(want_dir, root))
                continue
            if not _tox_config(here):
                why = "`tox` has no tox configuration in %s" % _show(here, root)
                continue
            ex = _Extra(head[1:], entry, root, here, "tox")
        elif alias == "nextest":
            if "cargo" not in kinds or here != want_dir:
                continue
            ex = _Extra(head[3:], entry, root, here, "nextest")
        else:
            if "npm" not in kinds or here != want_dir:
                continue
            runner = _read_test_script(here)
            if runner != alias:
                why = ("`%s` counts for `%s` only when package.json's test script is plain `%s` (it is not), so it "
                       "may not run the same tests; run `%s`" % (alias, entry.get("run"), alias, entry.get("run")))
                continue
            k = head.index(alias)
            rest = head[k + 1:]
            if alias == "vitest":
                if rest[:1] == ["run"]:
                    rest = rest[1:]
                elif "--run" not in rest:
                    why = "`vitest` without `run` or `--run` may start watch mode; run `npx vitest run`"
                    continue
            bad = [t for t in rest if not (_runner_flag_ok(alias, t) or any(
                fnmatch.fnmatchcase(t, p) for p in entry.get("allow_flags") or [] if isinstance(p, str)))]
            if bad:
                why = ("`%s` is not on the list of %s arguments DoneReceipt accepts (it may filter tests); accepted: %s"
                       % (safe_arg(bad[0]), alias, " ".join(JEST_EXAMPLES if alias == "jest" else VITEST_EXAMPLES)))
                continue
            return entry, ""
        ok, w = ex.check(entry.get("allow_extra_args", "flags"))
        if ok:
            return entry, ""
        why = "`%s` was not counted: %s" % (" ".join(head[:3 if alias == "nextest" else 1]), w)
    return None, why


def _match_segment(head: list, entries: list, root: str, here: str):
    """Return (entry, why).  why explains a near miss."""
    why = ""
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        for cand, ctoks in _candidates(entry):
            kind = _tool_kind(ctoks)
            if kind in ("go", "cargo", "make"):
                fixed = 2 if kind != "make" else 1
                if len(head) < fixed or head[:fixed] != ctoks[:fixed]:
                    continue
                need = list(ctoks[fixed:])
                rest = list(head[fixed:])
                if kind == "cargo" and "--" in rest:   # configured args never come after --
                    pre, post = rest[:rest.index("--")], rest[rest.index("--"):]
                else:
                    pre, post = rest, []
                for n in need:
                    if n in pre:
                        pre.remove(n)
                    else:
                        break
                else:
                    extra = pre + post
                    want_dir = os.path.realpath(os.path.join(root, entry.get("dir") or "."))
                    if here != want_dir:
                        why = "`%s` ran in %s, but it is configured for %s" % (entry.get("run"), _show(here, root),
                                                                               _show(want_dir, root))
                        break
                    ex = _Extra(extra, entry, root, here, kind)
                    ex.ctoks = ctoks
                    ok, w = ex.check(entry.get("allow_extra_args", "flags"))
                    if ok:
                        return entry, ""
                    why = "`%s` was not counted: %s" % (entry.get("run"), w)
                    break
                if not why:
                    if kind == "make":
                        why = ("`%s` was not counted: it ran a different make target, so it may not run the suite"
                               % entry.get("run"))
                    else:
                        why = ("`%s` was not counted: it did not include %s, so it may run only part of the suite"
                               % (entry.get("run"), " ".join(safe_arg(n) for n in need)))
                continue
            if not ctoks or not _prefix(head, ctoks):
                continue
            want_dir = os.path.realpath(os.path.join(root, entry.get("dir") or "."))
            if here != want_dir:
                why = "`%s` ran in %s, but it is configured for %s" % (entry.get("run"), _show(here, root),
                                                                       _show(want_dir, root))
                break
            ex = _Extra(head[len(ctoks):], entry, root, here, kind)
            ex.ctoks = ctoks
            ok, w = ex.check(entry.get("allow_extra_args", "flags"))
            if ok:
                return entry, ""
            why = "`%s` was not counted: %s" % (entry.get("run"), w)
            break
    return None, why


def _consumer_problem(parts: list) -> str:
    for p in parts:
        p = _strip_redirects(p)
        if not p:
            return "an empty pipe stage"
        cmd, args = p[0], p[1:]
        if cmd == "tail":
            i = 0
            while i < len(args):
                a = args[i]
                if re.fullmatch(r"-\d+|-n\d+|--lines=\d+|-q", a):
                    i += 1
                elif a == "-n" and i + 1 < len(args) and args[i + 1].isdigit():
                    i += 2
                else:
                    return "`tail %s` (only `tail -n N` is accepted; -f never ends)" % safe_arg(a)
        elif cmd == "tee":
            if any(a.startswith("-") and a not in ("-a", "--append") for a in args):
                return "`tee` with options other than -a"
        elif cmd == "cat":
            if any(a != "-" for a in args):
                return "`cat` with arguments"
        elif cmd == "head":
            return "`head` (it stops reading early, which can kill the test run)"
        else:
            return "`%s` (it can change or hide the output and the exit status)" % safe_arg(cmd)
    return ""


# Read-only commands that may share a command line with a verify command
# (v0.2.0 re-benchmark: `cat -n tests/x.py && python3 -m unittest discover`,
# `python3 -m unittest discover && echo EXIT_OK`).  They cannot change files,
# the environment or the program the tests run with.  Joined with `&&` the
# line exits 0 only if every part did, so a pass is still the tests' pass.
HARMLESS = {"echo", "printf", "true", "cat", "ls", "pwd", "head", "wc", "grep", "egrep", "fgrep", "rg", "nl",
            "stat", "file", "du", "df", "tree", "uniq", "date", "whoami", "which", "type", "basename", "dirname",
            "realpath", "readlink", "sort", "tail", "find", "git"}
HARMLESS_GIT = {"status", "diff", "log", "show", "ls-files", "rev-parse", "blame", "describe"}
FIND_WRITES = {"-exec", "-execdir", "-ok", "-okdir", "-delete", "-fprint", "-fprint0", "-fprintf", "-fls"}
WRITE_OPS = {">", ">>", "&>", ">|", "&>>"}


def _harmless(seg: list) -> bool:
    """Is this && segment (pipes allowed) made only of read-only commands?"""
    for stage in _split(seg, PIPES):
        if not stage:
            return False
        words, i = [], 0
        while i < len(stage):
            t = stage[i]
            if t in WRITE_OPS:
                if i + 1 >= len(stage) or stage[i + 1] != "/dev/null":
                    return False
                i += 2
                continue
            if t == ">&":
                if i + 1 >= len(stage) or not stage[i + 1].isdigit():
                    return False
                if words and words[-1].isdigit():
                    words.pop()
                i += 2
                continue
            if t in REDIRECTS and t != "<":
                return False
            if t == "<":
                i += 2
                continue
            words.append(t)
            i += 1
        if not words or words[0] not in HARMLESS:
            return False
        cmd, args = words[0], words[1:]
        if any(a.startswith("--output") for a in args):
            return False
        if cmd == "git":
            sub = next((a for a in args if not a.startswith("-")), "")
            if sub not in HARMLESS_GIT:
                return False
        if cmd == "find" and any(a in FIND_WRITES for a in args):
            return False
        if cmd == "sort" and any(a.startswith(("-o", "--output")) for a in args):
            return False
        if cmd == "tail" and any(a in ("-f", "-F", "--follow") or a.startswith("--follow") for a in args):
            return False
    return True


def _is_activate(head: list, root: str, here: str, info: dict) -> bool:
    if len(head) == 2 and head[0] in ("source", "."):
        m = re.fullmatch(r"(?:\./)?(%s)/bin/activate" % "|".join(re.escape(d) for d in VENV_DIRS), head[1])
        if m and _inside(_real(here, m.group(1)), root):
            info.setdefault("launchers", []).append(os.path.join(here, head[1]))
            return True
    return False


def _looks_like_test(head: list) -> bool:
    words = {os.path.basename(t) for t in head[:4]}
    if words & TEST_WORDS:
        return True
    if head[:2] in (["go", "test"], ["cargo", "test"]) or (head and head[0] == "make"):
        return True
    return bool(head) and head[0] in PMS + ("npx", "bunx") and any(w in ("test", "t") for w in head[1:3])


def match_verify_info(command: str, entries: list, root: str, cwd: str | None) -> dict:
    """Full result: {"entries": [...], "note": str, "launchers": [abs paths of
    launcher files inside the project], "python_m": module name run with
    `python -m` or "", "here": the folder it ran in}."""
    info = {"entries": [], "note": "", "launchers": [], "python_m": "", "here": os.path.realpath(cwd or root)}
    if not command or not isinstance(command, str) or not entries:
        return info
    near = _mentions(command, entries)
    if "\n" in command.strip() or "`" in command or "$(" in command or "<(" in command or ">(" in command:
        info["note"] = ("`%s` ran inside a multi-line or substituted command; not counted" % near) if near else ""
        return info
    try:
        toks = _tokens(command)
    except ValueError:
        return info
    pipefail = False
    if len(toks) >= 4 and toks[0] == "set" and re.fullmatch(r"-[eux]*o", toks[1]) and toks[2] == "pipefail" \
            and toks[3] in (";", "&&"):
        pipefail, toks = True, toks[4:]
    # `;` is accepted only BEFORE the verify command, between read-only
    # commands: `cat x.py; python3 -m pytest` exits with pytest's status.
    # After the verify command it is never accepted (`pytest; echo ok`
    # exits 0 when the tests fail).
    groups = _split(toks, {";"})
    if len(groups) > 1 and not groups[-1]:
        groups = groups[:-1]
    for tok in toks:
        if tok in TOP_BAD and tok != ";":
            if near:
                info["note"] = ("`%s` was combined with '%s', so its exit code is not trustworthy; run it on its own "
                                "or joined only with &&" % (near, tok))
            return info
    for g in groups[:-1]:
        if not g or not all(_harmless(seg) for seg in _split(g, {"&&"})):
            if near:
                info["note"] = ("`%s` was combined with ';', so its exit code is not trustworthy; run it on its own "
                                "or joined only with &&" % near)
            return info
    toks = groups[-1]
    here = info["here"]
    matched, other, note, testish = [], [], "", False
    for seg in _split(toks, {"&&"}):
        parts = _split(seg, PIPES)
        head = _strip_redirects(parts[0])
        consumers = parts[1:]
        if not consumers and _is_activate(head, root, here, info):
            continue
        if _harmless(seg) and not _looks_like_test(_strip_redirects(seg)) \
                and _match_segment(_strip_redirects(seg), entries, root, here)[0] is None:
            # A read-only neighbour (`cat x && pytest`), unless it IS a
            # configured command, which then counts as itself.
            info["mixed"] = True
            continue
        head, problem = _strip_prefixes(head)
        if problem:
            info["note"] = ("`%s` was not counted: %s" % (near, problem)) if near else ""
            return info
        if not head:
            return info
        if head[0] == "cd" and not consumers:
            if len(head) != 2 or head[1] in ("-", "~") or head[1].startswith("~") or head[1].startswith("$"):
                info["note"] = ("`%s` uses `cd` in a form DoneReceipt does not follow" % near) if near else ""
                return info
            here = _real(here, head[1])
            if not _inside(here, root):
                info["note"] = ("`%s` ran after `cd` to a folder outside the project; not counted" % near) \
                    if near else ""
                return info
            continue
        testish = testish or _looks_like_test(head)
        norm_head, alias = _normalize(head, root, here, info)
        if info.get("coverage_problem") and not near:
            near = "coverage run"
        if alias:
            entry, why = _match_alias(alias, norm_head, entries, root, here)
        else:
            entry, why = _match_segment(norm_head, entries, root, here)
        if entry is None and info.get("coverage_problem"):
            why = "`coverage run` was not counted: %s" % info["coverage_problem"]
        if entry is None:
            if why:
                note = why
            other.append(head[0])
            continue
        if consumers:
            bad = _consumer_problem(consumers)
            if bad:
                info["note"] = ("`%s` was piped into %s, so its exit code is not trustworthy. Not counted. Run it "
                                "without the pipe: `%s`"
                                % (entry.get("run"), bad, entry.get("run")))
                return info
            if not pipefail:
                last = safe_arg(_strip_redirects(consumers[-1])[0])
                info["note"] = ("`%s` was piped into `%s` without `set -o pipefail`, so the exit status is `%s`'s: "
                                "bash returns the last command's status, which is 0 even when tests fail. Not "
                                "counted. Run it without the pipe: `%s`"
                                % (entry.get("run"), last, last, entry.get("run")))
                return info
        if len(norm_head) >= 3 and PY_RX.fullmatch(norm_head[0]) and norm_head[1] == "-m":
            info["python_m"] = norm_head[2]      # the module `python -m` runs: imported from `here` first
            info["here"] = here
        matched.append(entry)
    if matched and other:
        info["note"] = ("not counted: `%s` in the && chain is not a configured verify command or a read-only "
                        "command; only read-only commands (cat, ls, echo, grep, git status/diff/log, ...), `cd <folder "
                        "in the project>`, `source <venv>/bin/activate` and configured verify commands may be joined "
                        "with &&" % safe_arg(other[0]))
        info["launchers"] = []
        return info
    if not matched and (near or testish) and not note:
        req = [e.get("run") for e in entries if isinstance(e, dict) and e.get("required", True)]
        if near:
            note = ("`%s` was not counted: DoneReceipt counts it only when it is the command itself (after optional "
                    "`cd <folder>` or allowed CI/NODE_ENV/FORCE_COLOR prefixes)" % near)
        else:
            note = ("this test command was not counted: it is not one of the configured verify commands (%s) or an "
                    "accepted form of one" % ", ".join("`%s`" % r for r in req[:4]))
    info["entries"] = matched
    info["note"] = "" if matched else note
    if not matched:
        info["launchers"] = []
    return info


def match_verify_all(command: str, entries: list, root: str, cwd: str | None):
    """Return (matched_entries, note).  matched_entries lists every configured
    verify entry this command ran in a way whose exit code can be trusted (a
    chain of configured commands credits each).  note explains a near miss
    (a verify command that did not count), else ''."""
    info = match_verify_info(command, entries, root, cwd)
    return info["entries"], info["note"]


def match_verify(command: str, entries: list, root: str, cwd: str | None):
    """Compatibility wrapper: (first matched entry or None, note)."""
    m, note = match_verify_all(command, entries, root, cwd)
    return (m[0] if m else None), note


def _mentions(command: str, entries: list) -> str:
    for e in entries:
        if not isinstance(e, dict):
            continue
        for cand in [e.get("run")] + list(e.get("also_accept") or []):
            if isinstance(cand, str) and cand and cand in command:
                return e.get("run") or cand
    return ""


def _show(path: str, root: str) -> str:
    rel = os.path.relpath(path, root)
    return "<project root>" if rel == "." else rel


# ---------------------------------------------------------------- session note

def accepted_forms(entry: dict, root: str) -> dict:
    """What counts for this entry, for the note Claude gets.  Built from the
    same constants the matcher uses; tests/test_verify_matching.py runs every
    example through match_verify, so the note cannot promise a form the
    matcher rejects."""
    kinds = {_tool_kind(ct) for _, ct in _candidates(entry)}
    here = os.path.realpath(os.path.join(root, entry.get("dir") or "."))
    alts, flags, never = [], [], ""
    run = entry.get("run") or ""
    if "pytest" in kinds:
        alts += ["pytest", "python -m pytest", ".venv/bin/pytest", "coverage run -m pytest"]
        flags, never = PYTEST_EXAMPLES, PYTEST_NOT
    elif "unittest" in kinds:
        alts += ["python -m unittest discover", "coverage run -m unittest discover"]
        flags, never = UNITTEST_EXAMPLES, "-k, test module or test id arguments, a -p pattern that selects fewer files"
    elif "npm" in kinds:
        runner = _read_test_script(here)
        if runner == "jest":
            alts += ["npx jest"]
            flags = ["-- " + f for f in JEST_EXAMPLES] if run.startswith("npm") else JEST_EXAMPLES
        elif runner == "vitest":
            alts += ["npx vitest run"]
            flags = ["-- " + f for f in VITEST_EXAMPLES] if run.startswith("npm") else VITEST_EXAMPLES
        else:
            flags = ["--silent"]
        never = NODE_NOT
    elif "go" in kinds:
        flags, never = GO_EXAMPLES, GO_NOT
    elif "cargo" in kinds:
        alts, flags, never = ["cargo nextest run"], CARGO_EXAMPLES, CARGO_NOT
    elif "make" in kinds:
        flags, never = MAKE_EXAMPLES, MAKE_NOT
    if kinds & {"pytest", "unittest"} and _tox_config(here):
        alts.append("tox")
    rt = run.split()
    if len(rt) == 3 and rt[:2] == ["pnpm", "run"] and _pnpm_short(rt[2], here):
        alts.append("pnpm " + rt[2])
    alts = [a for a in alts if a != run]
    return {"run": run, "also": [a for a in (entry.get("also_accept") or []) if isinstance(a, str)] + alts,
            "flags": list(flags), "never": never}


def describe(entry: dict, root: str) -> str:
    f = accepted_forms(entry, root)
    out = "`%s`" % f["run"]
    if (entry.get("dir") or ".") != ".":
        out += " (from %s)" % entry["dir"]
    if f["also"]:
        out += "; also counted: %s" % ", ".join("`%s`" % a for a in dict.fromkeys(f["also"]))
    if f["flags"]:
        out += "; extra flags that count with `%s`: %s" % (f["run"], " ".join("`%s`" % x for x in f["flags"]))
    if f["never"]:
        out += "; never counted: %s" % f["never"]
    return out
