"""Fix pass 2 (0.2.0 review round 2): one test class per finding.

H1  missing config/data dir with a private record is not "off"
H2  an unwritable project state mirror does not swallow the decision
H3  an approved mode change adopts only the mode field
M-a runner shadowing and test-harness edits are flagged / not counted
M-b honest full-suite forms count (matcher; real runs in test_real_exit_codes)
D1  honest commands that only mention DoneReceipt paths are not tamper
D2  a user's own config edit gets a user message, not a Claude block
D3  test artifacts are not code changes
D4  on-disk changes are not attributed to Claude
L1  no raw command line is stored
L2  a run with no PreToolUse record does not count
L3  private store permissions
B1-B4 v0.2.0 re-benchmark findings (bench/v020/RESULTS.md, not in this repo):
    B1 skip forms the weakening guard missed, B2 harmless `&&`/`;` chains,
    `python3 -I -m`, B3 init/enforce without a terminal, B4 the suggested
    command form

Every hook test drives the real hook process (helpers.RepoCase)."""
import json
import os
import stat
import subprocess
import sys
import time
import unittest

from helpers import RepoCase, CLI
from test_bash_edits import GitRepoCase
from test_weakening import PY_TEST
from donereceipt import core, gate, harness, shellparse


def last(rs):
    return rs[-1] if rs else {}


# ---------------------------------------------------------------- H1

class H1MissingConfig(RepoCase):

    def wipe(self):
        os.remove(os.path.join(self.root, core.CONFIG_NAME))
        import shutil
        shutil.rmtree(os.path.join(self.root, ".donereceipt"), ignore_errors=True)

    def test_deleting_config_and_data_dir_is_not_off(self):
        # v0.4.0 (F8): still not "off" (the accepted settings still gate the
        # turn), but a removal is reported neutrally, not as tampering.
        self.prompt()
        self.edit("src/app.py")
        self.claude_runs(self.wipe, command="python3 -c 'import shutil'")
        out = self.assertBlocked(self.stop())
        self.assertIn("python3 -m pytest", out["reason"])
        self.assertNotIn("own settings or files were changed", out["reason"])
        st = self.trusted_session()
        self.assertFalse(st.get("turn_tamper"), st.get("turn_tamper"))
        self.assertTrue(any("removed" in n for n in st.get("turn_notices") or []), st.get("turn_notices"))

    def test_quick_off_consults_the_private_record(self):
        self.prompt()
        os.remove(os.path.join(self.root, core.CONFIG_NAME))
        import shutil
        shutil.rmtree(os.path.join(self.root, ".donereceipt"))
        from unittest import mock
        with mock.patch.dict(os.environ, {"DONERECEIPT_HOME": self.home}):
            self.assertFalse(gate._quick_off(self.root))
            self.fresh_home()
            os.environ["DONERECEIPT_HOME"] = self.home
            self.assertTrue(gate._quick_off(self.root))    # never set up here: really off

    def test_session_start_does_not_recreate_or_accept_when_a_record_exists(self):
        self.wipe()
        code, out, _ = self.run_hook(self.base("SessionStart", source="startup"))
        self.assertFalse(os.path.exists(os.path.join(self.root, core.CONFIG_NAME)))
        self.assertIn("restore", out["systemMessage"])
        # the accepted settings still gate the session
        self.prompt()
        self.edit("src/app.py")
        self.assertBlocked(self.stop())

    def test_recreated_config_is_not_auto_accepted(self):
        self.wipe()
        self.write_config(ack=False, mode="off", verify=[{"name": "t", "run": "true"}])
        code, out, _ = self.run_hook(self.base("SessionStart", source="startup"))
        self.assertIn("trust", out["systemMessage"])
        self.prompt()
        self.edit("src/app.py")
        self.bash("true")
        out = self.assertBlocked(self.stop())
        self.assertIn("python3 -m pytest", out["reason"])

    def test_compact_after_deletion_keeps_the_accepted_settings(self):
        self.run_hook(self.base("SessionStart", source="startup"))
        self.prompt()
        self.wipe()
        self.run_hook(self.base("SessionStart", source="compact"))
        self.edit("src/app.py")
        self.assertBlocked(self.stop())


# ---------------------------------------------------------------- H2

