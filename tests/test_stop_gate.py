"""Stop gate behaviour, driven through the real hook process."""
import json
import os
import unittest

from helpers import RepoCase


class StopGate(RepoCase):

    def test_dirty_then_stop_is_blocked(self):
        self.prompt()
        self.edit("src/app.py")
        out = self.assertBlocked(self.stop())
        self.assertIn("python3 -m pytest", out["reason"])
        self.assertIn("src/app.py", out["reason"])
        self.assertIn("[block 1 of 2]", out["reason"])
        self.assertEqual(self.receipts(), [], "a blocked stop is not a finished turn")

    def test_edit_then_verify_then_stop_is_allowed(self):
        self.prompt()
        self.edit("src/app.py")
        self.bash("python3 -m pytest")
        self.assertAllowed(self.stop())
        r = self.receipts()[-1]
        self.assertEqual(r["state"], "VERIFIED")
        self.assertEqual(r["changed_code_files"], ["src/app.py"])
        self.assertEqual([(v["name"], v["exit"]) for v in r["verify_runs"]], [("test", 0)])

    def test_verify_then_edit_is_blocked(self):
        self.prompt()
        self.edit("src/app.py")
        self.bash("python3 -m pytest")
        self.edit("src/app.py", "b", "c")
        out = self.assertBlocked(self.stop())
        self.assertIn("passed earlier, but code changed after it", out["reason"])

    def test_failing_verify_is_blocked_with_exit_code(self):
        self.prompt()
        self.edit("src/app.py")
        self.bash("python3 -m pytest", exit_code=1)
        out = self.assertBlocked(self.stop())
        self.assertIn("failed, exit 1", out["reason"])

    def test_docs_only_change_is_allowed(self):
        self.prompt()
        self.edit("README.md")
        self.edit("docs/guide/setup.md")
        self.edit("notes.txt")
        self.assertAllowed(self.stop())
        r = self.receipts()[-1]
        self.assertEqual(r["state"], "NO-CODE-CHANGE")
        self.assertEqual(sorted(r["changed_other_files"]), ["README.md", "docs/guide/setup.md", "notes.txt"])

    def test_edit_outside_project_is_ignored(self):
        self.prompt()
        self.run_hook(self.base("PostToolUse", tool_name="Write",
                                tool_input={"file_path": os.path.join(self.tmp, "scratch.py"), "content": "x"},
                                tool_response={}, tool_use_id=self.tool_id()))
        self.assertAllowed(self.stop())
        self.assertEqual(self.receipts()[-1]["state"], "NO-CODE-CHANGE")

    def test_no_change_turn_is_allowed(self):
        self.prompt()
        self.assertAllowed(self.stop())
        self.assertEqual(self.receipts()[-1]["state"], "NO-CODE-CHANGE")

    def test_failed_edit_does_not_dirty(self):
        self.prompt()
        self.edit("src/app.py", failed=True)
        self.assertAllowed(self.stop())

    def test_stop_hook_active_without_our_block_is_allowed(self):
        # Another plugin's Stop hook is already continuing the turn.
        self.prompt()
        self.edit("src/app.py")
        out = self.assertAllowed(self.stop(active=True))
        r = self.receipts()[-1]
        self.assertEqual(r["state"], "UNVERIFIED")
        self.assertIn("another stop hook", r["note"])
        self.assertIn("UNVERIFIED", out["systemMessage"])

    def test_stop_hook_active_with_no_progress_is_allowed(self):
        self.prompt()
        self.edit("src/app.py")
        self.assertBlocked(self.stop())
        # Claude tries to stop again without doing anything.
        self.assertAllowed(self.stop(active=True))
        self.assertEqual(self.receipts()[-1]["state"], "UNVERIFIED")

    def test_block_cap_then_unverified_receipt(self):
        self.prompt()
        self.edit("src/app.py")
        self.assertBlocked(self.stop())
        self.bash("ls")                     # progress, but not verification
        out = self.assertBlocked(self.stop(active=True))
        self.assertIn("[block 2 of 2]", out["reason"])
        self.bash("ls -la")
        out = self.assertAllowed(self.stop(active=True))
        r = self.receipts()[-1]
        self.assertEqual(r["state"], "UNVERIFIED")
        self.assertEqual(r["stop_blocks"], 2)
        self.assertIn("block limit of 2 reached", r["note"])
        self.assertIn("UNVERIFIED", out["systemMessage"])

    def test_block_cap_is_configurable(self):
        self.write_config(mode="enforce", max_blocks_per_turn=1,
                          verify=[{"name": "test", "run": "python3 -m pytest"}])
        self.prompt()
        self.edit("src/app.py")
        self.assertBlocked(self.stop())
        self.bash("ls")
        self.assertAllowed(self.stop(active=True))

    def test_block_counter_resets_on_new_prompt(self):
        self.prompt()
        self.edit("src/app.py")
        self.assertBlocked(self.stop())
        self.bash("ls")
        self.assertBlocked(self.stop(active=True))
        self.bash("ls")
        self.assertAllowed(self.stop(active=True))   # cap reached, turn ends UNVERIFIED
        self.prompt("next task")
        self.edit("src/app.py", "x", "y")
        out = self.assertBlocked(self.stop())
        self.assertIn("[block 1 of 2]", out["reason"])

    def test_blocked_then_verified_on_second_try(self):
        self.prompt()
        self.edit("src/app.py")
        self.assertBlocked(self.stop())
        self.bash("python3 -m pytest")
        self.assertAllowed(self.stop(active=True))
        r = self.receipts()[-1]
        self.assertEqual(r["state"], "VERIFIED")
        self.assertEqual(r["stop_blocks"], 1)

    def test_all_required_commands_must_pass(self):
        self.write_config(mode="enforce", verify=[
            {"name": "test", "run": "npm test"},
            {"name": "types", "run": "npm run typecheck"},
            {"name": "lint", "run": "npm run lint", "required": False}])
        self.prompt()
        self.edit("src/app.ts")
        self.bash("npm test")
        out = self.assertBlocked(self.stop())
        self.assertIn("npm run typecheck", out["reason"])
        self.assertNotIn("npm run lint", out["reason"])
        self.bash("npm run typecheck")
        self.assertAllowed(self.stop(active=True))
        self.assertEqual(self.receipts()[-1]["state"], "VERIFIED")

    def test_unverified_earlier_turn_does_not_block_a_question_turn(self):
        self.write_config(mode="enforce", max_blocks_per_turn=0,
                          verify=[{"name": "test", "run": "python3 -m pytest"}])
        self.prompt()
        self.edit("src/app.py")
        self.assertAllowed(self.stop())       # cap 0: never blocks
        self.prompt("what does this function do?")
        self.assertAllowed(self.stop())
        self.assertEqual(self.receipts()[-1]["state"], "NO-CODE-CHANGE")

    def test_no_required_command_allows_with_not_configured(self):
        # v0.4.0 (F10): its own state, not UNVERIFIED
        self.write_config(mode="enforce", verify=[])
        self.prompt()
        self.edit("src/app.py")
        out = self.assertAllowed(self.stop())
        r = self.receipts()[-1]
        self.assertEqual(r["state"], "NOT-CONFIGURED")
        self.assertIn("no required test command is configured", r["note"])
        self.assertIn("NOT-CONFIGURED", out["systemMessage"])

    def test_mode_off_does_nothing(self):
        self.write_config(mode="off", verify=[{"name": "test", "run": "python3 -m pytest"}])
        self.prompt()
        self.edit("src/app.py")
        code, out, _ = self.stop()
        self.assertEqual((code, out), (0, None))
        self.assertFalse(os.path.exists(os.path.join(self.root, ".donereceipt", "receipts.jsonl")))

    def test_bash_edit_diff_marks_dirty(self):
        # Claude Code can report files a Bash command changed (tool_response.bashEditDiff).
        self.prompt()
        self.bash("python3 -m pytest")
        self.run_hook(self.base("PostToolUse", tool_name="Bash", tool_use_id=self.tool_id(),
                                tool_input={"command": "sed -i s/a/b/ src/app.py"},
                                tool_response={"stdout": "", "stderr": "", "interrupted": False, "isImage": False,
                                               "bashEditDiff": {"changedFiles": [os.path.join(self.root, "src/app.py")],
                                                                "files": [], "moreFiles": 0}}))
        self.assertBlocked(self.stop())

    def test_receipt_holds_no_command_text_or_output(self):
        self.prompt()
        self.edit("src/app.py")
        self.bash("SECRET_TOKEN=hunter2 python3 -m pytest")   # not counted (env not allowed), not stored
        self.bash("CI=hunter2 python3 -m pytest")             # counted, value not stored
        self.assertAllowed(self.stop())
        for name in ("receipts.jsonl", "receipts.md"):
            with open(os.path.join(self.root, ".donereceipt", name)) as fh:
                text = fh.read()
            self.assertNotIn("hunter2", text)
            self.assertNotIn("SECRET_TOKEN", text)
            self.assertNotIn("1 failed", text)
        st_dir = os.path.join(self.root, ".donereceipt", "state")
        for f in os.listdir(st_dir):
            if f.endswith(".json"):
                with open(os.path.join(st_dir, f)) as fh:
                    self.assertNotIn("hunter2", fh.read())


