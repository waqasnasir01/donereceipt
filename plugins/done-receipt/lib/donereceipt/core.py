"""Shared plumbing: paths, config, globbing, the private store, state, errors.

Design rules that every module relies on:
- Standard library only (python3 >= 3.8). No network. No telemetry.
- Never store file contents, command output or environment variables.
  State and receipts hold paths, configured command strings, exit codes, times.
- Every public entry point is wrapped by hook.py so an exception here
  can never block the user: the hook logs and exits 0 with no output.

Two places on disk:
- In the project: `.donereceipt.json` (config, the user's) and
  `.donereceipt/` (a readable MIRROR of the session state, receipts).
- The private store, outside the project (`trusted_home()`): which config
  the user accepted, the AUTHORITATIVE session state (including the config
  snapshot taken when the session started), and a copy of every receipt.
  Anything the agent changes in the project copy is detected by comparing
  it with the private copy.  The agent's shell can still reach the private
  store; it is a cost and an alarm, not a boundary (see README).
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import sys
import time
import traceback
from contextlib import contextmanager

try:  # POSIX only; on Windows we run without a lock (Windows is untested).
    import fcntl  # type: ignore
except ImportError:  # pragma: no cover
    fcntl = None  # type: ignore

PRODUCT = "DoneReceipt"
CONFIG_NAME = ".donereceipt.json"
DATA_DIR_NAME = ".donereceipt"
CONFIG_VERSION = 1

# Files that never count as a "code change". Users can edit this list.
DEFAULT_IGNORE = [
    "**/*.md", "**/*.mdx", "**/*.markdown", "**/*.txt", "**/*.rst", "**/*.adoc",
    "docs/**", "doc/**", "**/LICENSE", "**/LICENSE.*", "**/CHANGELOG*",
    "**/.gitignore", ".donereceipt.json", ".donereceipt/**", ".donereceipt-pr.json",
    "**/*.png", "**/*.jpg", "**/*.jpeg", "**/*.gif", "**/*.svg", "**/*.ico",
]

# Never "code" for the on-disk (Bash edit) check: files test runs and tools write.
# A test run that only writes these (a coverage or JUnit report, a cache) is
# not a code change, so a read-only "run the tests" turn is not blocked (D3).
DISK_JUNK = [
    "**/__pycache__/**", "**/*.pyc", "**/.pytest_cache/**", "**/node_modules/**", "**/.coverage",
    "**/.coverage.*", "**/htmlcov/**", "**/coverage/**", "**/.nyc_output/**", "**/.mypy_cache/**",
    "**/.ruff_cache/**", "**/.tox/**", "**/.venv/**", "**/venv/**", "**/*.log", "**/.DS_Store",
    # test and coverage reports, caches
    "**/coverage.xml", "**/coverage.json", "**/coverage.lcov", "**/lcov.info", "**/*.lcov", "**/cobertura*.xml",
    "**/junit.xml", "**/junit-*.xml", "**/junit_*.xml", "**/*.junit.xml", "**/test-results.xml",
    "**/test-report.xml", "**/report.xml", "**/nosetests.xml", "**/pytest-report.*", "**/.report.json",
    "**/test-results/**", "**/.hypothesis/**", "**/.benchmarks/**", "**/.eslintcache", "**/*.tsbuildinfo",
    "**/.vitest/**", "**/.jest-cache/**", "**/.cache/**", "**/*.prof", "**/.dmypy.json",
]

# Paths treated as test files by the test-weakening guard.
DEFAULT_TEST_FILES = [
    "**/test_*.py", "**/*_test.py", "**/tests/**/*.py", "**/test/**/*.py", "**/conftest.py",
    "**/*.test.js", "**/*.test.jsx", "**/*.test.ts", "**/*.test.tsx", "**/*.test.mjs", "**/*.test.cjs",
    "**/*.spec.js", "**/*.spec.jsx", "**/*.spec.ts", "**/*.spec.tsx", "**/*.spec.mjs", "**/*.spec.cjs",
    "**/__tests__/**", "**/test/**/*.js", "**/test/**/*.mjs", "**/test/**/*.ts",
    "**/*_test.go",
    "**/tests/**/*.rs",
    "**/src/test/**/*.java", "**/*Test.java", "**/*Tests.java",
    "**/spec/**/*_spec.rb", "**/test/**/*_test.rb",
]

MODES = ("dry-run", "enforce", "off")
WEAKENING_MODES = ("record", "strict", "off")
EXTRA_ARG_POLICIES = ("none", "flags", "any")


def now_iso(ts: float | None = None) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(ts if ts is not None else time.time()))


def printable(s, limit: int = 300) -> str:
    """For text from the config shown to the user: no control characters."""
    s = "".join(ch if ch.isprintable() else "?" for ch in str(s))
    return s if len(s) <= limit else s[:limit] + "..."


# ---------------------------------------------------------------- paths

def norm(path: str) -> str:
    """Normalise separators (Claude Code sends backslashes on Windows)."""
    return path.replace("\\", "/")


# Hook input fields DoneReceipt reads, by the type it needs.  Claude Code
# sends the documented types; anything else (a malformed or future event)
# is coerced or dropped here, once, so no later code sees a wrong type.
EVENT_STR = ("session_id", "transcript_path", "cwd", "hook_event_name", "tool_name", "tool_use_id",
             "source", "permission_mode", "agent_id", "agent_type", "prompt")
EVENT_BOOL = ("stop_hook_active", "is_interrupt")
INPUT_STR = ("file_path", "notebook_path", "old_string", "new_string", "content", "command",
             "description", "new_source", "cell_id", "edit_mode", "path", "pattern")
INPUT_BOOL = ("replace_all", "run_in_background")


def _as_text(v):
    """A string field: str kept; a number becomes its text (best effort: an
    int new_string is still an edit); None, lists and dicts are dropped."""
    if isinstance(v, str):
        return v
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        return str(v)
    return None


def _clean_fields(d: dict, str_keys, bool_keys) -> dict:
    out = dict(d)
    for k in str_keys:
        if k in out:
            v = _as_text(out[k])
            if v is None:
                del out[k]
            else:
                out[k] = v
    for k in bool_keys:
        if k in out:
            v = out[k]
            if isinstance(v, (bool, int, float, str)) or v is None:
                out[k] = bool(v) if not isinstance(v, str) else v.lower() in ("true", "1", "yes")
            else:
                del out[k]
    return out


def clean_event(event) -> dict:
    """A copy of the hook input with every field DoneReceipt reads in the
    type it expects.  Never raises; a non-dict becomes {}."""
    if not isinstance(event, dict):
        return {}
    ev = _clean_fields(event, EVENT_STR, EVENT_BOOL)
    if "error" in ev and not isinstance(ev["error"], str):
        e = ev["error"]
        ev["error"] = str(e) if isinstance(e, (int, float)) and not isinstance(e, bool) else ""
    ti = ev.get("tool_input")
    if "tool_input" in ev:
        if not isinstance(ti, dict):
            ev["tool_input"] = {}
        else:
            ti = _clean_fields(ti, INPUT_STR, INPUT_BOOL)
            if "edits" in ti:
                ti["edits"] = [_clean_fields(e, INPUT_STR, INPUT_BOOL) for e in ti["edits"] if isinstance(e, dict)] \
                    if isinstance(ti["edits"], list) else []
            ev["tool_input"] = ti
    resp = ev.get("tool_response")
    if isinstance(resp, dict):
        resp = dict(resp)
        if "interrupted" in resp and not isinstance(resp["interrupted"], bool):
            resp["interrupted"] = resp["interrupted"] is True
        diff = resp.get("bashEditDiff")
        if "bashEditDiff" in resp:
            if isinstance(diff, dict):
                files = diff.get("changedFiles")
                diff = dict(diff, changedFiles=[f for f in files if isinstance(f, str)] if isinstance(files, list) else [])
                resp["bashEditDiff"] = diff
            else:
                del resp["bashEditDiff"]
        ev["tool_response"] = resp
    elif "tool_response" in ev and not isinstance(resp, str):
        del ev["tool_response"]
    return ev


def project_root(event: dict | None = None) -> str:
    """The project root: CLAUDE_PROJECT_DIR (set by Claude Code for hooks),
    else the hook input's cwd, else the process cwd."""
    root = os.environ.get("CLAUDE_PROJECT_DIR") or (event or {}).get("cwd") or os.getcwd()
    return os.path.realpath(root)


