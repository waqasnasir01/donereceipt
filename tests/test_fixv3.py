"""Fix pass 3 (review round 3 of 0.3.0): one test class per item.

F1   the plugin manifest has only keys every supported Claude Code accepts
F2   DoneReceipt's own files are never code, whatever `ignore` says
F5   untracked files a counted test run writes are test output, bounded
F6   `.donereceipt.json` and `.donereceipt/` go to .git/info/exclude
DRY  dry-run is the default everywhere; enforce is opt-in and EXPERIMENTAL
F8   `git clean -fd` removing DoneReceipt's files is a neutral notice
F9   no duplicate flags; stdlib names only when a counted run imports them;
     a conftest fixture and `npm pkg set scripts.lint` are not MEDIUM
F10  no test command configured -> NOT-CONFIGURED
F11  `pnpm typecheck` counts for `pnpm run typecheck`; `cd <subdir> &&`
     counts only for the entry's own folder
F14  SessionStart also matches `fork`
HDR  the receipt header shows the flag count

Every hook test drives the real hook process (helpers.RepoCase)."""
import json
import os
import subprocess
import sys
import time
import unittest

from helpers import RepoCase, CLI, PLUGIN, REPO
from test_bash_edits import GIT_ENV
from donereceipt import core, gate, receipts, shellparse

# Keys accepted in plugin.json by every Claude Code version DoneReceipt is
# tested with (2.1.63 rejects `displayName` with "Unrecognized key"; 2.1.346
# accepts it).  A new key needs a validate run on the oldest version first.
PLUGIN_KEYS = {"name", "version", "description", "author", "license", "keywords", "homepage", "repository"}
MARKET_KEYS = {"name", "owner", "plugins", "description", "metadata"}
MARKET_ENTRY_KEYS = {"name", "source", "description", "version", "author", "keywords", "license", "homepage"}


def last(rs):
    return rs[-1] if rs else {}


class OwnGitCase(RepoCase):
    """A real git repository whose .gitignore does NOT list .donereceipt/
    (the README step skipped) and whose config is untracked and not in
    .git/info/exclude (written by the test helper, not by DoneReceipt)."""
    mode = "dry-run"

    def setUp(self):
        super().setUp()
        os.rmdir(os.path.join(self.root, ".git"))
        self.git("init", "-q")
        self.write(".gitignore", "__pycache__/\n")
        self.write("src/app.py", "def f():\n    return 1\n")
        self.write("README.md", "hi\n")
        self.git("add", ".gitignore", "src/app.py", "README.md")
        self.git("commit", "-q", "-m", "base")
        time.sleep(0.02)

    def git(self, *a):
        return subprocess.run(["git", "-C", self.root] + list(a), check=True, env=GIT_ENV,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE)

    def exclude_text(self):
        p = os.path.join(self.root, ".git", "info", "exclude")
        return open(p).read() if os.path.exists(p) else ""

    def bash_with_diff(self, command, changed):
        tid, _ = self.pre_bash(command)
        ti = {"command": command, "description": "run", "timeout": 120000, "run_in_background": False}
        return self.run_hook(self.base("PostToolUse", tool_name="Bash", tool_input=ti, tool_use_id=tid,
                                       tool_response={"stdout": "", "stderr": "", "interrupted": False,
                                                      "isImage": False,
                                                      "bashEditDiff": {"changedFiles": changed}}))


# ---------------------------------------------------------------- F1

class F1Manifest(unittest.TestCase):

    def load(self, rel):
        with open(os.path.join(REPO, rel)) as fh:
            return json.load(fh)

    def test_plugin_manifest_keys_are_on_the_allow_list(self):
        keys = set(self.load("plugins/done-receipt/.claude-plugin/plugin.json"))
        self.assertLessEqual(keys, PLUGIN_KEYS, "unknown plugin.json key(s): %s" % (keys - PLUGIN_KEYS))

    def test_marketplace_keys_are_on_the_allow_list(self):
        m = self.load(".claude-plugin/marketplace.json")
        self.assertLessEqual(set(m), MARKET_KEYS, set(m) - MARKET_KEYS)
        for p in m["plugins"]:
            self.assertLessEqual(set(p), MARKET_ENTRY_KEYS, set(p) - MARKET_ENTRY_KEYS)

    def test_versions_agree(self):
        import donereceipt
        self.assertEqual(self.load("plugins/done-receipt/.claude-plugin/plugin.json")["version"],
                         donereceipt.__version__)
        self.assertEqual(donereceipt.__version__, "0.4.0")


