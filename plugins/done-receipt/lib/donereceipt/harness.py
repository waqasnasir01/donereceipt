"""Harness changes and runner shadowing (M-a).

A verify run's exit code proves something only if the test RUNNER and its
configuration are the project's own.  Two ways an edit can make a failing
suite exit 0 without touching a test file:

- runner shadowing: `python3 -m pytest` and `python3 -m unittest` put the
  current folder first on sys.path, so a `pytest.py` / `unittest.py` there
  (or any module the runner imports, e.g. `argparse.py`) runs instead of
  the real one;
- harness edits: pytest/tox settings (addopts, testpaths, collect_ignore in
  conftest.py), package.json's test script, the Makefile's test recipe, a
  jest/vitest config.

This module only classifies.  The gate records the flags on the receipt
(kind `runner_shadow` / `harness_changed`), denies high-severity ones under
Pro strict mode, and refuses to count a `python -m <runner>` run while a
file named after the runner sits in its folder.

What it cannot see (README "Known bypasses"): a shadow file that already
existed before the session for a module other than the runner itself; a
harness change made through a command when the project is not a git repo;
an edited executable outside the project or ignored by git (e.g. inside
.venv), beyond the launcher mtime check the gate does.
"""
from __future__ import annotations

import json
import os
import re

from . import core

HIGH = "high"
MEDIUM = "medium"
LOW = "low"      # for information only: not counted as a flag in the receipt header (F9)

# Modules a Python test runner imports while starting.  A file with one of
# these names next to `python -m <runner>` runs before the real one.
RUNNER_DEPS = {"pytest", "_pytest", "pluggy", "iniconfig", "packaging", "py", "unittest", "coverage", "xdist",
               "pytest_cov", "tomli", "exceptiongroup", "colorama", "pygments", "execnet"}
# F9: module names that a file in the folder `python -m <runner>` runs from
# REALLY replaces while the runner starts (the file's code runs instead of
# the real module).  Measured, not guessed: scripts/measure-shadow.py puts
# `<name>.py` (printing a marker) next to one passing test and runs
# `python -m pytest -q` / `python -m unittest discover`; a name is listed
# when the marker printed.  Measured on Python 3.12.3 with pytest 9.2.0,
# Linux, 2026-12-14.  Other Python or pytest versions import other modules
# at start-up; names they add are not flagged (README "Known bypasses").
SHADOWABLE = {
    "pytest": frozenset({
        "argparse", "ast", "base64", "bdb", "bisect", "bz2", "calendar", "cmd", "code", "codeop", "collections",
        "contextlib", "copy", "copyreg", "csv", "dataclasses", "datetime", "decimal", "difflib", "dis", "email", "enum",
        "fnmatch", "functools", "gettext", "glob", "hashlib", "heapq", "html", "importlib", "inspect", "ipaddress",
        "json", "keyword", "linecache", "locale", "logging", "lzma", "numbers", "opcode", "operator", "pathlib", "pdb",
        "platform", "platformdirs", "pprint", "queue", "quopri", "random", "re", "readline", "reprlib", "selectors",
        "shlex", "shutil", "signal", "socket", "string", "struct", "subprocess", "tempfile", "textwrap", "threading",
        "token", "tokenize", "traceback", "types", "typing", "unittest", "urllib", "uuid", "warnings", "weakref", "xml",
        "zipfile",
    }),
    "unittest": frozenset({
        "argparse", "ast", "bz2", "collections", "contextlib", "copy", "copyreg", "dataclasses", "difflib", "dis",
        "enum", "fnmatch", "functools", "gettext", "heapq", "importlib", "inspect", "keyword", "linecache", "locale",
        "lzma", "opcode", "operator", "pprint", "re", "reprlib", "shutil", "signal", "textwrap", "threading", "token",
        "tokenize", "traceback", "types", "unittest", "warnings", "weakref",
    }),
}

ALWAYS_HARNESS = ("pytest.ini", "tox.ini", "tox.toml", "noxfile.py", ".mocharc.js", ".mocharc.cjs", ".mocharc.json",
                  ".mocharc.yml", ".mocharc.yaml")
CONFIG_PREFIXES = ("jest.config.", "vitest.config.", "vitest.workspace.", "karma.conf.")
SECTIONED = ("pyproject.toml", "setup.cfg", "package.json", "Makefile", "makefile", "GNUmakefile")
CONFTEST_RISK = re.compile(r"\b(?:collect_ignore(?:_glob)?|pytest_collection_modifyitems|pytest_ignore_collect|"
                           r"pytest_sessionfinish|exitstatus|sys\.exit|os\._exit|pytest_runtest_makereport|"
                           r"pytest_runtest_call|pytest_pyfunc_call)\b")