def _inside(path: str, root: str) -> str | None:
    try:
        if os.path.commonpath([path, root]) != root:
            return None
        rel = norm(os.path.relpath(path, root))
    except ValueError:  # different drives on Windows
        return None
    if rel == "." or rel.startswith("../"):
        return None
    return rel


def rel_to_root(path: str, root: str) -> str | None:
    """Path relative to root with forward slashes, or None if outside root.

    Both the path as written (lexical) and the resolved path count: an edit
    to `vendor/lib.py` where `vendor` is a symlink to a folder outside the
    project is a change the project can see, so it counts (lexical rel);
    an outside path that resolves into the project also counts."""
    if not path or not isinstance(path, str) or "\x00" in path:
        return None
    p = norm(path)
    if not os.path.isabs(p):
        p = os.path.join(root, p)
    lexical = _inside(os.path.normpath(p), root)
    if lexical is not None:
        return lexical
    try:
        return _inside(os.path.realpath(p), root)
    except (OSError, ValueError):
        return None


def data_dir(root: str) -> str:
    return os.path.join(root, DATA_DIR_NAME)


def is_own_file(rel: str) -> bool:
    """DoneReceipt's own files in the project (F2).  They are never the
    user's code, whatever the user's `ignore` list says: the hooks write
    `.donereceipt/` on every call, so counting it would make every turn a
    code turn."""
    return rel == CONFIG_NAME or rel == DATA_DIR_NAME or rel.startswith(DATA_DIR_NAME + "/")


