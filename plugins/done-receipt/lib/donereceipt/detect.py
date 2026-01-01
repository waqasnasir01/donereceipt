"""Zero-config: detect a repo's verify commands from files at the root.

Detection reads only small manifest files (package.json, pyproject.toml,
Makefile, setup.cfg, tox.ini, pytest.ini) to find command names.  It never
runs anything.  The result is written to .donereceipt.json for the user to
check and edit; detection is a starting point, not a guarantee.
"""
from __future__ import annotations

import json
import os
import re

NPM_DEFAULT_TEST = 'echo "Error: no test specified" && exit 1'


def _read(path: str, limit: int = 256 * 1024) -> str:
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            return fh.read(limit)
    except OSError:
        return ""


def _entry(name, run, required=True, also_accept=None, why="", test_dirs=None):
    e = {"name": name, "run": run, "required": required}
    if also_accept:
        e["also_accept"] = also_accept
    if test_dirs:
        e["test_dirs"] = test_dirs
    if why:
        e["detected_from"] = why
    return e


SKIP_DIRS = {".git", "node_modules", ".venv", "venv", "env", "__pycache__", "dist", "build", "target", ".tox",
             ".mypy_cache", ".pytest_cache", ".donereceipt", "coverage", ".next", "vendor"}
PY_TEST_RX = re.compile(r"^(?:test_.*|.*_test)\.py$")
PY_LOOSE_RX = re.compile(r"^test.*\.py$")
JS_TEST_RX = re.compile(r"\.(?:test|spec)\.[cm]?[jt]sx?$")


def _scan_tests(root: str, limit: int = 20000):
    """Return (py_test_files, js_test_files, complete).  Relative paths.
    `complete` is False if the walk hit the limit (then no test_dirs are
    claimed, because "all tests are in tests/" was not checked)."""
    py, js, seen = [], [], 0
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS and not d.startswith(".")]
        rel_dir = os.path.relpath(dirpath, root)
        for f in filenames:
            seen += 1
            if seen > limit:
                return py, js, False
            rel = f if rel_dir == "." else os.path.join(rel_dir, f).replace(os.sep, "/")
            if PY_LOOSE_RX.match(f) or PY_TEST_RX.match(f):
                py.append(rel)
            elif JS_TEST_RX.search(f) or (f.endswith((".js", ".mjs", ".cjs", ".ts"))
                                          and (rel.startswith("test/") or "/test/" in rel)):
                js.append(rel)
    return py, js, True


def _single_top_dir(files: list):
    """The one top-level folder that holds every file in `files`, if any."""
    tops = {f.split("/", 1)[0] for f in files if "/" in f}
    if files and len(tops) == 1 and all("/" in f for f in files):
        return [tops.pop()]
    return None


def _node(root: str) -> list:
    pkg_path = os.path.join(root, "package.json")
    if not os.path.isfile(pkg_path):
        return []
    try:
        pkg = json.loads(_read(pkg_path))
    except ValueError:
        return []
    scripts = pkg.get("scripts") or {}
    if not isinstance(scripts, dict):
        return []
    if os.path.exists(os.path.join(root, "pnpm-lock.yaml")):
        pm = "pnpm"
    elif os.path.exists(os.path.join(root, "yarn.lock")):
        pm = "yarn"
    elif os.path.exists(os.path.join(root, "bun.lockb")) or os.path.exists(os.path.join(root, "bun.lock")):
        pm = "bun"
    else:
        pm = "npm"
    out = []
    test = scripts.get("test")
    if isinstance(test, str) and test.strip() and test.strip() != NPM_DEFAULT_TEST:
        run = "bun run test" if pm == "bun" else "%s test" % pm
        accept = ["%s run test" % pm] + (["npm t"] if pm == "npm" else [])
        test_dirs = None
        if re.fullmatch(r"node --test(?: [\w./-]+/?)?", test.strip()):
            # The script is Node's own runner: agents often call it directly.
            accept.append("node --test")
            _, js, complete = _scan_tests(root)
            test_dirs = _single_top_dir(js) if complete else None
        out.append(_entry("%s:test" % pm, run, True, accept, "package.json scripts.test", test_dirs))
    for key in ("typecheck", "type-check", "types", "tsc", "check-types"):
        if isinstance(scripts.get(key), str):
            out.append(_entry("%s:%s" % (pm, key), "%s run %s" % (pm, key), True, None,
                              "package.json scripts.%s" % key))
            break
    if isinstance(scripts.get("lint"), str):
        out.append(_entry("%s:lint" % pm, "%s run lint" % pm, False,
                          ["%s lint" % pm] if pm in ("yarn", "pnpm") else None, "package.json scripts.lint"))
    return out


