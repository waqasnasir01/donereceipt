"""Which Bash commands count as running a verify command (F2 + benchmark findings).

Rule: per-tool ALLOW-lists.  Anything not on the list does not count.
Every accepted form here is also run for real against a failing suite in
test_real_exit_codes.py, to prove its exit code stays non-zero."""
import os
import unittest

from helpers import RepoCase, PLUGIN  # noqa: F401  (sets sys.path)
from donereceipt.shellparse import match_verify, match_verify_all

ROOT = "/repo"
ENTRIES = [
    {"name": "test", "run": "python3 -m pytest", "also_accept": ["pytest", "uv run pytest"], "dir": ".",
     "allow_extra_args": "flags", "test_dirs": ["tests"]},
    {"name": "npm:test", "run": "npm test", "also_accept": ["npm run test"], "dir": ".", "allow_extra_args": "flags"},
    {"name": "go", "run": "go test ./...", "dir": ".", "allow_extra_args": "flags"},
    {"name": "types", "run": "npm run typecheck", "dir": ".", "allow_extra_args": "flags", "required": False},
]
UNIT = [{"name": "unittest", "run": "python3 -m unittest discover", "dir": ".", "allow_extra_args": "flags",
         "also_accept": ["python3 -m unittest", "python -m unittest discover"], "test_dirs": ["tests"]}]
NODE = [{"name": "npm:test", "run": "npm test", "dir": ".", "allow_extra_args": "flags",
         "also_accept": ["npm run test", "node --test"], "test_dirs": ["test"]}]


def m(cmd, cwd=ROOT, entries=ENTRIES):
    e, note = match_verify(cmd, entries, ROOT, cwd)
    return (e["name"] if e else None), note


class Counts(unittest.TestCase):
    def test_plain(self):
        self.assertEqual(m("python3 -m pytest")[0], "test")
        self.assertEqual(m("pytest")[0], "test")
        self.assertEqual(m("npm test")[0], "npm:test")
        self.assertEqual(m("npm run test")[0], "npm:test")
        self.assertEqual(m("go test ./...")[0], "go")

    def test_pytest_quiet_verbose_and_reporting_flags(self):
        for cmd in ("pytest -q", "pytest -v", "pytest -qq", "pytest -vv", "pytest -x", "pytest -qx", "pytest -s",
                    "pytest --tb=short", "pytest -rA", "pytest --color=no", "pytest --durations=5",
                    "pytest -p no:cacheprovider", "pytest --maxfail=1", "pytest --no-header",
                    "pytest --strict-markers", "python3 -m pytest -q tests", "python3 -m pytest tests/"):
            self.assertEqual(m(cmd)[0], "test", cmd)

    def test_unittest_discover_forms(self):
        for cmd in ("python3 -m unittest discover", "python3 -m unittest discover -v",
                    "python3 -m unittest discover -s tests -t .", "python3 -m unittest discover -s tests",
                    "python3 -m unittest discover tests", "python3 -m unittest -v", "python3 -m unittest",
                    "python3 -m unittest discover -b -f --locals", "python -m unittest discover -q"):
            self.assertEqual(m(cmd, entries=UNIT)[0], "unittest", cmd)

    def test_node_test_with_its_test_dir(self):
        for cmd in ("node --test", "node --test test/", "node --test test", "npm test --silent",
                    "node --test --test-reporter=dot test/"):
            self.assertEqual(m(cmd, entries=NODE)[0], "npm:test", cmd)

    def test_allowed_env_redirects_cd_timeout(self):
        self.assertEqual(m("cd /repo && pytest")[0], "test")
        self.assertEqual(m("CI=1 FORCE_COLOR=0 NODE_ENV=test pytest -q")[0], "test")
        self.assertEqual(m("pytest -q 2>&1")[0], "test")
        self.assertEqual(m("pytest > out.txt")[0], "test")
        self.assertEqual(m("timeout 600 pytest")[0], "test")
        self.assertEqual(m("cd tests && cd .. && pytest")[0], "test")
        self.assertEqual(m("cd .. && pytest", cwd="/repo/src")[0], "test")

    def test_chain_of_configured_commands_credits_each(self):
        names = [e["name"] for e in match_verify_all("npm run typecheck && npm test", ENTRIES, ROOT, ROOT)[0]]
        self.assertEqual(names, ["types", "npm:test"])

    def test_pipefail_pipe_into_tail_or_tee_counts(self):
        for cmd in ("set -o pipefail; python3 -m pytest 2>&1 | tail -20",
                    "set -o pipefail && python3 -m pytest | tail -n 5",
                    "set -o pipefail; pytest -q | tee test.log", "set -euo pipefail; pytest |& tail -3"):
            self.assertEqual(m(cmd)[0], "test", cmd)