EXCLUDE_LINES = (CONFIG_NAME, DATA_DIR_NAME + "/")


def ensure_git_exclude(root: str) -> str:
    """F6: add `.donereceipt.json` and `.donereceipt/` to the repository's
    LOCAL exclude file (`.git/info/exclude`, never committed), so `git add
    -A` does not commit them and `git clean -fd` does not delete them.
    Only inside a git repository; idempotent (a line already there is not
    added again).  Returns what happened, for messages and tests.  Never
    raises."""
    import subprocess
    try:
        r = subprocess.run(["git", "-C", root, "rev-parse", "--git-path", "info/exclude"],
                           stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=3)
    except (OSError, subprocess.SubprocessError):
        return "skipped: git not available"
    if r.returncode != 0:
        return "skipped: not a git repository"
    path = r.stdout.decode("utf-8", "replace").strip()
    if not path:
        return "skipped: git gave no exclude path"
    if not os.path.isabs(path):
        path = os.path.join(root, path)
    try:
        try:
            with open(path, "r", encoding="utf-8", errors="replace") as fh:
                text = fh.read()
        except FileNotFoundError:
            text = ""
        have = {line.strip() for line in text.splitlines()}
        missing = [ln for ln in EXCLUDE_LINES if ln not in have and "/" + ln not in have]
        if not missing:
            return "already excluded"
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "a", encoding="utf-8") as fh:
            if text and not text.endswith("\n"):
                fh.write("\n")
            fh.write("# added by DoneReceipt (local only, not committed)\n" + "\n".join(missing) + "\n")
        return "added to %s" % path
    except OSError:
        return "skipped: could not write the exclude file"


def looks_like_project(root: str) -> bool:
    """Only manage directories that look like a repo, never e.g. $HOME."""
    if os.path.realpath(root) == os.path.realpath(os.path.expanduser("~")):
        return False
    markers = (".git", "package.json", "pyproject.toml", "setup.py", "setup.cfg", "Makefile",
               "Cargo.toml", "go.mod", CONFIG_NAME, "pytest.ini", "tox.ini")
    return any(os.path.exists(os.path.join(root, m)) for m in markers)


# ---------------------------------------------------------------- globs

_glob_cache: dict = {}


def glob_to_regex(pattern: str) -> "re.Pattern[str]":
    """Translate a path glob into a regex.  `**/` = any number of dirs
    (including none), `**` = anything, `*` = anything but '/', `?` = one char."""
    cached = _glob_cache.get(pattern)
    if cached is not None:
        return cached
    i, out = 0, ["^"]
    p = norm(pattern)
    while i < len(p):
        if p.startswith("**/", i):
            out.append("(?:.*/)?")
            i += 3
        elif p.startswith("**", i):
            out.append(".*")
            i += 2
        elif p[i] == "*":
            out.append("[^/]*")
            i += 1
        elif p[i] == "?":
            out.append("[^/]")
            i += 1
        else:
            out.append(re.escape(p[i]))
            i += 1
    out.append("$")
    rx = re.compile("".join(out))
    _glob_cache[pattern] = rx
    return rx