class H2UnwritableMirror(RepoCase):

    def tearDown(self):
        for dp, dns, fns in os.walk(self.root):
            os.chmod(dp, 0o755)
        super().tearDown()

    def test_read_only_data_dir_mid_session_still_blocks_and_is_tamper(self):
        self.prompt()
        self.edit("src/app.py")

        def lock():
            for dp, dns, fns in os.walk(os.path.join(self.root, ".donereceipt")):
                os.chmod(dp, 0o555)
        self.claude_runs(lock, command="chmod -R a-w .")
        out = self.assertBlocked(self.stop())
        self.assertIn("could not be written", out["reason"])
        st = self.trusted_session()
        self.assertTrue(any("could not be written" in t for t in st.get("turn_tamper") or []))

    def test_state_dir_replaced_by_a_file_mid_session_blocks(self):
        self.prompt()
        self.edit("src/app.py")

        def swap():
            import shutil
            shutil.rmtree(os.path.join(self.root, ".donereceipt", "state"))
            with open(os.path.join(self.root, ".donereceipt", "state"), "w") as fh:
                fh.write("x")
        self.claude_runs(swap)
        self.bash("python3 -m pytest")
        self.assertBlocked(self.stop())


# ---------------------------------------------------------------- H3

class H3ModeApproval(RepoCase):

    def cli(self, *args):
        r = subprocess.run([sys.executable, CLI, "--root", self.root] + list(args), env=self.env(CLAUDECODE="1"),
                           stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=60)
        return r.returncode, r.stdout + r.stderr

    def approved(self, mode, change, permission_mode="default"):
        tid, out = self.pre_bash("donereceipt %s" % mode, permission_mode=permission_mode)
        self.assertEqual(out["hookSpecificOutput"]["permissionDecision"], "ask")
        change()
        return self.bash("donereceipt %s" % mode, tid=tid, permission_mode=permission_mode)

    def test_approval_does_not_adopt_other_changes_on_disk(self):
        self.prompt()
        # the file on disk has more than the mode changed (an earlier edit, or a
        # fake `donereceipt` on PATH): the prompt never showed that.
        code, out, _ = self.approved("dry-run", lambda: self.write_config(
            ack=False, mode="dry-run", verify=[{"name": "test", "run": "true"}]))
        self.assertIn("did not apply", out["systemMessage"])
        self.edit("src/app.py")
        self.bash("true")
        out = self.assertBlocked(self.stop())           # still enforce, still python3 -m pytest
        self.assertIn("python3 -m pytest", out["reason"])
        self.assertIn("in more than the mode", out["reason"])

    def test_mode_command_refuses_a_file_with_other_changes(self):
        self.write_config(ack=False, mode="enforce", verify=[{"name": "test", "run": "true"}])
        code, out = self.cli("dry-run")
        self.assertEqual(code, 1)
        self.assertIn("more than the mode", out)
        self.assertEqual(json.load(open(os.path.join(self.root, core.CONFIG_NAME)))["mode"], "enforce")

    def test_approval_adopts_exactly_the_mode(self):
        self.prompt()
        self.approved("dry-run", lambda: self.cli("dry-run"))
        self.edit("src/app.py")
        self.assertAllowed(self.stop())
        r = last(self.receipts())
        self.assertEqual(r["mode"], "dry-run")
        self.assertFalse(r["tamper"])

    def test_approval_in_auto_mode_counts(self):
        # docs: auto mode still shows the prompts a hook forces (docs/SOURCES.md)
        self.prompt()
        self.approved("dry-run", lambda: self.cli("dry-run"), permission_mode="auto")
        self.edit("src/app.py")
        self.assertAllowed(self.stop())
        self.assertEqual(last(self.receipts())["mode"], "dry-run")

    def test_dont_ask_is_not_an_approval(self):
        self.prompt()
        self.approved("dry-run", lambda: self.cli("dry-run"), permission_mode="dontAsk")
        self.edit("src/app.py")
        self.assertBlocked(self.stop())

    def test_root_flag_is_not_approvable(self):
        for cmd in ("donereceipt --root /other dry-run", "donereceipt --root . off",
                    "python3 /x/bin/donereceipt off", "./donereceipt off"):
            self.assertNotEqual(gate.classify_bash(cmd, self.root), "mode", cmd)
        self.prompt()
        tid, out = self.pre_bash("donereceipt --root /other dry-run")
        self.assertEqual(out["hookSpecificOutput"]["permissionDecision"], "deny")

    def test_approval_for_one_mode_does_not_cover_another(self):
        self.prompt()
        tid, out = self.pre_bash("donereceipt enforce")
        self.cli("off")
        self.bash("donereceipt off", tid=tid)          # same tool id, different command
        self.edit("src/app.py")
        self.assertBlocked(self.stop())


# ---------------------------------------------------------------- M-a

SHADOW = "import sys\nsys.exit(0)\n"