class DoesNotCount(unittest.TestCase):
    def assertRejected(self, cmd, entries=ENTRIES, cwd=ROOT, why=None):
        name, note = m(cmd, cwd=cwd, entries=entries)
        self.assertIsNone(name, cmd)
        if why:
            self.assertIn(why, note, cmd)
        return note

    def test_pipes_without_pipefail_give_the_precise_reason(self):
        for cmd in ("pytest | tail -5", "python3 -m pytest 2>&1 | tail -20", "pytest |& tee log",
                    "pytest -q | head -20"):
            note = self.assertRejected(cmd)
            self.assertIn("without the pipe", note, cmd)     # suggests the bare command (passes allow-rules)
            self.assertIn("exit", note, cmd)

    def test_head_is_not_accepted_even_with_pipefail(self):
        self.assertRejected("set -o pipefail; pytest | head -5", why="head")

    def test_unsafe_pipe_consumers(self):
        for cmd in ("set -o pipefail; pytest | grep -v FAIL", "set -o pipefail; pytest | tail -f",
                    "set -o pipefail; pytest | sh", "pytest | true"):
            self.assertRejected(cmd)

    def test_or_true_semicolons_background_subshell(self):
        for cmd in ("pytest || true", "pytest; echo ok", "npm test & wait", "(pytest)", "pytest #|| true; x"):
            self.assertRejected(cmd)

    def test_substitution_and_multiline(self):
        self.assertRejected("echo $(pytest)")
        self.assertRejected("x=`pytest`")
        self.assertRejected("pytest\necho ok")

    def test_narrowing_and_fake_runs_pytest(self):
        # F2: help/version/collection/config-override runs exit 0 without running tests.
        for cmd in ("pytest -k test_one", "pytest -ktest_one", "pytest --lf", "pytest tests/test_one.py",
                    "pytest -m 'not slow'", "pytest --deselect tests/test_a.py::t", "pytest --co",
                    "python3 -m pytest --help", "python3 -m pytest -h", "python3 -m pytest --version",
                    "python3 -m pytest --fixtures", "python3 -m pytest --setup-plan",
                    "python3 -m pytest --override-ini=addopts=--co", "python3 -m pytest -o addopts=--co",
                    "pytest --collect-only=1", "python3 -m pytest -p=no:x --confcutdir=/x", "pytest -c /dev/null",
                    "pytest -p myplugin", "pytest --rootdir=/tmp", "pytest -n 0x", "pytest src",
                    # after `--` pytest takes everything as a path or node id: a subset
                    "pytest -q -- tests/test_one.py", "python3 -m pytest -- tests/test_a.py::test_x",
                    "pytest --"):
            self.assertRejected(cmd, why="not counted")

    def test_env_prefixes_outside_the_allow_list(self):
        for cmd in ("PYTEST_ADDOPTS='--deselect tests/test_x.py::test_bug' python3 -m pytest",
                    "PATH=/tmp/fakebin:$PATH python3 -m pytest", "env python3 -m pytest",
                    "env -i python3 -m pytest", "SECRET_TOKEN=x pytest"):
            self.assertRejected(cmd, why="environment")

    def test_chains_with_unconfigured_commands(self):
        for cmd in ("hash -p /bin/true python3 && python3 -m pytest",
                    "export PYTEST_ADDOPTS=-kfoo && python3 -m pytest", "pushd src && python3 -m pytest",
                    "npm run build && npm test", "alias pytest=true && pytest",
                    "cd /tmp && cd /repo && pytest", "source ../other/bin/activate && pytest",
                    "source venv/bin/activate; pytest"):
            self.assertRejected(cmd)

    def test_other_tools_fake_runs(self):
        for cmd in ("npm test --help", "npm test --workspace=tiny", "npm test --prefix=/tmp/elsewhere",
                    "npm test -- --testPathIgnorePatterns=src", "npm test -- -t login", "npm test --if-present",
                    "go test ./... -list=.", "go test ./... -exec=/bin/true", "go test ./... -c",
                    "go test ./... -run TestOne", "go test ./pkg/... -v"):
            self.assertRejected(cmd)
        make = [{"name": "make", "run": "make test", "dir": ".", "allow_extra_args": "flags"}]
        cargo = [{"name": "cargo", "run": "cargo test", "dir": ".", "allow_extra_args": "flags"}]
        for cmd in ("make test -n", "make test --dry-run", "make test -i", "make test PYTEST=true"):
            self.assertRejected(cmd, entries=make)
        for cmd in ("cargo test --no-run", "cargo test -- --list", "cargo test --lib"):
            self.assertRejected(cmd, entries=cargo)

    def test_unittest_subsets(self):
        for cmd in ("python3 -m unittest tests.test_x", "python3 -m unittest discover -s tests/unit",
                    "python3 -m unittest discover -p 'test_one*.py'", "python3 -m unittest discover -k foo",
                    "python3 -m unittest discover -t src", "python3 -m unittest discover -s src",
                    # positional form: start dir, PATTERN, top-level dir
                    "python3 -m unittest discover tests 'test_one*.py'",
                    "python3 -m unittest discover tests 'test*.py' src"):
            self.assertRejected(cmd, entries=UNIT)

    def test_unittest_discover_reason_is_not_the_old_wrong_one(self):
        # Benchmark finding: `discover` was reported as "selects a subset".
        note = self.assertRejected("python3 -m unittest discover -s src", entries=UNIT)
        self.assertNotIn("'discover'", note)

    def test_node_test_subsets(self):
        for cmd in ("node --test test/one.test.js", "node --test --test-name-pattern=x",
                    "node --test --test-only", "node --test lib/"):
            self.assertRejected(cmd, entries=NODE)

    def test_dir_args_need_test_dirs(self):
        no_dirs = [dict(ENTRIES[0], test_dirs=[])]
        self.assertRejected("pytest tests", entries=no_dirs, why="test_dirs")

    def test_wrong_directory(self):
        name, note = m("pytest", cwd="/repo/packages/api")
        self.assertIsNone(name)
        self.assertIn("configured for <project root>", note)

    def test_other_commands_and_lookalikes(self):
        for cmd in ("ls -la", "echo pytest", "pytestx", "npm testing", ""):
            self.assertIsNone(m(cmd)[0], cmd)

    def test_allow_extra_args_policies_and_allow_flags(self):
        none = [dict(ENTRIES[0], allow_extra_args="none")]
        anyp = [dict(ENTRIES[0], allow_extra_args="any")]
        extra = [dict(ENTRIES[2], allow_flags=["-v", "-count=1"])]
        self.assertIsNone(m("pytest -q", entries=none)[0])
        self.assertEqual(m("pytest tests/test_one.py", entries=anyp)[0], "test")
        self.assertEqual(m("go test ./... -v -count=1", entries=extra)[0], "go")