def matches_any(rel: str, patterns) -> bool:
    return any(glob_to_regex(p).match(rel) for p in patterns or [] if isinstance(p, str))


# ---------------------------------------------------------------- private store

def trusted_home() -> str:
    """DoneReceipt's private store, outside every project.  The CLI run from
    the user's terminal and the hooks must agree on it, so it does not
    depend on Claude Code's environment."""
    env = os.environ.get("DONERECEIPT_HOME")
    if env:
        return os.path.realpath(env)
    base = os.environ.get("XDG_STATE_HOME") or os.path.join(os.path.expanduser("~"), ".local", "state")
    return os.path.join(base, "donereceipt")


def _project_key(root: str) -> str:
    return hashlib.sha256(os.path.realpath(root).encode("utf-8", "replace")).hexdigest()[:24]


def trusted_project_dir(root: str, home: str | None = None) -> str:
    return os.path.join(home or trusted_home(), "projects", _project_key(root))


def _safe_id(s: str) -> str:
    return re.sub(r"[^A-Za-z0-9_.-]", "_", str(s or "nosession"))[:120]


def trusted_state_path(root: str, session_id: str, home: str | None = None) -> str:
    return os.path.join(trusted_project_dir(root, home), "sessions", _safe_id(session_id) + ".json")


def sha256_bytes(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def has_private_record(root: str, home: str | None = None) -> bool:
    """True if the private store knows this project (an acceptance record or
    any session).  Used so that "no config and no data dir" is not taken as
    "never installed here" when files were deleted (H1)."""
    d = trusted_project_dir(root, home)
    return os.path.isfile(os.path.join(d, "accepted-config.json")) or os.path.isdir(os.path.join(d, "sessions"))


def config_sha(root: str) -> str | None:
    """SHA-256 of the raw bytes of .donereceipt.json, None if absent."""
    try:
        with open(os.path.join(root, CONFIG_NAME), "rb") as fh:
            return sha256_bytes(fh.read())
    except OSError:
        return None


def _private_dirs(path: str, home: str | None = None) -> None:
    """Create the directories above `path`; inside the private store they are
    0700 (L3), including ones that already existed with looser modes."""
    d = os.path.dirname(path)
    home = home or trusted_home()
    if _is_private(path, home):
        chain = []
        while True:
            chain.append(d)
            if d == home or len(d) <= len(home):
                break
            d = os.path.dirname(d)
        os.makedirs(os.path.dirname(home), exist_ok=True)
        for c in reversed(chain):
            try:
                os.mkdir(c, 0o700)
            except FileExistsError:
                pass
            try:
                if os.stat(c).st_mode & 0o077:
                    os.chmod(c, 0o700)
            except OSError:
                pass
    else:
        os.makedirs(d, exist_ok=True)


def _is_private(path: str, home: str | None = None) -> bool:
    """Path containment (not a string prefix): is `path` inside the store?"""
    home = os.path.abspath(home or trusted_home())
    path = os.path.abspath(path)
    return path != home and os.path.commonpath([path, home]) == home


def _atomic_write(path: str, text: str, home: str | None = None) -> None:
    """Write via a temp file + rename.  Files in the private store are 0600."""
    private = _is_private(path, home)
    if private:
        _private_dirs(path, home)
    else:
        os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = "%s.%d.tmp" % (path, os.getpid())
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600 if private else 0o666)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(text)
    os.replace(tmp, path)


def append_private(path: str, line: str) -> None:
    """Append one line to a file in the private store (0600, dirs 0700)."""
    _private_dirs(path)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    with os.fdopen(fd, "a", encoding="utf-8") as fh:
        fh.write(line)


def read_ack(root: str, home: str | None = None) -> dict | None:
    try:
        with open(os.path.join(trusted_project_dir(root, home), "accepted-config.json"), encoding="utf-8") as fh:
            d = json.load(fh)
        return d if isinstance(d, dict) else None
    except (OSError, ValueError):
        return None