class SurvivingMutants(RepoCase):
    """Two mutants survived the first suite (security review).  These kill them."""

    def test_failed_run_without_exit_code_line_is_a_failure(self):
        # gate: `if exit_code is None: exit_code = -1` mutated to `= 0` survived.
        self.prompt()
        self.edit("src/app.py")
        self.bash("python3 -m pytest", error="Command timed out after 2m 0.0s")
        out = self.assertBlocked(self.stop())
        self.assertIn("failed, exit -1", out["reason"])

    def test_new_prompt_resets_the_block_count_even_without_an_allowed_stop(self):
        # gate: the reset in on_user_prompt was removable because an allowed
        # Stop also resets it.  Here the user interrupts after two blocks, so no
        # Stop is ever allowed, then sends a new prompt.
        self.prompt()
        self.edit("src/app.py")
        self.assertBlocked(self.stop())
        self.bash("ls")
        self.assertBlocked(self.stop(active=True))      # cap (2) reached; user presses Esc here
        self.prompt("try again please")
        self.edit("src/app.py", "x", "y")
        out = self.assertBlocked(self.stop())
        self.assertIn("[block 1 of 2]", out["reason"])


class SubagentGate(RepoCase):

    def test_subagent_that_edited_must_verify(self):
        self.prompt()
        self.edit("src/app.py", agent="agent-1")
        out = self.assertBlocked(self.subagent_stop("agent-1"))
        self.assertIn("src/app.py", out["reason"])
        self.bash("python3 -m pytest", agent="agent-1")
        self.assertAllowed(self.subagent_stop("agent-1", active=True))

    def test_subagent_that_did_not_edit_is_allowed(self):
        self.prompt()
        self.edit("src/app.py")           # main agent edited
        self.assertAllowed(self.subagent_stop("agent-2"))

    def test_gate_subagents_false(self):
        self.write_config(mode="enforce", gate_subagents=False,
                          verify=[{"name": "test", "run": "python3 -m pytest"}])
        self.prompt()
        self.edit("src/app.py", agent="agent-1")
        code, out, _ = self.subagent_stop("agent-1")
        self.assertEqual((code, out), (0, None))