def _python(root: str) -> list:
    pyproject = _read(os.path.join(root, "pyproject.toml"))
    setup_cfg = _read(os.path.join(root, "setup.cfg"))
    tox = _read(os.path.join(root, "tox.ini"))
    reqs = "".join(_read(os.path.join(root, f)) for f in
                   ("requirements.txt", "requirements-dev.txt", "requirements_dev.txt", "dev-requirements.txt"))
    has_py = bool(pyproject or setup_cfg or os.path.isfile(os.path.join(root, "setup.py"))
                  or os.path.isfile(os.path.join(root, "pytest.ini")))
    tests_dir = any(os.path.isdir(os.path.join(root, d)) for d in ("tests", "test"))
    if not has_py and not (tests_dir and _has_py_tests(root)):
        return []
    out = []
    py_tests, _, complete = _scan_tests(root)
    test_dirs = _single_top_dir(py_tests) if complete else None
    pytest_evidence = (
        os.path.isfile(os.path.join(root, "pytest.ini"))
        or "[tool.pytest" in pyproject
        or "[tool:pytest]" in setup_cfg
        or "[pytest]" in tox
        or os.path.isfile(os.path.join(root, "conftest.py"))
        or re.search(r"(?im)^\s*pytest\b", reqs) is not None
        or re.search(r"""["']pytest""", pyproject) is not None
    )
    if pytest_evidence:
        out.append(_entry("pytest", "python3 -m pytest", True,
                          ["pytest", "python -m pytest", "uv run pytest", "poetry run pytest"],
                          "pytest configuration", test_dirs))
    elif tests_dir and _has_py_tests(root):
        accept = ["python -m unittest discover", "python3 -m unittest", "python -m unittest"]
        if py_tests and complete and all(PY_TEST_RX.match(f.rsplit("/", 1)[-1]) for f in py_tests):
            # pytest collects the same files here (test_*.py / *_test.py) and runs
            # unittest TestCases; if it is not installed the run fails, it can't pass.
            accept += ["python3 -m pytest", "pytest", "python -m pytest"]
        out.append(_entry("unittest", "python3 -m unittest discover", True, accept,
                          "tests/ directory with test_*.py (no pytest config found)", test_dirs))
    if "[tool.mypy" in pyproject or os.path.isfile(os.path.join(root, "mypy.ini")):
        out.append(_entry("mypy", "mypy .", True, ["python3 -m mypy .", "python -m mypy ."], "mypy configuration"))
    if "[tool.ruff" in pyproject or os.path.isfile(os.path.join(root, "ruff.toml")) \
            or os.path.isfile(os.path.join(root, ".ruff.toml")):
        out.append(_entry("ruff", "ruff check .", False, ["python3 -m ruff check ."], "ruff configuration"))
    return out


def _has_py_tests(root: str) -> bool:
    for d in ("tests", "test"):
        p = os.path.join(root, d)
        try:
            for f in os.listdir(p):
                if (f.startswith("test_") or f.endswith("_test.py")) and f.endswith(".py"):
                    return True
        except OSError:
            continue
    return False


def _make(root: str) -> list:
    text = ""
    for name in ("Makefile", "makefile", "GNUmakefile"):
        text = _read(os.path.join(root, name))
        if text:
            break
    if not text:
        return []
    out = []
    if re.search(r"(?m)^test\s*:(?!=)", text):
        out.append(_entry("make:test", "make test", True, None, "Makefile target 'test'"))
    if re.search(r"(?m)^lint\s*:(?!=)", text):
        out.append(_entry("make:lint", "make lint", False, None, "Makefile target 'lint'"))
    return out


def _rust(root: str) -> list:
    if not os.path.isfile(os.path.join(root, "Cargo.toml")):
        return []
    return [_entry("cargo:test", "cargo test", True, None, "Cargo.toml"),
            _entry("cargo:clippy", "cargo clippy", False, None, "Cargo.toml")]


def _go(root: str) -> list:
    if not os.path.isfile(os.path.join(root, "go.mod")):
        return []
    return [_entry("go:test", "go test ./...", True, None, "go.mod"),
            _entry("go:vet", "go vet ./...", False, None, "go.mod")]


def detect_verify(root: str) -> list:
    """Return verify entries for the repo at root.

    If the Makefile has a `test` target it becomes the required test command
    and language-specific test commands are kept but marked not required
    (the Makefile is usually the project's own definition of "the tests")."""
    make = _make(root)
    langs = _node(root) + _python(root) + _rust(root) + _go(root)
    if any(e["name"] == "make:test" for e in make):
        for e in langs:
            if e["name"].endswith(":test") or e["name"] in ("pytest", "unittest"):
                e["required"] = False
                e["detected_from"] = e.get("detected_from", "") + " (not required: Makefile test target found)"
    seen, out = set(), []
    for e in make + langs:
        if e["name"] not in seen:
            seen.add(e["name"])
            out.append(e)
    return out