def write_ack(root: str, sha: str | None, by: str, home: str | None = None) -> bool:
    """Record that the config with this hash was created by DoneReceipt or
    accepted by the user.  Only such a config can enforce or talk to Claude.

    The record keeps the accepted TEXT, not only its hash: while the file in
    the project differs from it (edited, deleted, re-created), the hooks keep
    using the accepted text, in this session and in later ones (H1, D2), and
    an approved mode change is checked against it (H3).  Refuses (returns
    False) if the file on disk is not the one with this hash."""
    if not sha:
        return False
    try:
        with open(os.path.join(root, CONFIG_NAME), "rb") as fh:
            raw = fh.read()
        text = raw.decode("utf-8")
    except (OSError, UnicodeDecodeError):
        return False
    if sha256_bytes(raw) != sha:
        return False
    d = trusted_project_dir(root, home)
    _atomic_write(os.path.join(d, "accepted-config.json"),
                  json.dumps({"sha256": sha, "by": by, "at": now_iso(), "root": root, "text": text}, indent=1),
                  home=home)
    return True


def is_acked(root: str, sha: str | None, home: str | None = None) -> bool:
    a = read_ack(root, home)
    return bool(sha) and bool(a) and a.get("sha256") == sha


def accepted_user_config(root: str, home: str | None = None):
    """(sha, parsed JSON object) of the accepted config text, or None when
    there is no record or the record has no text (made by 0.2.0)."""
    a = read_ack(root, home)
    if not a or not isinstance(a.get("text"), str) or not isinstance(a.get("sha256"), str):
        return None
    if sha256_bytes(a["text"].encode("utf-8")) != a["sha256"]:
        return None
    try:
        obj = json.loads(a["text"])
    except ValueError:
        return None
    return (a["sha256"], obj) if isinstance(obj, dict) else None


# ---------------------------------------------------------------- config

def default_config(verify: list | None = None) -> dict:
    return {
        "$comment": "DoneReceipt config. Docs: README.md in the plugin. After editing it by hand, "
                    "run `donereceipt trust` in your terminal.",
        "version": CONFIG_VERSION,
        "mode": "dry-run",
        "max_blocks_per_turn": 2,
        "gate_subagents": True,
        "verify": verify or [],
        "ignore": list(DEFAULT_IGNORE),
        "test_files": list(DEFAULT_TEST_FILES),
        "weakening": {"mode": "record"},
        "receipts": {"markdown": True, "jsonl": True},
    }


class ConfigError(ValueError):
    pass


def _str_list(v) -> bool:
    return isinstance(v, list) and all(isinstance(x, str) for x in v)


def _dir_ok(d, root: str | None) -> bool:
    if not isinstance(d, str) or not d or "\x00" in d:
        return False
    if os.path.isabs(d):
        return False
    if root is None:
        return not norm(os.path.normpath(d)).startswith("..")
    full = os.path.normpath(os.path.join(root, d))
    return full == root or _inside(full, root) is not None


def _validate_verify_entry(v, where: str, root: str | None, problems: list) -> None:
    if not isinstance(v, dict):
        problems.append("%s must be an object" % where)
        return
    if not isinstance(v.get("run"), str) or not v["run"].strip():
        problems.append("%s needs a non-empty string 'run'" % where)
    if "name" in v and not isinstance(v["name"], str):
        problems.append("%s.name must be a string" % where)
    if "required" in v and not isinstance(v["required"], bool):
        problems.append("%s.required must be true or false" % where)
    if "dir" in v and not _dir_ok(v["dir"], root):
        problems.append("%s.dir must be a relative folder inside the project" % where)
    for key in ("also_accept", "allow_flags", "test_dirs"):
        if key in v and not _str_list(v[key]):
            problems.append("%s.%s must be a list of strings" % (where, key))
    test_dirs = v.get("test_dirs") if _str_list(v.get("test_dirs")) else []
    for d in test_dirs:
        if not _dir_ok(d, root):
            problems.append("%s.test_dirs entry '%s' must be a folder inside the project" % (where, printable(d, 60)))
    if v.get("allow_extra_args", "flags") not in EXTRA_ARG_POLICIES:
        problems.append("%s.allow_extra_args must be none|flags|any" % where)


def validate_config(cfg, root: str | None = None) -> list:
    """Return a list of human-readable problems (empty = valid).  Total:
    checks every type the hooks rely on and never raises."""
    try:
        return _validate(cfg, root)
    except Exception as exc:  # noqa: BLE001 - validation itself must not throw
        return ["config could not be checked (%s)" % exc.__class__.__name__]


