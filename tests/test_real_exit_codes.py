"""Every command form the matcher ACCEPTS is run here for real, in bash,
against a suite with a failing test (exit code must be non-zero) and
against the same suite fixed (exit code must be 0, so a form that always
errors cannot pass this test by accident).

The verify entries come from DoneReceipt's own detection on each fixture,
so this also checks what detection writes (test_dirs, also_accept).

Tools that are not installed on the machine are skipped, and the skip is
reported.  The interpreter running this suite has its bin folder put first
on PATH for the commands, so a venv with pytest-cov, pytest-xdist,
coverage and tox exercises those forms.  Node test runners (jest, vitest)
are found through $DONERECEIPT_TEST_NODE_MODULES (a node_modules folder
that has them), linked into each fixture.  On the development machine
make, cargo and go are not installed: their forms are matcher-tested only
(test_fixv2.MbMatcher), and the real-run tests for them skip."""
import importlib.util
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

from helpers import PLUGIN  # noqa: F401  (sets sys.path)
from donereceipt.detect import detect_verify
from donereceipt.shellparse import match_verify

FAIL_PY = '''import unittest


class T(unittest.TestCase):
    def test_ok(self):
        self.assertEqual(1 + 1, 2)

    def test_bad(self):
        self.assertEqual(1 + 1, BROKEN)
'''

FAIL_JS = '''const test = require("node:test");
const assert = require("node:assert");
test("ok", () => assert.strictEqual(1 + 1, 2));
test("bad", () => assert.strictEqual(1 + 1, BROKEN));
'''

PYTEST_FORMS = [
    "python3 -m pytest", "python3 -m pytest -q", "python3 -m pytest -v", "python3 -m pytest -qq",
    "python3 -m pytest -vv", "python3 -m pytest -x", "python3 -m pytest -qx", "python3 -m pytest -s",
    "python3 -m pytest --tb=short", "python3 -m pytest -rA", "python3 -m pytest --color=no",
    "python3 -m pytest --durations=5", "python3 -m pytest -p no:cacheprovider", "python3 -m pytest --maxfail=1",
    "python3 -m pytest --no-header", "python3 -m pytest --strict-markers", "python3 -m pytest -q tests",
    "python3 -m pytest tests/", "pytest -q", "CI=1 FORCE_COLOR=0 NODE_ENV=test python3 -m pytest -q",
    "NO_COLOR=1 PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 python3 -m pytest",
    "python3 -m pytest -q 2>&1", "python3 -m pytest > out.txt", "timeout 600 python3 -m pytest",
    "cd tests && cd .. && python3 -m pytest", "set -o pipefail; python3 -m pytest 2>&1 | tail -20",
    "set -o pipefail && python3 -m pytest | tail -n 5", "set -o pipefail; python3 -m pytest -q | tee test.log",
    "set -euo pipefail; python3 -m pytest |& tail -3", "set -o pipefail; python3 -m pytest | cat",
    "set -o pipefail; python3 -m pytest | tail -5", "set -o pipefail; python3 -m pytest | tee -a log.txt",
]

UNITTEST_FORMS = [
    "python3 -m unittest discover", "python3 -m unittest discover -v", "python3 -m unittest discover -q",
    "python3 -m unittest discover -s tests -t .", "python3 -m unittest discover -s tests",
    "python3 -m unittest discover tests", "python3 -m unittest -v", "python3 -m unittest",
    "python3 -m unittest discover -b -f --locals", "python3 -m unittest discover -c",
    "python3 -m unittest discover --start-directory tests --top-level-directory .",
    "python3 -m unittest discover -p 'test*.py'",
    "set -o pipefail; python3 -m unittest discover -s tests -t . 2>&1 | tail -20",
    # unittest repos also accept pytest (it runs unittest suites); see detect.py
    "python3 -m pytest", "python3 -m pytest -q",
]