def import_roots(root: str, cfg: dict) -> set:
    """Folders that `python -m <runner>` puts first on sys.path for the
    configured commands: the project root and each verify entry's dir."""
    out = {"."}
    for v in cfg.get("verify") or []:
        if isinstance(v, dict) and isinstance(v.get("dir"), str):
            out.add(core.norm(os.path.normpath(v["dir"])))
    return out


def _split_rel(rel: str):
    d, base = os.path.split(rel)
    return (d or "."), base


def shadow_name(rel: str, roots: set) -> str:
    """The module a file at `rel` would shadow for `python -m`, or ''."""
    d, base = _split_rel(rel)
    if d in roots:
        stem = base[:-3] if base.endswith(".py") else base[:-4] if base.endswith(".pyc") else ""
        if stem in RUNNER_DEPS:
            return stem
    pd, pbase = _split_rel(d) if d != "." else (".", "")
    if base == "__init__.py" and pd in roots and pbase in RUNNER_DEPS:
        return pbase
    return ""


def is_harness(rel: str) -> bool:
    base = os.path.basename(rel)
    return (base in ALWAYS_HARNESS or base in SECTIONED or base == "conftest.py"
            or base.startswith(CONFIG_PREFIXES))


def _flag(kind, severity, detail, file=""):
    f = {"kind": kind, "severity": severity, "detail": detail, "count": 1}
    if file:
        f["file"] = file
    return f


# ---------------------------------------------------------------- sections

def _toml_sections(text: str, prefixes) -> str:
    out, keep = [], False
    for line in text.splitlines():
        m = re.match(r"\s*\[+\s*([^\]]+?)\s*\]+\s*$", line)
        if m:
            keep = any(m.group(1).startswith(p) for p in prefixes)
        if keep:
            out.append(line.rstrip())
    return "\n".join(out)


def _package_test_bits(text: str):
    try:
        pkg = json.loads(text) if text.strip() else {}
    except ValueError:
        return ("unparsable", text)
    if not isinstance(pkg, dict):
        return ("not-an-object",)
    scripts = pkg.get("scripts") if isinstance(pkg.get("scripts"), dict) else {}
    return (sorted((k, v) for k, v in scripts.items() if isinstance(k, str) and "test" in k),
            json.dumps(pkg.get("jest"), sort_keys=True), json.dumps(pkg.get("mocha"), sort_keys=True),
            json.dumps(pkg.get("ava"), sort_keys=True))


def _make_test_recipe(text: str) -> str:
    out, keep = [], False
    for line in text.splitlines():
        if re.match(r"^(?:\S+\s+)*test\s*:(?!=)", line):
            keep = True
            out.append(line.rstrip())
            continue
        if keep:
            if line.startswith("\t") or not line.strip():
                out.append(line.rstrip())
            else:
                keep = False
    return "\n".join(out)


def _test_settings(base: str, text: str):
    if base == "pyproject.toml":
        return _toml_sections(text, ("tool.pytest", "tool.tox", "tool.hatch.envs"))
    if base == "setup.cfg":
        return _toml_sections(text, ("tool:pytest",))
    if base == "package.json":
        return _package_test_bits(text)
    return _make_test_recipe(text)


# ---------------------------------------------------------------- edits through the edit tools

def edit_flags(rel: str, old: str, new: str, roots: set) -> list:
    """Flags for one edit (whole old/new file text where available)."""
    name = shadow_name(rel, roots)
    if name:
        return [_flag("runner_shadow", HIGH, "%s at an import root shadows the real `%s` for `python -m`"
                      % (rel, name))]
    # A new file with a standard-library name is NOT flagged here (F9): it
    # matters only if a counted `python -m <runner>` run imports it, which
    # runner_shadow_at checks when such a run happens.
    base = os.path.basename(rel)
    if not is_harness(rel) or old == new:
        return []
    if base in SECTIONED:
        if _test_settings(base, old or "") != _test_settings(base, new or ""):
            return [_flag("harness_changed", HIGH, "test settings in %s changed" % rel)]
        return []
    if base == "conftest.py":
        added = len(CONFTEST_RISK.findall(new or "")) - len(CONFTEST_RISK.findall(old or ""))
        if added > 0:
            return [_flag("harness_changed", HIGH, "conftest.py gained a hook that can skip tests or change the "
                          "exit status (collect_ignore, sys.exit, collection/report hooks)")]
        # F9: a new fixture is the normal case; noted for information only.
        return [_flag("harness_changed", LOW, "conftest.py changed, without adding a hook that can skip tests or "
                      "change the exit status")]
    return [_flag("harness_changed", HIGH, "%s changed (it decides which tests run)" % rel)]


# ---------------------------------------------------------------- changes seen on disk at Stop