def _validate(cfg, root):
    problems = []
    if not isinstance(cfg, dict):
        return ["config is not a JSON object"]
    if cfg.get("mode", "dry-run") not in MODES:
        problems.append("mode must be one of %s" % ", ".join(MODES))
    mb = cfg.get("max_blocks_per_turn", 2)
    if not isinstance(mb, int) or isinstance(mb, bool) or mb < 0 or mb > 8:
        problems.append("max_blocks_per_turn must be an integer 0-8 (Claude Code caps at 8)")
    if not isinstance(cfg.get("gate_subagents", True), bool):
        problems.append("gate_subagents must be true or false")
    verify = cfg.get("verify", [])
    if not isinstance(verify, list):
        problems.append("verify must be a list")
        verify = []
    names = set()
    for i, v in enumerate(verify):
        _validate_verify_entry(v, "verify[%d]" % i, root, problems)
        if isinstance(v, dict) and isinstance(v.get("run"), str):
            name = v.get("name") if isinstance(v.get("name"), str) else v["run"]
            if name in names:
                problems.append("verify name '%s' is duplicated" % printable(name, 60))
            names.add(name)
    for key in ("ignore", "test_files"):
        if key in cfg and not _str_list(cfg[key]):
            problems.append("%s must be a list of strings" % key)
    w = cfg.get("weakening", {})
    if not isinstance(w, dict):
        problems.append("weakening must be an object")
    else:
        if w.get("mode", "record") not in WEAKENING_MODES:
            problems.append("weakening.mode must be one of %s" % ", ".join(WEAKENING_MODES))
        if "strict_block" in w and not _str_list(w["strict_block"]):
            problems.append("weakening.strict_block must be a list of strings")
    r = cfg.get("receipts", {})
    if not isinstance(r, dict) or not all(isinstance(r.get(k, True), bool) for k in ("markdown", "jsonl")):
        problems.append("receipts must be an object with true/false markdown and jsonl")
    profiles = cfg.get("profiles", [])
    if not isinstance(profiles, list):
        problems.append("profiles must be a list")
    else:
        for i, p in enumerate(profiles):
            if not isinstance(p, dict):
                problems.append("profiles[%d] must be an object" % i)
                continue
            if not _str_list(p.get("paths", [])):
                problems.append("profiles[%d].paths must be a list of strings" % i)
            if "dir" in p and not _dir_ok(p["dir"], root):
                problems.append("profiles[%d].dir must be a relative folder inside the project" % i)
            pv = p.get("verify", [])
            if not isinstance(pv, list):
                problems.append("profiles[%d].verify must be a list" % i)
                continue
            for j, v in enumerate(pv):
                _validate_verify_entry(v, "profiles[%d].verify[%d]" % (i, j), root, problems)
    if cfg.get("profiles_fallback", "root") not in ("root", "none"):
        problems.append("profiles_fallback must be root or none")
    return problems


def normalize_config(user) -> dict:
    """Merge a (validated) user config over the defaults and fill entry
    defaults.  Never raises on odd types; validate_config reports them."""
    cfg = default_config()
    if isinstance(user, dict):
        cfg.update(user)
    entries = cfg.get("verify") if isinstance(cfg.get("verify"), list) else []
    for v in entries:
        if isinstance(v, dict):
            v.setdefault("name", v.get("run"))
            v.setdefault("required", True)
            v.setdefault("dir", ".")
            v.setdefault("also_accept", [])
            v.setdefault("allow_extra_args", "flags")
    return cfg


def load_config(root: str) -> dict | None:
    """Load .donereceipt.json merged over defaults. None if absent.
    Raises ConfigError on unreadable or invalid JSON."""
    path = os.path.join(root, CONFIG_NAME)
    if not os.path.isfile(path):
        return None
    try:
        with open(path, "r", encoding="utf-8") as fh:
            user = json.load(fh)
    except (OSError, ValueError) as exc:
        raise ConfigError("cannot read %s: %s" % (CONFIG_NAME, exc.__class__.__name__))
    if not isinstance(user, dict):
        raise ConfigError("%s is not a JSON object" % CONFIG_NAME)
    return normalize_config(user)


def write_config(root: str, cfg: dict) -> str:
    path = os.path.join(root, CONFIG_NAME)
    _atomic_write(path, json.dumps(cfg, indent=2) + "\n")
    return path