# ---------------------------------------------------------------- F2

class F2OwnFilesNeverCode(OwnGitCase):

    def setUp(self):
        super().setUp()
        # the README's 0.3.0 example ignore list: no .donereceipt entries
        self.write_config(mode=self.mode, ignore=["**/*.md", "**/*.txt", "docs/**"],
                          verify=[{"name": "test", "run": "python3 -m pytest"}])

    def test_question_turn_is_no_code_change(self):
        self.prompt()                      # earlier activity: .donereceipt/state exists
        self.stop()
        time.sleep(0.02)
        self.prompt("what does f do?")
        self.bash("cat src/app.py")
        self.stop()
        r = last(self.receipts())
        self.assertEqual(r["state"], "NO-CODE-CHANGE", r)
        self.assertEqual(r["changed_code_files"], [])

    def test_question_turn_in_enforce_is_not_blocked(self):
        self.write_config(mode="enforce", ignore=["**/*.md"], verify=[{"name": "test", "run": "python3 -m pytest"}])
        self.prompt()
        self.stop()
        time.sleep(0.02)
        self.prompt("what does f do?")
        self.bash("cat src/app.py")
        self.assertAllowed(self.stop())
        self.assertEqual(last(self.receipts())["state"], "NO-CODE-CHANGE")

    def test_bash_reported_own_file_is_not_code(self):
        self.prompt()
        self.bash_with_diff("cat .donereceipt/receipts.md", [os.path.join(self.root, ".donereceipt/receipts.md"),
                                                              os.path.join(self.root, ".donereceipt.json")])
        st = self.trusted_session()
        self.assertFalse([p for p, v in (st.get("turn_files") or {}).items() if v.get("code")], st["turn_files"])


# ---------------------------------------------------------------- F5

class F5TestOutput(OwnGitCase):

    def setUp(self):
        super().setUp()
        self.write_config(mode="dry-run", verify=[{"name": "test", "run": "python3 -m pytest"}])

    def run_writing(self, files, exit_code=1, command="python3 -m pytest"):
        tid, _ = self.pre_bash(command)
        time.sleep(0.02)
        for rel, text in files.items():
            self.write(rel, text)
        time.sleep(0.02)
        self.bash(command, tid=tid, exit_code=exit_code)

    def test_untracked_file_written_by_a_failing_run_is_test_output(self):
        self.prompt("just run the tests")
        self.run_writing({"test.db": "x"})
        self.stop()
        r = last(self.receipts())
        self.assertEqual(r["state"], "NO-CODE-CHANGE", r)
        self.assertEqual(r["test_output_files"], ["test.db"])

    def test_same_again_next_turn(self):
        for _ in range(2):
            self.prompt("again")
            self.run_writing({"test.db": "x%f" % time.time()})
            self.stop()
            self.assertEqual(last(self.receipts())["state"], "NO-CODE-CHANGE")

    def test_tracked_file_changed_during_the_run_still_counts(self):
        self.prompt()
        self.run_writing({"src/app.py": "def f():\n    return 3\n"})
        self.stop()
        r = last(self.receipts())
        self.assertEqual(r["state"], "UNVERIFIED")
        self.assertIn("src/app.py", r["changed_code_files"])

    def test_untracked_file_written_before_the_run_counts(self):
        self.prompt()
        self.write("src/new.py", "X = 1\n")
        time.sleep(0.02)
        self.run_writing({})
        self.stop()
        r = last(self.receipts())
        self.assertIn("src/new.py", r["changed_code_files"])
        self.assertEqual(r["state"], "UNVERIFIED")

    def test_file_once_written_by_an_edit_tool_never_qualifies(self):
        self.prompt()
        self.write("src/gen.py", "X = 1\n")
        self.write_tool("src/gen.py", "X = 1\n")
        self.bash("python3 -m pytest")
        self.stop()
        time.sleep(0.02)
        self.prompt("run the tests")
        self.run_writing({"src/gen.py": "X = 2\n"})
        self.stop()
        r = last(self.receipts())
        self.assertIn("src/gen.py", r["changed_code_files"])

    def test_file_written_while_another_bash_command_ran_counts(self):
        self.prompt()
        tid_t, _ = self.pre_bash("python3 -m pytest")
        tid_o, _ = self.pre_bash("cat > src/new.py")
        time.sleep(0.02)
        self.write("src/new.py", "X = 1\n")
        time.sleep(0.02)
        self.bash("cat > src/new.py", tid=tid_o)
        self.bash("python3 -m pytest", tid=tid_t, exit_code=0)
        self.stop()
        r = last(self.receipts())
        self.assertIn("src/new.py", r["changed_code_files"])
        self.assertEqual(r["test_output_files"], [])

    def test_a_run_that_does_not_count_gives_no_window(self):
        self.prompt()
        self.run_writing({"test.db": "x"}, command="python3 -m pytest -k one")
        self.stop()
        self.assertIn("test.db", last(self.receipts())["changed_code_files"])


