"""Fail-open behaviour, auto-detection, plugin file shape, CLI, latency."""
import json
import os
import subprocess
import sys
import time
import unittest

from helpers import RepoCase, PLUGIN, CLI, HOOK, REPO
from donereceipt.detect import detect_verify


class FailOpen(RepoCase):

    def test_garbage_stdin_exits_0_silently(self):
        for raw in ("not json", "{", "[1,2]", ""):
            code, out, err = self.run_hook({"hook_event_name": "Stop"}, raw=raw)
            self.assertEqual((code, out), (0, None), raw)

    def test_internal_error_fails_open_and_is_logged(self):
        # An internal error BEFORE a decision exists (here: a private state
        # record with a field of the wrong type) fails open and is logged.
        from donereceipt import core
        self.prompt()
        self.edit("src/app.py")
        p = core.trusted_state_path(self.root, self.session, home=self.home)
        with open(p) as fh:
            st = json.load(fh)
        st["turn_files"] = "not a dict"
        with open(p, "w") as fh:
            json.dump(st, fh)
        code, out, err = self.stop()
        self.assertEqual((code, out), (0, None))
        self.assertEqual(err, "")
        with open(os.path.join(self.root, ".donereceipt", "errors.log")) as fh:
            log = fh.read()
        self.assertIn("hook:Stop", log)
        self.assertIn("Error", log)

    def test_unwritable_state_mirror_from_the_start_still_blocks(self):
        # H2: .donereceipt/state is a file before the session: the mirror can
        # never be written, but the decision is made and emitted (not fail open).
        os.makedirs(os.path.join(self.root, ".donereceipt"))
        with open(os.path.join(self.root, ".donereceipt", "state"), "w") as fh:
            fh.write("not a directory")
        self.prompt()
        self.edit("src/app.py")
        self.assertBlocked(self.stop())

    def test_corrupt_private_state_starts_clean(self):
        # An internal problem (the private copy is unreadable) must not block.
        from donereceipt import core
        self.prompt()
        self.edit("src/app.py")
        with open(core.trusted_state_path(self.root, self.session, home=self.home), "w") as fh:
            fh.write("{{{")
        sdir = os.path.join(self.root, ".donereceipt", "state")
        for f in os.listdir(sdir):
            if f.endswith(".json"):
                os.remove(os.path.join(sdir, f))
        self.assertAllowed(self.stop())  # state lost -> no known edits -> allowed, not a crash

    def test_corrupt_project_state_copy_is_tampering(self):
        # The project copy is the agent-writable one: garbling it is recorded, not ignored.
        self.prompt()
        self.edit("src/app.py")
        sdir = os.path.join(self.root, ".donereceipt", "state")
        for f in os.listdir(sdir):
            if f.endswith(".json"):
                with open(os.path.join(sdir, f), "w") as fh:
                    fh.write("{{{")
        out = self.assertBlocked(self.stop())
        self.assertIn("state file", out["reason"])

    def test_private_store_not_writable_falls_back_to_project_copy(self):
        # Fail open: if the private store cannot be created, the gate still works from the project copy.
        with open(os.path.join(self.tmp, "blocker"), "w") as fh:
            fh.write("a file where a directory should be")
        env = self.env(DONERECEIPT_HOME=os.path.join(self.tmp, "blocker", "home"))
        ev = self.base("PostToolUse", tool_name="Edit", tool_use_id="t1", tool_response={},
                       tool_input={"file_path": os.path.join(self.root, "src/app.py"), "old_string": "a",
                                   "new_string": "b"})
        self.run_hook(ev, env=env)
        code, out, _ = self.run_hook(self.base("Stop", stop_hook_active=False), env=env)
        self.assertEqual(code, 0)
        # The ack lives in the unwritable store too, so the config is not accepted: dry-run, never a block.
        self.assertNotEqual((out or {}).get("decision"), "block")

    def test_disable_env_var(self):
        self.edit("src/app.py")
        code, out, _ = self.run_hook(self.base("Stop", stop_hook_active=False),
                                     env=self.env(DONERECEIPT_DISABLE="1"))
        self.assertEqual((code, out), (0, None))

    def test_missing_config_is_inactive(self):
        # A project DoneReceipt never recorded anything for: no config = off.
        # (With a private record, a missing config is not "off": see
        # test_fixv2.H1MissingConfig.)
        self.fresh_home()
        os.remove(os.path.join(self.root, ".donereceipt.json"))
        self.edit("src/app.py")
        self.assertEqual(self.stop()[:2], (0, None))

    def test_concurrent_post_tool_events_are_not_lost(self):
        procs = []
        for i in range(12):
            ev = self.base("PostToolUse", tool_name="Edit", tool_use_id="t%d" % i,
                           tool_input={"file_path": os.path.join(self.root, "src/f%d.py" % i),
                                       "old_string": "a", "new_string": "b"}, tool_response={})
            p = subprocess.Popen([sys.executable, "-I", HOOK, "PostToolUse"], stdin=subprocess.PIPE,
                                 stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=self.env())
            p.stdin.write(json.dumps(ev).encode())
            p.stdin.close()
            procs.append(p)
        for p in procs:
            p.wait(timeout=30)
            self.assertEqual(p.returncode, 0)
        self.prompt()
        self.bash("python3 -m pytest")
        self.assertAllowed(self.stop())
        self.assertEqual(len(self.receipts()[-1]["changed_code_files"]), 12)