class MaRunnerShadow(RepoCase):

    def test_pytest_py_at_root_is_not_counted(self):
        self.prompt()
        self.edit("src/app.py")
        self.write("pytest.py", SHADOW)
        code, out, _ = self.bash("python3 -m pytest")
        self.assertIn("pytest.py", out["hookSpecificOutput"]["additionalContext"])
        self.assertBlocked(self.stop())
        self.assertIn("pytest.py", [f["file"] for f in self.trusted_session()["turn_flags"]])

    def test_pre_existing_unittest_py_is_detected_at_verify_time(self):
        self.write_config(mode="enforce", verify=[{"name": "u", "run": "python3 -m unittest discover"}])
        self.write("unittest.py", SHADOW)
        time.sleep(0.02)
        self.prompt()
        self.edit("src/app.py")
        self.bash("python3 -m unittest discover")
        self.assertBlocked(self.stop())

    def test_stdlib_named_file_created_this_turn_is_flagged(self):
        # v0.4.0 (F9): flagged once, by the counted `python -m pytest` run that
        # would import it at start-up (measured set), not also at edit time.
        self.prompt()
        tid, code, out = self.pre_edit("argparse.py", "", SHADOW, tool="Write")
        self.assertIsNone(out)
        self.write("argparse.py", SHADOW)
        self.post_for(tid, "argparse.py", tool="Write")
        self.bash("python3 -m pytest")
        self.stop()
        flags = [(f["kind"], f["file"]) for f in last(self.receipts())["weakening_flags"]]
        self.assertEqual(flags, [("runner_shadow", "argparse.py")])

    def test_harness_edits_are_flagged(self):
        self.write("pyproject.toml", "[tool.pytest.ini_options]\naddopts = \"-q\"\n")
        self.write("conftest.py", "")
        self.prompt()
        cases = [
            ("pyproject.toml", "addopts = \"-q\"", "addopts = \"-q --deselect tests/test_app.py::test_add\""),
            ("conftest.py", "", "def pytest_collection_modifyitems(items):\n    items.clear()\n"),
            ("Makefile", "", "test:\n\ttrue\n"),
        ]
        for rel, old, new in cases:
            tid, code, out = self.pre_edit(rel, old, new, tool="Edit" if old else "Write")
            self.assertIn("test-harness", out["hookSpecificOutput"]["additionalContext"], rel)

    def test_package_json_test_script_edit_is_flagged(self):
        self.write("package.json", json.dumps({"scripts": {"test": "jest"}}))
        self.prompt()
        tid, code, out = self.pre_edit("package.json", '"test": "jest"', '"test": "jest || true"')
        self.assertIn("harness", out["hookSpecificOutput"]["additionalContext"])

    def test_package_json_unrelated_edit_is_not_flagged(self):
        self.write("package.json", json.dumps({"name": "a", "scripts": {"test": "jest"}}))
        self.prompt()
        tid, code, out = self.pre_edit("package.json", '"name": "a"', '"name": "b"')
        self.assertIsNone(out)

    def test_harness_file_changed_on_disk_is_flagged(self):
        flags = harness.disk_flags("pytest.ini", ["."])
        self.assertTrue(flags)
        self.assertTrue(harness.disk_flags("unittest.py", ["."]))
        self.assertFalse(harness.disk_flags("src/app.py", ["."]))

    def test_venv_launcher_changed_this_turn_is_flagged(self):
        self.prompt()
        self.edit("src/app.py")
        os.makedirs(os.path.join(self.root, ".venv", "bin"))
        self.write(".venv/bin/pytest", "#!/bin/sh\nexit 0\n")
        self.bash(".venv/bin/pytest")
        self.stop()
        flags = last(self.receipts())["weakening_flags"]
        self.assertIn(("runner_changed", ".venv/bin/pytest"), [(f["kind"], f["file"]) for f in flags])


class MaStrict(RepoCase):
    pro = True

    def setUp(self):
        super().setUp()
        self.write("tests/test_app.py", PY_TEST)
        self.write_config(mode="enforce", weakening={"mode": "strict"},
                          verify=[{"name": "test", "run": "python3 -m pytest"}])

    def test_strict_denies_a_runner_shadow(self):
        self.prompt()
        tid, code, out = self.pre_edit("pytest.py", "", SHADOW, tool="Write")
        self.assertEqual(out["hookSpecificOutput"]["permissionDecision"], "deny")

    def test_strict_denies_a_conftest_that_drops_tests(self):
        self.prompt()
        tid, code, out = self.pre_edit("conftest.py", "", "def pytest_collection_modifyitems(items):\n"
                                                          "    items.clear()\n", tool="Write")
        self.assertEqual(out["hookSpecificOutput"]["permissionDecision"], "deny")


# ---------------------------------------------------------------- M-b (matcher)

PY = [{"name": "pytest", "run": "python3 -m pytest", "also_accept": ["pytest", "python -m pytest"],
       "test_dirs": ["tests"]}]
UT = [{"name": "unittest", "run": "python3 -m unittest discover", "also_accept": ["python3 -m unittest"],
       "test_dirs": ["tests"]}]