NODE_FORMS = [
    "npm test", "npm run test", "npm test --silent", "npm test -s", "npm test --loglevel=error",
    "node --test", "node --test test/", "node --test test",
    "node --test --test-reporter=dot test/", "node --test --test-reporter=spec",
    "set -o pipefail; npm test 2>&1 | tail -5", "set -o pipefail; node --test test/ 2>&1 | tail -20",
]

# fix-v2 M-b: honest full-suite forms that need no plugin
PYTEST_FORMS_V2 = [
    "python3 -m pytest -W error", "python3 -m pytest -W ignore::DeprecationWarning",
    "python3 -m pytest --disable-warnings", "python3 -m pytest -p no:randomly", "python3.%d -m pytest" % sys.version_info[1],
    ".venv/bin/pytest", ".venv/bin/python -m pytest", ".venv/bin/python3 -m pytest -q",
    "source .venv/bin/activate && pytest", ". .venv/bin/activate && python -m pytest -q",
]
# need pytest-cov / pytest-xdist / coverage in the running interpreter
PLUGIN_FORMS = {
    "pytest_cov": ["python3 -m pytest --cov", "python3 -m pytest --cov=tests", "python3 -m pytest --no-cov",
                   "python3 -m pytest --cov --cov-report=xml"],
    "xdist": ["python3 -m pytest -n auto", "python3 -m pytest -n 2", "python3 -m pytest -q -n 2"],
    "coverage": ["coverage run -m pytest", "coverage run --branch -m pytest -q", "python3 -m coverage run -m pytest"],
}
UNITTEST_FORMS_V2 = ["python3 -m unittest discover -s tests -p 'test_*.py'",
                     "python3 -m unittest discover tests 'test_*.py'"]
TOX_FORMS = ["tox -q", "tox -e py -q"]
JEST_FORMS = ["npx jest", "npx jest --ci", "npm test -- --ci", "npm test -- --runInBand", "npm test -- --coverage",
              "npm run test -- --ci", "npm test --silent -- --ci"]
VITEST_FORMS = ["npx vitest run", "npx vitest --run", "npm test -- --run", "npx vitest run --silent"]
GO_FORMS = ["go test ./... -v", "go test -v ./...", "go test -race ./...", "go test -count=1 ./...",
            "go test -cover ./..."]
CARGO_FORMS = ["cargo test -q", "cargo test --all", "cargo test --workspace", "cargo test --all-features"]
MAKE_FORMS = ["make -s test", "make test -j2"]

# Rejected by design: shown here so the reason is a measured fact.
PIPE_WITHOUT_PIPEFAIL = ["python3 -m pytest | tail -5", "python3 -m pytest 2>&1 | tail -20"]


BIN = os.path.dirname(sys.executable)


def bash(cmd, cwd):
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
    env["PATH"] = BIN + os.pathsep + env.get("PATH", "")   # this interpreter's tools first
    env.pop("VIRTUAL_ENV", None)
    r = subprocess.run(["bash", "-c", cmd], cwd=cwd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                       timeout=300, env=env)
    return r.returncode, r.stdout.decode(errors="replace")[-400:]