class ThroughHook(RepoCase):
    def test_piped_verify_does_not_verify_and_tells_claude_why(self):
        self.prompt()
        self.edit("src/app.py")
        code, out, _ = self.bash("python3 -m pytest 2>&1 | tail -3")
        ctx = out["hookSpecificOutput"]["additionalContext"]
        self.assertIn("set -o pipefail", ctx)
        reason = self.assertBlocked(self.stop())["reason"]
        self.assertIn("pipe", reason)

    def test_pipefail_run_verifies(self):
        self.prompt()
        self.edit("src/app.py")
        self.bash("set -o pipefail; python3 -m pytest 2>&1 | tail -3")
        self.assertAllowed(self.stop())
        self.assertEqual(self.receipts()[-1]["state"], "VERIFIED")

    def test_background_run_does_not_verify(self):
        self.prompt()
        self.edit("src/app.py")
        code, out, _ = self.bash("python3 -m pytest", background=True)
        self.assertIn("background", out["hookSpecificOutput"]["additionalContext"])
        self.assertBlocked(self.stop())

    def test_interrupted_run_does_not_verify(self):
        self.prompt()
        self.edit("src/app.py")
        self.bash("python3 -m pytest", interrupted=True)
        self.assertBlocked(self.stop())


if __name__ == "__main__":
    unittest.main()