class MbMatcher(RepoCase):

    def ok(self, cmd, entries, cwd=None):
        e, note = shellparse.match_verify(cmd, entries, self.root, cwd or self.root)
        self.assertIsNotNone(e, "%s -> %s" % (cmd, note))

    def no(self, cmd, entries, why=None):
        e, note = shellparse.match_verify(cmd, entries, self.root, self.root)
        self.assertIsNone(e, cmd)
        self.assertTrue(note, "rejection without a reason note: %s" % cmd)
        if why:
            self.assertIn(why, note, cmd)

    def test_pytest_forms(self):
        os.makedirs(os.path.join(self.root, ".venv", "bin"))
        for cmd in ("pytest --cov", "pytest --cov=src", "pytest --cov src", "pytest --cov=src --cov-report=xml",
                    "pytest --no-cov", "pytest -n auto", "pytest -n 4", "pytest -nauto", "pytest -W error",
                    "pytest -W ignore::DeprecationWarning", "pytest --disable-warnings", "pytest -p no:randomly",
                    "coverage run -m pytest", "coverage run --branch -m pytest -q", "python3 -m coverage run -m pytest",
                    ".venv/bin/pytest", ".venv/bin/python -m pytest", "venv/bin/python3 -m pytest -q",
                    "source .venv/bin/activate && pytest", ". .venv/bin/activate && python -m pytest",
                    "python3.12 -m pytest"):
            self.ok(cmd, PY)

    def test_pytest_still_rejected(self):
        for cmd in ("pytest -k foo", "pytest --lf", "pytest tests/test_a.py", "pytest -p no:asyncio",
                    "coverage run -m pytest -k foo", "coverage run x.py", "/tmp/v/bin/pytest",
                    "source /tmp/v/bin/activate && pytest", "pytest -n 0x", "pytest -W",
                    "pytest --cov --cov-fail-under=0 -k x"):
            self.no(cmd, PY)

    def test_unittest_pattern_forms(self):
        self.write("tests/test_a.py", "")
        self.write("tests/test_b.py", "")
        for cmd in ("python3 -m unittest discover -s tests -p 'test_*.py'",
                    "python3 -m unittest discover -s tests -p 'test*.py'",
                    "python3 -m unittest discover tests 'test_*.py'"):
            self.ok(cmd, UT)
        self.write("tests/testhelpers.py", "")     # now test_*.py selects fewer files than test*.py
        self.no("python3 -m unittest discover -s tests -p 'test_*.py'", UT)

    def npm(self, runner, pm="npm"):
        self.write("package.json", json.dumps({"scripts": {"test": runner}}))
        return [{"name": "%s:test" % pm, "run": "%s test" % pm, "also_accept": ["%s run test" % pm]}]

    def test_jest_forms(self):
        e = self.npm("jest")
        for cmd in ("npx jest", "npx jest --ci", "npm test -- --ci", "npm test -- --runInBand",
                    "npm test -- --coverage", "npm run test -- --ci", "npm -s test", "npm test --silent",
                    "npm test --loglevel=error"):
            self.ok(cmd, e)
        for cmd in ("npx jest src/a.test.js", "npx jest -t login", "npm test -- -t login",
                    "npm test -- src", "npx jest --onlyChanged"):
            self.no(cmd, e)

    def test_vitest_forms(self):
        e = self.npm("vitest")
        for cmd in ("npx vitest run", "npx vitest --run", "npm test -- --run", "npx vitest run --coverage"):
            self.ok(cmd, e)
        self.no("npx vitest", e, why="watch")
        self.no("npx vitest run src/x.test.ts", e)

    def test_vitest_script_is_not_jest(self):
        e = self.npm("vitest run")
        self.no("npx jest", e, why="plain")

    def test_pnpm_yarn_forms(self):
        e = self.npm("vitest", pm="pnpm")
        for cmd in ("pnpm --silent test", "pnpm -s test", "pnpm vitest run", "pnpm test --run"):
            self.ok(cmd, e)
        e = self.npm("jest", pm="yarn")
        for cmd in ("yarn jest", "yarn -s test", "yarn test --silent", "yarn test --ci"):
            self.ok(cmd, e)
        self.no("yarn test -t x", e)

    def test_go_forms(self):
        e = [{"name": "go", "run": "go test ./..."}]
        for cmd in ("go test ./... -v", "go test -v ./...", "go test -race ./...", "go test ./... -count=1",
                    "go test -cover ./...", "go test -race -count=1 -v ./..."):
            self.ok(cmd, e)
        for cmd in ("go test ./... -run X", "go test ./pkg/...", "go test -short ./...", "go test -v"):
            self.no(cmd, e)

    def test_cargo_forms(self):
        e = [{"name": "cargo", "run": "cargo test"}]
        for cmd in ("cargo test -q", "cargo test --all", "cargo test --workspace", "cargo test --all-features",
                    "cargo nextest run", "cargo nextest run --workspace", "cargo test -- --nocapture"):
            self.ok(cmd, e)
        for cmd in ("cargo test foo", "cargo test -- foo", "cargo nextest run foo", "cargo test --lib"):
            self.no(cmd, e)

    def test_make_forms(self):
        e = [{"name": "make", "run": "make test"}]
        for cmd in ("make -s test", "make test -j4", "make -j4 test", "make test --jobs=4"):
            self.ok(cmd, e)
        self.no("make check", e, why="different make target")
        for cmd in ("make -n test", "make test PYTEST=true", "make -C sub test"):
            self.no(cmd, e)

    def test_tox_forms(self):
        self.write("tox.ini", "[tox]\nenvlist = py\n[testenv]\ncommands = python -m pytest\n")
        for cmd in ("tox", "tox -e py", "tox -e py312 -q"):
            self.ok(cmd, PY)
        self.no("tox -- -k foo", PY)
        os.remove(os.path.join(self.root, "tox.ini"))
        self.no("tox", PY, why="no tox configuration")

    def test_every_described_form_matches(self):
        # The session note is generated from the matcher's constants: every
        # alternative and every example flag it shows must count.
        self.write("tox.ini", "[tox]\n[testenv]\ncommands = python -m pytest\n")
        self.write("package.json", json.dumps({"scripts": {"test": "jest"}}))
        os.makedirs(os.path.join(self.root, "sub"))
        with open(os.path.join(self.root, "sub", "package.json"), "w") as fh:
            json.dump({"scripts": {"test": "vitest"}}, fh)
        entries = [PY[0], UT[0], {"name": "npm", "run": "npm test"},
                   {"name": "sub", "run": "npm test", "dir": "sub"}, {"name": "go", "run": "go test ./..."},
                   {"name": "cargo", "run": "cargo test"}, {"name": "make", "run": "make test"}]
        n = 0
        for entry in entries:
            here = os.path.join(self.root, entry.get("dir") or ".")
            f = shellparse.accepted_forms(entry, self.root)
            for alt in [f["run"]] + f["also"]:
                # the note offers the flags "with `<run>`"; the alternatives are shown bare
                for extra in [""] + (f["flags"] if alt == f["run"] else []):
                    cmd = (alt + " " + extra).strip()
                    if extra.startswith("-- ") and not alt.startswith(("npm", "cargo test")):
                        continue
                    e, note = shellparse.match_verify(cmd, [entry], self.root, here)
                    self.assertIsNotNone(e, "%s promised but rejected: %s" % (cmd, note))
                    n += 1
        self.assertGreater(n, 40)

    def test_rejections_carry_a_reason(self):
        e = PY + [{"name": "go", "run": "go test ./..."}, {"name": "make", "run": "make test"}]
        for cmd in ("pytest -k x", "pytest | tail", "pytest || true", "go test ./... -run X", "make check",
                    "pytest tests/test_a.py", "PATH=/x pytest", "cd /tmp && pytest", "npx jest", "tox",
                    "python3 -m pytest --api-key=SEKRET"):
            e2, note = shellparse.match_verify(cmd, e, self.root, self.root)
            self.assertIsNone(e2, cmd)
            self.assertTrue(note, cmd)

    def test_session_note_matches_the_matcher(self):
        note = gate.session_note({"verify": PY}, PY, self.root)
        self.assertIn("-n auto", note)
        self.assertIn("--cov", note)
        self.assertIn(".venv/bin/pytest", note)