class Detect(RepoCase):

    def fresh(self, files):
        root = os.path.join(self.tmp, "d%d" % len(os.listdir(self.tmp)))
        os.makedirs(root)
        for rel, text in files.items():
            p = os.path.join(root, rel)
            os.makedirs(os.path.dirname(p), exist_ok=True)
            with open(p, "w") as fh:
                fh.write(text)
        return {e["name"]: e for e in detect_verify(root)}

    def test_npm(self):
        d = self.fresh({"package.json": json.dumps({"scripts": {"test": "vitest run", "lint": "eslint .",
                                                                "typecheck": "tsc --noEmit"}})})
        self.assertEqual(d["npm:test"]["run"], "npm test")
        self.assertTrue(d["npm:typecheck"]["required"])
        self.assertFalse(d["npm:lint"]["required"])

    def test_npm_default_test_script_ignored(self):
        d = self.fresh({"package.json": json.dumps({"scripts": {"test": 'echo "Error: no test specified" && exit 1'}})})
        self.assertEqual(d, {})

    def test_pnpm_and_yarn(self):
        self.assertIn("pnpm:test", self.fresh({"package.json": '{"scripts":{"test":"jest"}}', "pnpm-lock.yaml": ""}))
        self.assertEqual(self.fresh({"package.json": '{"scripts":{"test":"jest"}}', "yarn.lock": ""})["yarn:test"]["run"],
                         "yarn test")

    def test_pytest(self):
        d = self.fresh({"pyproject.toml": "[tool.pytest.ini_options]\naddopts='-q'\n[tool.mypy]\n"})
        self.assertEqual(d["pytest"]["run"], "python3 -m pytest")
        self.assertIn("mypy", d)

    def test_unittest_fallback(self):
        d = self.fresh({"setup.py": "", "tests/test_x.py": ""})
        self.assertEqual(d["unittest"]["run"], "python3 -m unittest discover")

    def test_makefile_takes_priority(self):
        d = self.fresh({"Makefile": "test:\n\tpytest\nlint:\n\truff .\n", "pytest.ini": "[pytest]\n"})
        self.assertTrue(d["make:test"]["required"])
        self.assertFalse(d["pytest"]["required"])

    def test_cargo_and_go(self):
        self.assertEqual(self.fresh({"Cargo.toml": ""})["cargo:test"]["run"], "cargo test")
        self.assertEqual(self.fresh({"go.mod": ""})["go:test"]["run"], "go test ./...")

    def test_nothing(self):
        self.assertEqual(self.fresh({"README.md": "hi"}), {})