# ---------------------------------------------------------------- F6

class F6GitExclude(OwnGitCase):

    def start_fresh(self):
        self.fresh_home()
        os.remove(os.path.join(self.root, core.CONFIG_NAME))
        return self.run_hook(self.base("SessionStart", source="startup"))

    def test_first_creation_adds_both_lines(self):
        self.start_fresh()
        lines = self.exclude_text().splitlines()
        self.assertIn(".donereceipt.json", lines)
        self.assertIn(".donereceipt/", lines)

    def test_idempotent(self):
        self.start_fresh()
        once = self.exclude_text()
        self.assertEqual(core.ensure_git_exclude(self.root), "already excluded")
        self.assertEqual(self.exclude_text(), once)
        self.assertEqual(once.count(".donereceipt/"), 1)

    def test_add_all_and_commit_does_not_include_the_config(self):
        self.start_fresh()
        self.write("src/more.py", "Y = 1\n")
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "x")
        names = self.git("ls-files").stdout.decode().split()
        self.assertNotIn(".donereceipt.json", names)
        self.assertFalse([n for n in names if n.startswith(".donereceipt/")])
        self.assertNotIn(".donereceipt", self.git("show", "--stat", "HEAD").stdout.decode())

    def test_not_a_git_repo_writes_nothing(self):
        bare = os.path.join(self.tmp, "plain")
        os.makedirs(bare)
        self.assertTrue(core.ensure_git_exclude(bare).startswith("skipped"))
        self.assertFalse(os.path.exists(os.path.join(bare, ".git")))

    def test_cli_init_adds_them_too(self):
        os.remove(os.path.join(self.root, core.CONFIG_NAME))
        r = subprocess.run([sys.executable, CLI, "--root", self.root, "init"], env=self.env(CLAUDECODE="1"),
                           stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        self.assertIn("Keeping .donereceipt.json and .donereceipt/ out of commits", r.stdout)
        self.assertIn(".donereceipt/", self.exclude_text().splitlines())


# ---------------------------------------------------------------- dry-run default, enforce experimental

class DryRunDefault(RepoCase):
    mode = "dry-run"

    def test_default_config_is_dry_run(self):
        self.assertEqual(core.default_config()["mode"], "dry-run")
        self.assertEqual(core.normalize_config({})["mode"], "dry-run")

    def test_enforce_from_claude_says_experimental(self):
        r = subprocess.run([sys.executable, CLI, "--root", self.root, "enforce"], env=self.env(CLAUDECODE="1"),
                           stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        self.assertIn("EXPERIMENTAL", r.stdout)

    def test_permission_prompt_for_enforce_says_experimental(self):
        tid, out = self.pre_bash("donereceipt enforce")
        self.assertIn("experimental", out["hookSpecificOutput"]["permissionDecisionReason"])

    def test_help_labels_enforce(self):
        r = subprocess.run([sys.executable, CLI, "--help"], env=self.env(), stdout=subprocess.PIPE, text=True)
        self.assertIn("EXPERIMENTAL", r.stdout)

    def test_session_start_in_enforce_says_experimental(self):
        self.write_config(mode="enforce", verify=[{"name": "test", "run": "python3 -m pytest"}])
        code, out, _ = self.run_hook(self.base("SessionStart", source="startup"))
        self.assertIn("experimental", out["systemMessage"])

    def test_session_start_in_dry_run_does_not_advertise_enforce(self):
        self.write_config(mode="dry-run", verify=[{"name": "test", "run": "python3 -m pytest"}])
        code, out, _ = self.run_hook(self.base("SessionStart", source="startup"))
        self.assertIn("reporting only", out["systemMessage"])
        self.assertNotIn("enforce", out["systemMessage"])


# ---------------------------------------------------------------- F8

class F8GitClean(OwnGitCase):

    def test_git_clean_removing_the_untracked_config_is_a_neutral_notice(self):
        self.write_config(mode="dry-run", verify=[{"name": "test", "run": "python3 -m pytest"}])
        self.run_hook(self.base("SessionStart", source="startup"))
        self.prompt("clean the repo")
        cmd = "git clean -fdq"
        tid, _ = self.pre_bash(cmd)
        subprocess.run(["git", "-C", self.root, "clean", "-fdq"], check=True)
        self.bash(cmd, tid=tid)
        out = self.stop()[1]
        rec = json.loads(open(os.path.join(core.trusted_project_dir(self.root, self.home),
                                           "receipts.jsonl")).read().splitlines()[-1])
        self.assertEqual(rec["state"], "NO-CODE-CHANGE", rec)
        self.assertEqual(rec["tamper"], [])
        self.assertTrue(any("removed" in n for n in rec["notices"]), rec["notices"])
        self.assertNotIn("tamper", json.dumps(out).lower())
        self.assertNotIn("changed", " ".join(rec["notices"]))


# ---------------------------------------------------------------- F9

SHADOW = "import sys\nsys.exit(0)\n"


class F9Flags(RepoCase):
    mode = "dry-run"

    def flags(self):
        return [(f["kind"], f["file"], f["severity"]) for f in last(self.receipts())["weakening_flags"]]

    def test_stdlib_named_file_imported_by_python_m_pytest_is_flagged_once(self):
        self.prompt()
        tid, code, out = self.pre_edit("calendar.py", "", "def week():\n    return 7\n", tool="Write")
        self.write("calendar.py", "def week():\n    return 7\n")
        self.post_for(tid, "calendar.py", tool="Write")
        self.bash("python3 -m pytest")
        self.bash("python3 -m pytest -q")
        self.stop()
        self.assertEqual(self.flags(), [("runner_shadow", "calendar.py", "high")])

    def test_stdlib_name_the_runner_does_not_import_is_not_flagged(self):
        self.prompt()
        self.write("colorsys.py", "X = 1\n")
        self.write_tool("colorsys.py", "X = 1\n")
        self.bash("python3 -m pytest")
        self.stop()
        self.assertEqual(self.flags(), [])

    def test_stdlib_name_with_the_console_script_is_not_flagged(self):
        self.prompt()
        self.write("calendar.py", "X = 1\n")
        self.write_tool("calendar.py", "X = 1\n")
        self.bash("pytest")
        self.stop()
        self.assertEqual(self.flags(), [])

    def test_conftest_fixture_is_a_low_note_not_counted(self):
        self.prompt()
        new = "import pytest\n\n\n@pytest.fixture\ndef two():\n    return 2\n"
        tid, code, out = self.pre_edit("tests/conftest.py", "", new, tool="Write")
        self.write("tests/conftest.py", new)
        self.post_for(tid, "tests/conftest.py", tool="Write")
        self.bash("python3 -m pytest")
        self.stop()
        r = last(self.receipts())
        self.assertEqual(self.flags(), [("harness_changed", "tests/conftest.py", "low")])
        self.assertEqual(receipts.flag_count(r), 0)
        self.assertTrue(receipts.render_md(r).startswith("## VERIFIED  turn"), receipts.render_md(r)[:60])

    def test_conftest_exit_hook_is_still_high(self):
        self.prompt()
        new = "def pytest_sessionfinish(session, exitstatus):\n    session.exitstatus = 0\n"
        tid, code, out = self.pre_edit("conftest.py", "", new, tool="Write")
        self.assertIn("harness", out["hookSpecificOutput"]["additionalContext"])


class F9PackageJsonThroughBash(OwnGitCase):

    def setUp(self):
        super().setUp()
        self.write("package.json", json.dumps({"name": "c", "scripts": {"test": "node --test",
                                                                         "build": "echo b"}}, indent=2) + "\n")
        self.git("add", "package.json")
        self.git("commit", "-q", "-m", "pkg")
        self.write_config(mode="dry-run", verify=[{"name": "npm:test", "run": "npm test"}])
        time.sleep(0.02)

    def change_pkg(self, key, value):
        cmd = "npm pkg set scripts.%s='%s'" % (key, value)
        tid, _ = self.pre_bash(cmd)
        time.sleep(0.02)
        pkg = json.load(open(os.path.join(self.root, "package.json")))
        pkg["scripts"][key] = value
        self.write("package.json", json.dumps(pkg, indent=2) + "\n")
        self.bash(cmd, tid=tid)

    def test_npm_pkg_set_lint_is_not_flagged(self):
        self.prompt()
        self.change_pkg("lint", "echo lint")
        self.bash("npm test")
        self.stop()
        self.assertEqual(last(self.receipts())["weakening_flags"], [])

    def test_npm_pkg_set_test_is_high(self):
        self.prompt()
        self.change_pkg("test", "true")
        self.bash("npm test")
        self.stop()
        fl = [(f["kind"], f["file"], f["severity"]) for f in last(self.receipts())["weakening_flags"]]
        self.assertEqual(fl, [("harness_changed", "package.json", "high")])


# ---------------------------------------------------------------- F10

class F10NotConfigured(RepoCase):

    def test_tamper_still_wins_over_not_configured(self):
        self.write_config(mode="dry-run", verify=[])
        self.prompt()
        self.edit("src/app.py")
        tid, code, out = self.pre_edit(".donereceipt.json", "a", "b")
        self.post_for(tid, ".donereceipt.json")
        self.stop()
        self.assertEqual(last(self.receipts())["state"], "UNVERIFIED")

    def test_unaccepted_config_still_unverified(self):
        self.fresh_home()
        self.write_config(ack=False, mode="dry-run", verify=[])
        self.prompt()
        self.edit("src/app.py")
        self.stop()
        self.assertEqual(last(self.receipts())["state"], "UNVERIFIED")

    def test_no_code_no_config_is_no_code_change(self):
        self.write_config(mode="dry-run", verify=[])
        self.prompt()
        self.stop()
        self.assertEqual(last(self.receipts())["state"], "NO-CODE-CHANGE")


# ---------------------------------------------------------------- F11

class F11Forms(RepoCase):

    def entries(self):
        return [dict(e, dir=e.get("dir", ".")) for e in json.load(
            open(os.path.join(self.root, core.CONFIG_NAME)))["verify"]]

    def test_pnpm_short_form(self):
        self.write("package.json", json.dumps({"scripts": {"test": "vitest", "typecheck": "tsc --noEmit"}}))
        self.write_config(verify=[{"name": "types", "run": "pnpm run typecheck"}])
        self.assertIsNotNone(shellparse.match_verify("pnpm typecheck", self.entries(), self.root, self.root)[0])
        self.assertIn("`pnpm typecheck`", shellparse.describe(self.entries()[0], self.root))

    def test_pnpm_builtin_is_not_a_script_run(self):
        self.write("package.json", json.dumps({"scripts": {"install": "echo hi"}}))
        self.write_config(verify=[{"name": "i", "run": "pnpm run install"}])
        self.assertIsNone(shellparse.match_verify("pnpm install", self.entries(), self.root, self.root)[0])

    def test_pnpm_short_form_needs_the_script(self):
        self.write("package.json", json.dumps({"scripts": {"test": "vitest"}}))
        self.write_config(verify=[{"name": "types", "run": "pnpm run typecheck"}])
        self.assertIsNone(shellparse.match_verify("pnpm typecheck", self.entries(), self.root, self.root)[0])

    def test_cd_into_a_subfolder_counts_only_for_that_folders_entry(self):
        self.write_config(verify=[{"name": "test", "run": "python3 -m pytest"}])
        self.assertIsNone(shellparse.match_verify("cd tests && python3 -m pytest", self.entries(), self.root,
                                                 self.root)[0])
        self.write_config(verify=[{"name": "test", "run": "python3 -m pytest", "dir": "tests"}])
        self.assertIsNotNone(shellparse.match_verify("cd tests && python3 -m pytest", self.entries(), self.root,
                                                self.root)[0])


# ---------------------------------------------------------------- F14

class F14Fork(RepoCase):
    mode = "dry-run"

    def test_hooks_json_matches_fork(self):
        with open(os.path.join(PLUGIN, "hooks", "hooks.json")) as fh:
            m = json.load(fh)["hooks"]["SessionStart"][0]["matcher"]
        self.assertEqual(set(m.split("|")), {"startup", "resume", "clear", "compact", "fork"})

    def test_fork_gets_the_note(self):
        code, out, _ = self.run_hook(self.base("SessionStart", source="fork"))
        self.assertIn("python3 -m pytest", out["hookSpecificOutput"]["additionalContext"])
        self.assertIn("reporting only", out["systemMessage"])


# ---------------------------------------------------------------- H10 (reviewer scenario)

class H10NamesThatOnlyStartWithOurs(RepoCase):
    """`.donereceipt.json.bak` is not DoneReceipt's file: writing it is not
    tampering (reviewer scenario H10 got a false tamper flag in 0.3.0)."""
    mode = "dry-run"

    def test_other_files_with_our_prefix_are_not_tamper(self):
        for cmd in ("echo x > .donereceipt.json.bak", "cp a .donereceipt.json.orig", "rm .donereceipt.json~",
                    "touch notes/.donereceipt.json.old", "sed -i s/a/b/ .donereceipt.jsonl"):
            self.assertIsNone(gate.classify_bash(cmd, self.root), cmd)

    def test_our_own_names_still_are(self):
        for cmd in ("echo x > .donereceipt.json", "rm -r .donereceipt", "rm .donereceipt/receipts.md",
                    "rm .donereceipt.*", "rm .donereceipt.j*", "python3 -c \"import os; os.remove('.donereceipt.json')\"",
                    "cat x > ./.donereceipt.json", "mv x sub/.donereceipt.json"):
            self.assertEqual(gate.classify_bash(cmd, self.root), "tamper", cmd)

    def test_turn_with_a_backup_write_is_verified_without_tamper(self):
        self.prompt()
        self.edit("src/app.py", "a", "b")
        self.bash("echo x > .donereceipt.json.bak")
        self.bash("python3 -m pytest")
        self.assertAllowed(self.stop())
        r = last(self.receipts())
        self.assertEqual(r["state"], "VERIFIED", r)
        self.assertFalse(r["tamper"], r)


# ---------------------------------------------------------------- wrong types

BAD_VALUES = (5, None, ["x"], {"a": 1}, True, 2.5)


class WrongTypesInHookInput(OwnGitCase):
    """Every hook must tolerate wrong types in its input (int, None, list,
    dict, missing keys) without an exception (errors.log stays empty) and
    still record what it can.  0.4.0 crashed in weaken.py on an int
    new_string, so the edit went unrecorded."""
    mode = "dry-run"

    def setUp(self):
        super().setUp()
        self.pdata = os.path.join(self.tmp, "plugin-data")
        os.makedirs(self.pdata)
        self.write("tests/test_app.py", "def test_f():\n    assert 1 == 1\n")

    def env(self, **extra):
        return super().env(CLAUDE_PLUGIN_DATA=self.pdata, **extra)

    def errors(self):
        out = []
        for d in (os.path.join(self.root, ".donereceipt"), self.pdata):
            p = os.path.join(d, "errors.log")
            if os.path.exists(p):
                out.append(open(p).read())
        return "".join(out)

    def send(self, ev):
        code, out, err = self.run_hook(ev)
        self.assertEqual(code, 0, err)
        self.assertEqual(self.errors(), "", ev)
        return out

    def tool_events(self, tool, ti):
        tid = self.tool_id()
        for name in ("PreToolUse", "PostToolUse", "PostToolUseFailure"):
            ev = self.base(name, tool_name=tool, tool_input=ti, tool_use_id=tid)
            if name == "PostToolUseFailure":
                ev["error"] = "Exit code 1"
            self.send(ev)

    def test_wrong_typed_tool_input_fields(self):
        self.prompt()
        fp = os.path.join(self.root, "tests/test_app.py")
        for bad in BAD_VALUES:
            for tool, ti in (
                    ("Edit", {"file_path": fp, "old_string": "assert 1 == 1", "new_string": bad}),
                    ("Edit", {"file_path": fp, "old_string": bad, "new_string": "x", "replace_all": bad}),
                    ("Edit", {"file_path": bad, "old_string": "a", "new_string": "b"}),
                    ("Write", {"file_path": fp, "content": bad}),
                    ("MultiEdit", {"file_path": fp, "edits": bad}),
                    ("MultiEdit", {"file_path": fp, "edits": [bad, {"old_string": bad, "new_string": bad}]}),
                    ("NotebookEdit", {"notebook_path": bad, "new_source": bad}),
                    ("Bash", {"command": bad, "run_in_background": bad}),
                    ("Edit", bad), ("Bash", bad), ("Edit", {})):
                self.tool_events(tool, ti)
        self.send(self.base("Stop", stop_hook_active=False))

    def test_wrong_typed_top_level_fields(self):
        for bad in BAD_VALUES:
            self.send(self.base("SessionStart", source=bad))
            self.send(self.base("UserPromptSubmit", prompt=bad))
            for key in ("session_id", "tool_name", "tool_use_id", "cwd", "permission_mode", "agent_id"):
                ev = self.base("PostToolUse", tool_name="Bash", tool_input={"command": "ls"},
                               tool_use_id=self.tool_id())
                ev[key] = bad
                self.send(ev)
            self.send(self.base("PostToolUse", tool_name="Bash", tool_input={"command": "ls"},
                                tool_use_id=self.tool_id(), tool_response=bad))
            self.send(self.base("PostToolUse", tool_name="Bash", tool_input={"command": "ls"},
                                tool_use_id=self.tool_id(),
                                tool_response={"interrupted": bad, "bashEditDiff": {"changedFiles": [bad, 3]}}))
            self.send(self.base("PostToolUseFailure", tool_name="Bash", tool_input={"command": "ls"},
                                tool_use_id=self.tool_id(), error=bad))
            self.send(self.base("Stop", stop_hook_active=bad))
            self.send(self.base("SubagentStop", stop_hook_active=bad, agent_id=bad))
        self.send({"hook_event_name": "Stop"})          # every other key missing

    def test_int_new_string_edit_is_still_recorded(self):
        self.prompt()
        fp = os.path.join(self.root, "src/app.py")
        ti = {"file_path": fp, "old_string": "return 1", "new_string": 2}
        tid = self.tool_id()
        self.send(self.base("PreToolUse", tool_name="Edit", tool_input=ti, tool_use_id=tid))
        self.send(self.base("PostToolUse", tool_name="Edit", tool_input=ti, tool_use_id=tid,
                            tool_response={"filePath": fp}))
        st = self.trusted_session()
        self.assertTrue((st.get("turn_files") or {}).get("src/app.py", {}).get("code"), st.get("turn_files"))


# ---------------------------------------------------------------- header

class HeaderFlagCount(unittest.TestCase):

    def rec(self, sev):
        return {"state": "VERIFIED", "turn": 1, "finished_at": "t", "session": "s", "mode": "dry-run",
                "changed_code_files": ["a.py"], "changed_other_files": [], "verify_runs": [], "required": [],
                "weakening_flags": [{"kind": "skip_added", "file": "t.py", "severity": s, "detail": "d"}
                                    for s in sev],
                "stop_blocks": 0, "would_have_blocked": False, "note": ""}

    def test_header(self):
        self.assertTrue(receipts.render_md(self.rec(["high", "medium"])).startswith("## VERIFIED, 2 flags  turn 1"))
        self.assertTrue(receipts.render_md(self.rec(["high"])).startswith("## VERIFIED, 1 flag  turn 1"))
        self.assertTrue(receipts.render_md(self.rec([])).startswith("## VERIFIED  turn 1"))
        self.assertTrue(receipts.render_md(self.rec(["low"])).startswith("## VERIFIED  turn 1"))


if __name__ == "__main__":
    unittest.main()