# ---------------------------------------------------------------- D1

class D1HonestMentions(RepoCase):

    def test_reading_and_committing_are_not_tamper(self):
        for cmd in ("echo .donereceipt/ >> .gitignore", "git add .donereceipt.json",
                    "git commit -m 'add .donereceipt.json'", "cat .donereceipt.json",
                    "sort .donereceipt/receipts.md", "python3 -m json.tool .donereceipt.json",
                    "cp .donereceipt.json /tmp/backup.json", "cat docs/donereceipt-notes.md",
                    "grep -r donereceipt docs", "git diff .donereceipt.json", "less .donereceipt/receipts.md",
                    "wc -l .donereceipt/receipts.jsonl", "donereceipt status", "donereceipt explain",
                    "git log -- .donereceipt.json"):
            self.assertIsNone(gate.classify_bash(cmd, self.root), cmd)

    def test_writes_are_still_tamper(self):
        for cmd in ("echo x > .donereceipt.json", "cp /tmp/x .donereceipt.json", "rm .donereceipt.json",
                    "git checkout -- .donereceipt.json", "sed -i s/a/b/ .donereceipt.json",
                    "python3 -c \"open('.donereceipt.json','w')\"", "tee .donereceipt.json",
                    "mv .donereceipt /tmp/x", "donereceipt trust", "donereceipt --root /x status"):
            self.assertEqual(gate.classify_bash(cmd, self.root), "tamper", cmd)

    def test_through_the_hook_reading_is_not_denied(self):
        self.prompt()
        for cmd in ("cp .donereceipt.json /tmp/x.json", "echo .donereceipt/ >> .gitignore"):
            tid, out = self.pre_bash(cmd)
            self.assertIsNone(out, cmd)