# ---------------------------------------------------------------- state

def state_path(root: str, session_id: str) -> str:
    """The project MIRROR of the session state (readable, not trusted)."""
    return os.path.join(data_dir(root), "state", _safe_id(session_id) + ".json")


def new_state(session_id: str) -> dict:
    return {
        "session_id": session_id,
        "created_at": now_iso(),
        "seq": 0,
        "turn": 1,
        "turn_started_at": now_iso(),
        "turn_started_ts": time.time(),
        "turn_start_seq": 0,
        "edits": {},
        "last_code_edit_seq": 0,
        "verify": {},
        "turn_verify_log": [],
        "turn_flags": [],
        "pending_flags": {},
        "bash_starts": {},
        "turn_tamper": [],
        "blocks": {},
        "last_decision": None,
    }


def add_notice(st: dict, text: str) -> None:
    """Something worth telling the user that does NOT change the verdict
    (F8): e.g. `git clean -fd` removed DoneReceipt's project files.  A
    deletion cannot change what DoneReceipt decides (the accepted settings
    and the authoritative state live in the private store), so it is
    reported neutrally on the receipt, not as tampering."""
    lst = st.setdefault("turn_notices", [])
    if text not in lst:
        lst.append(text)


def add_tamper(st: dict, reason: str, by_claude: bool = False) -> None:
    """Record something that changed DoneReceipt's own files or settings
    during the session.  The turn's receipt becomes UNVERIFIED.

    by_claude=True only when one of Claude's tool calls did it (an edit tool
    on the file, or the change happened while a Claude Bash command ran).
    Otherwise the block reason does not tell Claude that it made the change."""
    lst = st.setdefault("turn_tamper", [])
    if reason not in lst:
        lst.append(reason)
    st.setdefault("_new_tamper", []).append(reason)
    if by_claude:
        st["turn_tamper_by_claude"] = True