class DryRun(RepoCase):
    mode = "dry-run"

    def test_dry_run_never_blocks_and_records(self):
        self.prompt()
        self.edit("src/app.py")
        for active in (False, True, True):
            out = self.assertAllowed(self.stop(active=active))
        r = self.receipts()
        self.assertEqual(r[0]["state"], "UNVERIFIED")
        self.assertTrue(r[0]["would_have_blocked"])
        self.assertEqual(r[0]["stop_blocks"], 0)

    def test_dry_run_tells_the_user(self):
        self.prompt()
        self.edit("src/app.py")
        out = self.assertAllowed(self.stop())
        self.assertIn("[DoneReceipt dry-run] would have blocked", out["systemMessage"])

    def test_dry_run_subagent_never_blocks(self):
        self.prompt()
        self.edit("src/app.py", agent="agent-1")
        out = self.assertAllowed(self.subagent_stop("agent-1"))
        self.assertIn("dry-run", out["systemMessage"])


class SessionStart(RepoCase):

    def test_first_session_creates_dry_run_config(self):
        self.fresh_home()        # first use on this machine: no private record
        os.remove(os.path.join(self.root, ".donereceipt.json"))
        self.write("pyproject.toml", "[tool.pytest.ini_options]\n")
        code, out, _ = self.run_hook(self.base("SessionStart", source="startup", model="claude-x"))
        self.assertEqual(code, 0)
        with open(os.path.join(self.root, ".donereceipt.json")) as fh:
            cfg = json.load(fh)
        self.assertEqual(cfg["mode"], "dry-run")
        self.assertEqual(cfg["verify"][0]["run"], "python3 -m pytest")
        self.assertIn("reporting only (dry-run, the default)", out["systemMessage"])
        self.assertNotIn("enforce", out["systemMessage"])      # v0.4.0: enforce is opt-in, not advertised
        self.assertIn("python3 -m pytest", out["hookSpecificOutput"]["additionalContext"])

    def test_session_start_outside_a_project_writes_nothing(self):
        bare = os.path.join(self.tmp, "not-a-project")
        os.makedirs(bare)
        code, out, _ = self.run_hook(self.base("SessionStart", source="startup", cwd=bare),
                                     env=self.env(CLAUDE_PROJECT_DIR=bare))
        self.assertEqual((code, out), (0, None))
        self.assertEqual(os.listdir(bare), [])

    def test_invalid_config_turns_gate_off_and_says_so(self):
        self.fresh_home()        # an invalid config nobody ever accepted
        with open(os.path.join(self.root, ".donereceipt.json"), "w") as fh:
            fh.write('{"mode": "enforce", "verify": [ }')
        code, out, _ = self.run_hook(self.base("SessionStart", source="startup"))
        self.assertEqual(code, 0)
        self.assertIn("OFF", out["systemMessage"])
        self.prompt()
        self.edit("src/app.py")
        self.assertEqual(self.stop()[:2], (0, None))


if __name__ == "__main__":
    unittest.main()