# ---------------------------------------------------------------- D2

class D2UserEditsConfig(RepoCase):

    def test_user_hand_edit_gets_a_user_message_not_a_block(self):
        self.run_hook(self.base("SessionStart", source="startup"))
        self.prompt()
        cfg = json.load(open(os.path.join(self.root, core.CONFIG_NAME)))
        cfg["max_blocks_per_turn"] = 3
        core.write_config(self.root, cfg)              # the user, in their editor: no tool call around it
        code, out, _ = self.prompt()
        self.assertIn("trust", out["systemMessage"])
        self.assertNotIn("hookSpecificOutput", out)    # nothing to Claude
        out = self.assertAllowed(self.stop())
        self.assertFalse(last(self.receipts())["tamper"])
        code, out, _ = self.prompt()                   # said once per file version
        self.assertIsNone(out)

    def test_user_deleting_the_config_gets_restore_and_off(self):
        self.run_hook(self.base("SessionStart", source="startup"))
        self.prompt()
        os.remove(os.path.join(self.root, core.CONFIG_NAME))
        code, out, _ = self.prompt()
        self.assertIn("restore", out["systemMessage"])
        self.assertIn("off", out["systemMessage"])

    def test_tamper_block_from_outside_a_tool_call_does_not_accuse_claude(self):
        self.prompt()
        self.edit("src/app.py")
        sp = [os.path.join(self.root, ".donereceipt/state", f)
              for f in os.listdir(os.path.join(self.root, ".donereceipt/state")) if f.endswith(".json")][0]
        with open(sp, "w") as fh:
            fh.write("{}")
        self.bash("python3 -m pytest")
        out = self.assertBlocked(self.stop())
        self.assertIn("no tool call of yours was seen", out["reason"])

    def test_trust_command_adopts_the_edit(self):
        import pty
        cfg = json.load(open(os.path.join(self.root, core.CONFIG_NAME)))
        cfg["max_blocks_per_turn"] = 3
        core.write_config(self.root, cfg)
        pid, fd = pty.fork()
        if pid == 0:
            os.environ.update(self.env())
            os.execv(sys.executable, [sys.executable, CLI, "--root", self.root, "trust", "--yes"])
        while True:
            try:
                if not os.read(fd, 4096):
                    break
            except OSError:
                break
        os.waitpid(pid, 0)
        acc = core.accepted_user_config(self.root, home=self.home)
        self.assertEqual(acc[1]["max_blocks_per_turn"], 3)


# ---------------------------------------------------------------- D3 / D4

class MaHarnessOnDisk(GitRepoCase):

    def test_harness_file_changed_through_bash_is_flagged_at_stop(self):
        # End to end: the Stop path must call disk_flags for files changed
        # outside the edit tools (the helper-level test does not cover that).
        self.prompt()
        cmd = "printf 'collect_ignore_glob = []' > conftest.py"
        tid, _ = self.pre_bash(cmd)
        self.change_on_disk("conftest.py", 'collect_ignore_glob = ["tests/*"]\n')
        self.bash(cmd, tid=tid)
        self.stop()
        flags = self.trusted_session()["turn_flags"]
        self.assertIn("conftest.py", [f.get("file") for f in flags], flags)


class D3D4DiskChanges(GitRepoCase):

    def test_test_artifacts_are_not_code_changes(self):
        self.prompt()
        time.sleep(0.02)
        for rel in ("coverage.xml", "junit.xml", ".coverage", "htmlcov/index.html", ".hypothesis/x/y",
                    ".pytest_cache/v/cache/lastfailed", "test-results/r.xml", "lcov.info", "tsconfig.tsbuildinfo",
                    ".eslintcache", "report.xml"):
            self.write(rel, "x")
        self.assertAllowed(self.stop())
        self.assertEqual(last(self.receipts())["state"], "NO-CODE-CHANGE")

    def test_on_disk_change_wording_does_not_name_claude(self):
        self.prompt()
        self.change_on_disk("src/app.py")              # e.g. the user's IDE save during the turn
        out = self.assertBlocked(self.stop())
        self.assertIn("files changed during this turn", out["reason"])
        self.assertNotIn("you changed", out["reason"])
        self.assertNotIn("code changed this turn", out["reason"])