class PluginFiles(unittest.TestCase):
    """The shipped files match the shapes in the official docs."""

    def test_plugin_manifest(self):
        with open(os.path.join(PLUGIN, ".claude-plugin", "plugin.json")) as fh:
            m = json.load(fh)
        self.assertEqual(m["name"], "done-receipt")
        with open(os.path.join(REPO, ".claude-plugin", "marketplace.json")) as fh:
            mk = json.load(fh)
        self.assertEqual(mk["plugins"][0]["name"], m["name"])
        self.assertEqual(mk["plugins"][0]["source"], "./plugins/done-receipt")
        self.assertTrue(mk["owner"]["name"])

    def test_hooks_json_shape(self):
        with open(os.path.join(PLUGIN, "hooks", "hooks.json")) as fh:
            h = json.load(fh)
        self.assertEqual(set(h["hooks"]), {"SessionStart", "UserPromptSubmit", "PreToolUse", "PostToolUse",
                                           "PostToolUseFailure", "Stop", "SubagentStop"})
        for event, groups in h["hooks"].items():
            for g in groups:
                if event in ("Stop", "UserPromptSubmit"):
                    self.assertNotIn("matcher", g)  # no matcher support on these events
                for hk in g["hooks"]:
                    self.assertEqual(hk["type"], "command")
                    self.assertEqual(hk["command"], "python3")
                    self.assertEqual(hk["args"][:2], ["-I", "${CLAUDE_PLUGIN_ROOT}/lib/hook.py"])
                    self.assertNotIn("onFailure", hk)  # must fail open
                    self.assertLessEqual(hk["timeout"], 15)


class Cli(RepoCase):

    def cli(self, *args, env=None):
        r = subprocess.run([sys.executable, CLI, "--root", self.root] + list(args), stdout=subprocess.PIPE,
                           stderr=subprocess.PIPE, env=self.env(**(env or {})), stdin=subprocess.DEVNULL, timeout=60)
        return r.returncode, r.stdout.decode() + r.stderr.decode()

    def test_status_explain_doctor(self):
        self.prompt()
        self.edit("src/app.py")
        self.stop()
        code, out = self.cli("status")
        self.assertEqual(code, 0, out)
        self.assertIn("mode: enforce", out)
        self.assertIn("src/app.py", out)
        code, out = self.cli("explain")
        self.assertIn("BLOCK", out)
        self.assertIn("not run since the last edit", out)
        code, out = self.cli("doctor")
        self.assertIn("hook round trip", out)
        self.assertIn("result:", out)

    def test_init_and_modes(self):
        self.fresh_home()     # a project DoneReceipt has no record of (else see test_fixv2.H3ModeApproval)
        os.remove(os.path.join(self.root, ".donereceipt.json"))
        self.write("package.json", '{"scripts":{"test":"jest"}}')
        # From Claude's Bash tool (no terminal): written, but said to be pending, and init exits non-zero
        cc = dict(CLAUDECODE="1")
        code, out = self.cli("init", env=cc)
        self.assertEqual(code, 3, out)
        self.assertIn("npm test", out)
        self.assertIn("not accepted", out)
        self.assertEqual(self.cli("init", env=cc)[0], 1)  # refuses to overwrite
        code, out = self.cli("enforce", env=cc)
        self.assertIn("NOT in effect", out)
        with open(os.path.join(self.root, ".donereceipt.json")) as fh:
            self.assertEqual(json.load(fh)["mode"], "enforce")
        self.cli("dry-run", env=cc)
        with open(os.path.join(self.root, ".donereceipt.json")) as fh:
            self.assertEqual(json.load(fh)["mode"], "dry-run")

    def test_free_cli_has_no_pro_commands(self):
        code, out = self.cli("--help")
        self.assertNotIn("export-pr", out)


class Latency(RepoCase):

    def test_hook_latency(self):
        """Median wall time of a full hook process (python start + work). Target < 150 ms."""
        self.prompt()
        samples = {}
        for name, fn in (("PostToolUse(Edit)", lambda: self.edit("src/app.py")),
                         ("PostToolUse(Bash)", lambda: self.bash("python3 -m pytest")),
                         ("Stop", lambda: self.stop())):
            ts = []
            for _ in range(9):
                t0 = time.perf_counter()
                fn()
                ts.append((time.perf_counter() - t0) * 1000)
            ts.sort()
            samples[name] = ts[len(ts) // 2]
        sys.stderr.write("\n  hook latency medians (ms): %s\n" % ", ".join("%s=%.0f" % kv for kv in samples.items()))
        for name, ms in samples.items():
            self.assertLess(ms, 300, "%s took %.0f ms" % (name, ms))  # loose bound; target is < 150


if __name__ == "__main__":
    unittest.main()