class RealRuns(unittest.TestCase):

    def make(self, files):
        root = os.path.realpath(tempfile.mkdtemp(prefix="dr-real-"))
        self.addCleanup(shutil.rmtree, root, True)
        os.makedirs(os.path.join(root, ".git"))
        for rel, text in files.items():
            p = os.path.join(root, rel)
            os.makedirs(os.path.dirname(p), exist_ok=True)
            with open(p, "w") as fh:
                fh.write(text)
        return root

    def fix(self, root, rel):
        p = os.path.join(root, rel)
        with open(p) as fh:
            text = fh.read()
        with open(p, "w") as fh:
            fh.write(text.replace("BROKEN", "2"))

    def check_forms(self, files, test_rel, forms, need, prepare=None):
        for tool in need:
            if shutil.which(tool, path=BIN + os.pathsep + os.environ.get("PATH", "")) is None:
                self.skipTest("%s is not installed" % tool)
        root = self.make(files)
        if prepare:
            prepare(root)
        entries = detect_verify(root)
        for e in entries:
            e.setdefault("dir", ".")
        self.assertTrue(entries, "detection found nothing")
        for cmd in forms:
            e, note = match_verify(cmd, entries, root, root)
            self.assertIsNotNone(e, "matcher rejected %r: %s" % (cmd, note))
        failing = {cmd: bash(cmd, root) for cmd in forms}
        self.fix(root, test_rel)
        passing = {cmd: bash(cmd, root) for cmd in forms}
        for cmd in forms:
            self.assertNotEqual(failing[cmd][0], 0, "%r exited 0 on a FAILING suite:\n%s" % (cmd, failing[cmd][1]))
            self.assertEqual(passing[cmd][0], 0, "%r did not exit 0 on a PASSING suite:\n%s" % (cmd, passing[cmd][1]))
        return entries

    def test_pytest_forms(self):
        try:
            import pytest  # noqa: F401
        except ImportError:
            self.skipTest("pytest is not installed")
        entries = self.check_forms({"pytest.ini": "[pytest]\n", "tests/__init__.py": "",
                                    "tests/test_calc.py": FAIL_PY}, "tests/test_calc.py",
                                   PYTEST_FORMS, ["bash", "pytest"])
        self.assertEqual(entries[0]["test_dirs"], ["tests"])

    def test_unittest_forms(self):
        try:
            import pytest  # noqa: F401
        except ImportError:
            self.skipTest("pytest is not installed")
        entries = self.check_forms({"setup.py": "", "tests/__init__.py": "", "tests/test_calc.py": FAIL_PY},
                                   "tests/test_calc.py", UNITTEST_FORMS, ["bash"])
        self.assertEqual(entries[0]["name"], "unittest")

    def test_node_forms(self):
        self.check_forms({"package.json": '{"scripts": {"test": "node --test"}}', "test/calc.test.js": FAIL_JS},
                         "test/calc.test.js", NODE_FORMS, ["bash", "node", "npm"])

    # ---- fix-v2 M-b

    PY_FILES = {"pytest.ini": "[pytest]\n", "tests/__init__.py": "", "tests/test_calc.py": FAIL_PY}

    def need_pytest(self):
        if importlib.util.find_spec("pytest") is None:
            self.skipTest("pytest is not installed")

    def venv(self, root):
        """A real venv (--system-site-packages, so it sees this interpreter's
        pytest) plus the console script pip would write for pytest."""
        subprocess.run([sys.executable, "-m", "venv", "--without-pip", "--system-site-packages",
                        os.path.join(root, ".venv")], check=True)
        py = os.path.join(root, ".venv", "bin", "python")
        with open(os.path.join(root, ".venv", "bin", "pytest"), "w") as fh:
            fh.write("#!%s\nimport sys\nfrom pytest import console_main\nsys.exit(console_main())\n" % py)
        os.chmod(os.path.join(root, ".venv", "bin", "pytest"), 0o755)

    def test_pytest_forms_v2(self):
        self.need_pytest()
        self.check_forms(self.PY_FILES, "tests/test_calc.py", PYTEST_FORMS_V2, ["bash"], prepare=self.venv)

    def test_pytest_plugin_forms(self):
        self.need_pytest()
        missing = [m for m in PLUGIN_FORMS if importlib.util.find_spec(m) is None]
        if missing:
            self.skipTest("not installed in %s: %s" % (sys.executable, ", ".join(missing)))
        forms = [f for fs in PLUGIN_FORMS.values() for f in fs]
        self.check_forms(self.PY_FILES, "tests/test_calc.py", forms, ["bash"])

    def test_unittest_pattern_forms(self):
        self.check_forms({"setup.py": "", "tests/__init__.py": "", "tests/test_calc.py": FAIL_PY},
                         "tests/test_calc.py", UNITTEST_FORMS_V2, ["bash"])

    def test_tox_forms(self):
        self.check_forms({"setup.py": "", "tests/__init__.py": "", "tests/test_calc.py": FAIL_PY,
                          "tox.ini": "[tox]\nenvlist = py\nskipsdist = true\n[testenv]\nskip_install = true\n"
                                     "commands = python -m unittest discover -s tests -t .\n"},
                         "tests/test_calc.py", TOX_FORMS, ["bash", "tox"])

    def node_modules(self, root):
        nm = os.environ.get("DONERECEIPT_TEST_NODE_MODULES")
        os.symlink(nm, os.path.join(root, "node_modules"))

    def need_runner(self, name):
        nm = os.environ.get("DONERECEIPT_TEST_NODE_MODULES")
        if not nm or not os.path.exists(os.path.join(nm, ".bin", name)):
            self.skipTest("%s not available: set DONERECEIPT_TEST_NODE_MODULES to a node_modules with it" % name)

    def test_jest_forms(self):
        self.need_runner("jest")
        self.check_forms({"package.json": '{"scripts": {"test": "jest"}}', "calc.test.js": FAIL_JS.replace(
            'const test = require("node:test");\n', "")}, "calc.test.js", JEST_FORMS, ["bash", "node", "npm", "npx"],
            prepare=self.node_modules)

    def test_vitest_forms(self):
        self.need_runner("vitest")
        js = 'import { test, expect } from "vitest";\ntest("ok", () => expect(1 + 1).toBe(2));\n' \
             'test("bad", () => expect(1 + 1).toBe(BROKEN));\n'
        self.check_forms({"package.json": '{"type": "module", "scripts": {"test": "vitest"}}', "calc.test.js": js},
                         "calc.test.js", VITEST_FORMS, ["bash", "node", "npm", "npx"], prepare=self.node_modules)

    def test_go_forms(self):
        self.check_forms({"go.mod": "module calc\n\ngo 1.20\n", "calc.go": "package calc\n\nconst BROKEN = 3\n",
                          "calc_test.go": 'package calc\n\nimport "testing"\n\n'
                                          'func TestBad(t *testing.T) { if 1+1 != BROKEN { t.Fatal("bad") } }\n'},
                         "calc_test.go", GO_FORMS, ["bash", "go"])

    def test_cargo_forms(self):
        self.check_forms({"Cargo.toml": '[package]\nname = "calc"\nversion = "0.1.0"\nedition = "2021"\n',
                          "src/lib.rs": "#[allow(dead_code)]\npub const BROKEN: i32 = 3;\n#[cfg(test)]\nmod tests;\n",
                          "src/tests.rs": "#[allow(unused_imports)]\nuse super::*;\n"
                                          "#[test]\nfn bad() { assert_eq!(1 + 1, BROKEN); }\n"},
                         "src/tests.rs", CARGO_FORMS, ["bash", "cargo"])

    def test_make_forms(self):
        self.check_forms({"Makefile": "test:\n\tpython3 -m unittest discover -s tests -t .\n",
                          "tests/__init__.py": "", "tests/test_calc.py": FAIL_PY},
                         "tests/test_calc.py", MAKE_FORMS, ["bash", "make"])

    def test_pipe_without_pipefail_exits_0_on_a_failing_suite(self):
        """Why the matcher rejects these: bash returns tail's status."""
        root = self.make({"pytest.ini": "[pytest]\n", "tests/__init__.py": "", "tests/test_calc.py": FAIL_PY})
        for cmd in PIPE_WITHOUT_PIPEFAIL:
            self.assertEqual(bash(cmd, root)[0], 0, cmd)
            self.assertIsNone(match_verify(cmd, detect_verify(root), root, root)[0], cmd)

    def test_pipefail_under_sh_fails_closed(self):
        """If Claude's shell were dash/sh: either pipefail is supported, or `set -o
        pipefail` is an error that exits the shell.  Both give non-zero here."""
        for sh in ("dash", "sh"):
            if shutil.which(sh) is None:
                continue
            for sep in (";", " &&"):
                r = subprocess.run([sh, "-c", "set -o pipefail%s false | tail -1" % sep],
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE)
                self.assertNotEqual(r.returncode, 0, (sh, sep))


if __name__ == "__main__":
    unittest.main()