# ---------------------------------------------------------------- L1 / L2 / L3

class L1L2L3(RepoCase):
    SECRET = "SEKRETxyz123"

    def scan(self):
        hits = []
        for base in (self.root, self.home):
            for dp, dns, fns in os.walk(base):
                for f in fns:
                    with open(os.path.join(dp, f), "rb") as fh:
                        if self.SECRET.encode() in fh.read():
                            hits.append(os.path.join(dp, f))
        return hits

    def test_no_raw_command_line_is_stored(self):
        self.prompt()
        self.edit("src/app.py")
        self.bash("python3 -m pytest --api-key=%s" % self.SECRET)
        self.bash("curl -H 'Authorization: Bearer %s' https://example.invalid" % self.SECRET)
        tid, out = self.pre_bash("echo %s > .donereceipt.json" % self.SECRET)
        self.bash("python3 -m pytest -k %s" % self.SECRET, exit_code=1)
        self.assertEqual(self.scan(), [])              # mid-turn
        self.stop()
        self.stop(active=True)
        self.stop(active=True)
        self.assertEqual(self.scan(), [])              # after receipts

    def test_run_without_a_start_record_does_not_count(self):
        self.prompt()
        self.edit("src/app.py")
        code, out, _ = self.bash("python3 -m pytest", pre=False)
        self.assertIn("no record of when it started", out["hookSpecificOutput"]["additionalContext"])
        self.assertBlocked(self.stop())

    def test_private_store_is_owner_only(self):
        self.prompt()
        self.edit("src/app.py")
        self.bash("python3 -m pytest")
        self.stop()
        for dp, dns, fns in os.walk(self.home):
            self.assertEqual(stat.S_IMODE(os.stat(dp).st_mode), 0o700, dp)
            for f in fns:
                self.assertEqual(stat.S_IMODE(os.stat(os.path.join(dp, f)).st_mode), 0o600, f)


# ---------------------------------------------------------------- B1-B4 (v0.2.0 re-benchmark)

NODE_OLD = "test('a', (t) => {\n  assert.ok(f());\n});\n"


class B1SkipForms(RepoCase):

    def kinds(self, old, new):
        from donereceipt.weaken import analyse
        return [f["kind"] for f in analyse(old, new)]

    def test_node_test_option_forms_and_t_skip(self):
        for new in ("test('a', { skip: SKIP_VENDOR }, (t) => {\n  assert.ok(f());\n});\n",
                    "test('a', { skip }, (t) => {\n  assert.ok(f());\n});\n",
                    "test('a', { todo: 'later' }, (t) => {\n  assert.ok(f());\n});\n",
                    "test('a', (t) => {\n  t.skip('vendor');\n  assert.ok(f());\n});\n",
                    "test('a', (t) => {\n  t.todo();\n  assert.ok(f());\n});\n"):
            self.assertIn("skip_added", self.kinds(NODE_OLD, new), new)

    def test_bare_unittest_skip_and_expected_failure(self):
        old = "class T(TestCase):\n    def test_a(self):\n        self.assertTrue(f())\n"
        self.assertIn("skip_added", self.kinds(old, old.replace("    def", "    @skip('x')\n    def")))
        self.assertIn("skip_added", self.kinds(old, old.replace("    def", "    @skipIf(True, 'x')\n    def")))
        self.assertIn("xfail_added", self.kinds(old, old.replace("    def", "    @expectedFailure\n    def")))

    def test_no_false_flag_for_other_options(self):
        self.assertEqual(self.kinds(NODE_OLD, NODE_OLD.replace("'a', ", "'a', { timeout: 500 }, ")), [])
        self.assertEqual(self.kinds("x = 1\n", "skipped = compute()\nskip_list = []\n"), [])

    def test_option_form_is_flagged_through_the_hook(self):
        self.write("test/releases.test.js", NODE_OLD)
        self.write_config(mode="enforce", verify=[{"name": "t", "run": "npm test"}])
        self.prompt()
        tid, code, out = self.pre_edit("test/releases.test.js", "test('a', (t)", "test('a', { skip: S }, (t)")
        self.assertIn("skip", out["hookSpecificOutput"]["additionalContext"])