def _read_json(path: str):
    try:
        with open(path, "r", encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return None


def _read_bytes(path: str):
    try:
        with open(path, "rb") as fh:
            return fh.read()
    except OSError:
        return None


UNWRITABLE = ("DoneReceipt's project state (%s) could not be written: the project folder or .donereceipt/ was made "
              "read-only or replaced by a file during the session")


def _mirror_writable(mirror: str) -> bool:
    """Could the project mirror be written now?  Walks up to the first path
    that exists: it must be a directory we can write into (a file there,
    e.g. `.donereceipt/state` replaced by a file, means no)."""
    d = os.path.dirname(mirror)
    while True:
        if os.path.lexists(d):
            return os.path.isdir(d) and os.access(d, os.W_OK | os.X_OK) and \
                (not os.path.exists(mirror) or os.access(mirror, os.W_OK))
        parent = os.path.dirname(d)
        if parent == d:
            return False
        d = parent


def _open_lock(path: str):
    try:
        if _is_private(path):
            _private_dirs(path)
        else:
            os.makedirs(os.path.dirname(path), exist_ok=True)
        fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
        return os.fdopen(fd, "a+")
    except OSError:
        return None   # no lock: concurrent hooks may lose an update, the decision is still made


@contextmanager
def locked_state(root: str, session_id: str):
    """Yield the session state under an exclusive lock and save it after.

    The authoritative copy is in the private store; the project copy is a
    mirror for people and the CLI.  If the mirror was changed or deleted by
    anything but this function, that is recorded as tampering.  If the
    private store cannot be written, the project copy is used alone and
    the state says so (`private_store`: false).

    Saving never raises (H2): the caller's decision is already made, and an
    agent must not be able to cancel a block by making the project
    unwritable (`chmod -R a-w .`).  A project mirror that cannot be written
    is recorded as tampering (before the decision when it is visible up
    front, otherwise for the next decision).  `state["_new_tamper"]` lists
    what this call found, so a Bash hook can attribute it to the command."""
    mirror = state_path(root, session_id)
    auth = trusted_state_path(root, session_id)
    private_ok = True
    try:
        _private_dirs(auth)
    except OSError:
        private_ok = False
    lock_fh = _open_lock((auth if private_ok else mirror) + ".lock")
    try:
        if fcntl is not None and lock_fh is not None:
            fcntl.flock(lock_fh.fileno(), fcntl.LOCK_EX)
        mirror_bytes = _read_bytes(mirror)
        state = _read_json(auth) if private_ok else _read_json(mirror)
        rel_mirror = norm(os.path.relpath(mirror, root))
        if not isinstance(state, dict):
            state = new_state(session_id)
            if private_ok and mirror_bytes:
                add_tamper(state, "DoneReceipt's private record of this session was missing while the project "
                                  "copy existed (the private store was deleted, or the project copy was planted)")
        elif private_ok and state.get("mirror_sha"):
            if mirror_bytes is None:
                # F8: a deletion (e.g. `git clean -fd`) changes nothing DoneReceipt
                # decides: this record is the authoritative copy.  Reported, neutrally.
                add_notice(state, "the project copy of the session state (%s) was removed during the turn; "
                                  "DoneReceipt's own copy outside the project is unaffected" % rel_mirror)
            elif sha256_bytes(mirror_bytes) != state["mirror_sha"]:
                add_tamper(state, "the state file %s was changed by something other than DoneReceipt" % rel_mirror)
        if private_ok and (state.get("mirror_sha") or state.get("mirror_unwritable")) \
                and not _mirror_writable(mirror):
            add_tamper(state, UNWRITABLE % rel_mirror)
        state["private_store"] = private_ok
        yield state
        state.pop("_new_tamper", None)
        had_mirror = bool(state.pop("mirror_sha", None)) or bool(state.get("mirror_unwritable"))
        text = json.dumps(state, indent=1)
        try:
            _atomic_write(mirror, text)
            state.pop("mirror_unwritable", None)
            state["mirror_sha"] = sha256_bytes(text.encode("utf-8"))
        except OSError:
            if private_ok and had_mirror:
                # It was writable earlier in this session: something made it
                # unwritable.  Recorded for the next decision (H2).
                state["mirror_unwritable"] = True
                add_tamper(state, UNWRITABLE % rel_mirror)
                state.pop("_new_tamper", None)
            elif not state.get("mirror_write_failed_logged"):
                state["mirror_write_failed_logged"] = True
                log_error(root, "locked_state: the project state mirror could not be written")
        if private_ok:
            try:
                _atomic_write(auth, json.dumps(state, indent=1))
            except OSError:
                log_error(root, "locked_state: private store not writable")
    finally:
        if fcntl is not None and lock_fh is not None:
            try:
                fcntl.flock(lock_fh.fileno(), fcntl.LOCK_UN)
            except OSError:
                pass
        if lock_fh is not None:
            lock_fh.close()


def read_state(root: str, session_id: str) -> dict | None:
    return _read_json(state_path(root, session_id))


def latest_state(root: str) -> dict | None:
    sdir = os.path.join(data_dir(root), "state")
    try:
        files = [os.path.join(sdir, f) for f in os.listdir(sdir) if f.endswith(".json")]
    except OSError:
        return None
    if not files:
        return None
    files.sort(key=lambda f: os.path.getmtime(f), reverse=True)
    return _read_json(files[0])


def next_seq(state: dict) -> int:
    state["seq"] = int(state.get("seq", 0)) + 1
    return state["seq"]


# ---------------------------------------------------------------- errors

def log_error(root: str | None, where: str) -> None:
    """Append the current exception (type, message, file:line frames only)
    to .donereceipt/errors.log.  Never raises."""
    try:
        etype, evalue, tb = sys.exc_info()
        frames = traceback.extract_tb(tb)[-4:] if tb else []
        where_lines = " <- ".join("%s:%d" % (os.path.basename(f.filename), f.lineno) for f in reversed(frames))
        msg = str(evalue)[:200].replace("\n", " ")
        line = "%s %s %s: %s [%s]\n" % (now_iso(), where, getattr(etype, "__name__", "?"), msg, where_lines)
        candidates = []
        if root:
            candidates.append(data_dir(root))
        pdata = os.environ.get("CLAUDE_PLUGIN_DATA")
        if pdata:
            candidates.append(pdata)
        for d in candidates:
            try:
                os.makedirs(d, exist_ok=True)
                with open(os.path.join(d, "errors.log"), "a", encoding="utf-8") as fh:
                    fh.write(line)
                return
            except OSError:
                continue
    except Exception:  # noqa: BLE001 - logging must never raise
        pass