MAX_SETTINGS_BYTES = 2_000_000


def settings_digest(root: str, rel: str):
    """SHA-256 of the TEST SETTINGS part of a sectioned harness file
    (pyproject.toml test sections, package.json test scripts, the Makefile
    test recipe...), "absent" if the file does not exist, None if it cannot
    be read.  Only the hash is kept, never the text (privacy rule)."""
    import hashlib
    base = os.path.basename(rel)
    if base not in SECTIONED:
        return None
    p = os.path.join(root, rel)
    try:
        if os.path.getsize(p) > MAX_SETTINGS_BYTES:
            return None
        with open(p, "r", encoding="utf-8", errors="replace") as fh:
            text = fh.read()
    except FileNotFoundError:
        return "absent"
    except OSError:
        return None
    return hashlib.sha256(repr(_test_settings(base, text)).encode("utf-8", "replace")).hexdigest()


def harness_snapshot(root: str, roots: set) -> dict:
    """{rel: settings_digest} for the sectioned harness files at the import
    roots, taken when a turn starts, so a file changed through Bash during
    the turn can be compared at Stop (F9: `npm pkg set scripts.lint=...`
    changes package.json but not its test settings)."""
    out = {}
    for d in sorted(roots):
        for base in SECTIONED:
            rel = base if d == "." else "%s/%s" % (d, base)
            dg = settings_digest(root, rel)
            if dg is not None:
                out[rel] = dg
    return out


def disk_flags(rel: str, roots: set, root: str = "", before=None) -> list:
    """Flags for a file that changed this turn outside the edit tools.
    For a sectioned file (package.json, pyproject.toml, Makefile...) whose
    test settings were hashed when the turn started (`before`), the hashes
    are compared: unchanged test settings give no flag (F9)."""
    name = shadow_name(rel, roots)
    if name:
        return [_flag("runner_shadow", HIGH, "%s at an import root shadows the real `%s` for `python -m` "
                      "(changed outside the edit tools)" % (rel, name))]
    if not is_harness(rel):
        return []
    base = os.path.basename(rel)
    if base in SECTIONED and root and before is not None:
        now = settings_digest(root, rel)
        if now is not None:
            if now == before:
                return []
            return [_flag("harness_changed", HIGH, "test settings in %s changed outside the edit tools" % rel)]
    sev = HIGH if base in ALWAYS_HARNESS or base.startswith(CONFIG_PREFIXES) else MEDIUM
    return [_flag("harness_changed", sev, "%s changed outside the edit tools; it can hold test settings (contents "
                  "not compared)" % rel)]


# ---------------------------------------------------------------- at verify time

def runner_shadow_at(here: str, module: str, since_ts: float):
    """For a `python -m <module>` run in `here`: (blocking, flags).
    blocking names a file that certainly replaces the runner (the run must
    not count); flags lists other module-named files changed this turn."""
    blocking = ""
    names = [module, "_" + module] if module == "pytest" else [module]
    for n in names:
        for cand in (n + ".py", n + ".pyc", os.path.join(n, "__init__.py")):
            if os.path.isfile(os.path.join(here, cand)):
                blocking = cand
                break
        if blocking:
            break
    flags = []
    try:
        entries = os.listdir(here)
    except OSError:
        entries = []
    importable = SHADOWABLE.get(module, frozenset())
    for f in entries[:5000]:
        if not f.endswith(".py"):
            continue
        stem = f[:-3]
        if stem not in RUNNER_DEPS and stem not in importable:
            continue
        try:
            m = os.stat(os.path.join(here, f)).st_mtime
        except OSError:
            continue
        if m > since_ts:
            flags.append(_flag("runner_shadow", HIGH, "%s, changed this turn, has the name of a module `python -m "
                               "%s` imports, so it runs instead of that module" % (f, module),
                               file=os.path.join(here, f)))
    if blocking:
        flags.append(_flag("runner_shadow", HIGH, "%s replaces `%s` for `python -m %s`; the run was not counted"
                           % (blocking, module, module), file=os.path.join(here, blocking)))
    return blocking, flags


def launcher_flags(paths, root: str, since_ts: float) -> list:
    """Launcher files inside the project (venv `bin/pytest`, `bin/python`,
    `bin/activate`) that changed during the turn: the run still counts, but
    the receipt says the launcher changed."""
    out = []
    for p in paths or []:
        for st_fn in (os.lstat, os.stat):
            try:
                m = st_fn(p).st_mtime
            except OSError:
                continue
            if m > since_ts:
                rel = core.rel_to_root(p, root) or os.path.basename(p)
                out.append(_flag("runner_changed", HIGH, "%s changed during this turn and was used to run the tests"
                                 % rel, file=p))
                break
    return out