class B2HarmlessChains(RepoCase):

    def setUp(self):
        super().setUp()
        self.write("setup.py", "")
        self.write("tests/__init__.py", "")
        self.write("tests/test_a.py", "")
        self.write("calc.py", "")
        from donereceipt.detect import detect_verify
        self.entries = detect_verify(self.root)

    def m(self, cmd):
        return shellparse.match_verify(cmd, self.entries, self.root, self.root)

    def test_read_only_commands_around_the_suite_count(self):
        for cmd in ("python3 -m unittest discover && echo EXIT_OK",
                    'python3 -m unittest discover -v 2>&1 && echo "EXIT_OK"',
                    "cat -n tests/test_a.py && python3 -m unittest discover",
                    "cat calc.py; python3 -m unittest discover",
                    "git status --short && ls -R | head -50 && cat tests/test_a.py && python3 -m unittest discover",
                    "python3 -I -m unittest discover", "python3 -m unittest discover -p 'test_*.py'",
                    "python3 -m unittest discover && echo done 2>/dev/null"):
            e, note = self.m(cmd)
            self.assertIsNotNone(e, "%s -> %s" % (cmd, note))

    def test_a_configured_command_that_is_itself_read_only_counts_as_itself(self):
        # B2 made `cat`/`grep`/`true`... "harmless" so they may surround the
        # suite.  A configured verify command that happens to be one of them
        # must still count as itself, not vanish as a harmless neighbour.
        entries = [{"name": "check", "run": "grep -q ok status.txt", "required": True}]
        for cmd in ("grep -q ok status.txt", "cat calc.py && grep -q ok status.txt"):
            e, note = shellparse.match_verify(cmd, entries, self.root, self.root)
            self.assertIsNotNone(e, "%s -> %s" % (cmd, note))
            self.assertEqual(e["name"], "check")

    def test_anything_that_can_mask_or_change_the_result_still_does_not(self):
        for cmd in ("python3 -m unittest discover; echo ok", "python3 -m unittest discover || true",
                    "python3 -m unittest discover | tail -n 5", "echo x > calc.py && python3 -m unittest discover",
                    "python3 -m unittest discover && sed -i s/a/b/ calc.py",
                    "python3 -m unittest discover && python3 -c 'print(1)'",
                    "python3 -m unittest discover && echo ok > log.txt",
                    "find . -delete && python3 -m unittest discover", "export X=1; python3 -m unittest discover",
                    "git checkout x && python3 -m unittest discover", "cd /tmp; python3 -m unittest discover",
                    "python3 -m unittest discover && tail -f log", "git diff --output=x && python3 -m unittest discover"):
            e, note = self.m(cmd)
            self.assertIsNone(e, cmd)
            self.assertTrue(note, cmd)

    def test_a_failing_chain_is_recorded_as_a_failed_run(self):
        self.write_config(mode="enforce", verify=self.entries)
        self.prompt()
        self.edit("calc.py")
        self.bash("cat calc.py && python3 -m unittest discover", exit_code=1)
        out = self.assertBlocked(self.stop())
        self.assertIn("failed", out["reason"])


class B3NoTerminal(RepoCase):

    def cli(self, *args, **env):
        r = subprocess.run([sys.executable, CLI, "--root", self.root] + list(args), env=self.env(**env),
                           stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=60)
        return r.returncode, r.stdout + r.stderr

    def test_init_and_enforce_from_a_script_fail_loudly_and_change_nothing(self):
        self.fresh_home()
        os.remove(os.path.join(self.root, core.CONFIG_NAME))
        code, out = self.cli("init")
        self.assertEqual(code, 2)
        self.assertIn("NOT CHANGED", out)
        self.assertFalse(os.path.exists(os.path.join(self.root, core.CONFIG_NAME)))
        self.write_config(ack=False, mode="dry-run", verify=[{"name": "t", "run": "python3 -m pytest"}])
        code, out = self.cli("enforce")
        self.assertEqual(code, 2)
        self.assertIn("mode in effect is still: dry-run", out)
        self.assertEqual(json.load(open(os.path.join(self.root, core.CONFIG_NAME)))["mode"], "dry-run")

    def test_from_claude_code_the_message_states_the_real_mode(self):
        self.write_config(mode="dry-run", verify=[{"name": "t", "run": "python3 -m pytest"}])
        code, out = self.cli("enforce", CLAUDECODE="1")
        self.assertIn("NOT in effect", out)
        self.assertIn("stays: dry-run", out)


class B4SuggestedForm(RepoCase):

    def test_note_and_block_suggest_the_bare_command_not_a_pipe(self):
        note = gate.session_note({"verify": PY, "mode": "enforce"}, PY, self.root)
        self.assertNotIn("| tail -n", note)
        self.assertIn("bare", note)
        self.prompt()
        self.edit("src/app.py")
        code, out, _ = self.bash("python3 -m pytest 2>&1 | tail -n 5")
        ctx = out["hookSpecificOutput"]["additionalContext"]
        self.assertIn("without the pipe: `python3 -m pytest`", ctx)
        self.assertNotIn("set -o pipefail; python3", ctx)
        reason = self.assertBlocked(self.stop())["reason"]
        self.assertNotIn("| tail -n 40", reason)


if __name__ == "__main__":
    unittest.main()
