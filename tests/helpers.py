"""Test helpers: build scratch repos and feed hooks the documented stdin JSON
(https://code.claude.com/docs/en/hooks.md) through a real subprocess, exactly
as Claude Code runs them: `python3 -I <plugin>/lib/hook.py <event>`."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
PLUGIN = os.path.join(REPO, "plugins", "done-receipt")
HOOK = os.path.join(PLUGIN, "lib", "hook.py")
CLI = os.path.join(PLUGIN, "bin", "donereceipt")
PRO_DIR = os.path.join(PLUGIN, "pro")
# The Pro add-on is not in the public tree (scripts/make-public-tree.sh);
# tests that need it skip there.
HAVE_PRO = os.path.isfile(os.path.join(PRO_DIR, "donereceipt_pro", "__init__.py"))
sys.path.insert(0, os.path.join(PLUGIN, "lib"))


class RepoCase(unittest.TestCase):
    """Each test gets a fresh scratch repo with a .donereceipt.json."""
    pro = False          # load the Pro files?
    mode = "enforce"
    verify = None        # default set in setUp

    def setUp(self):
        if self.pro and not HAVE_PRO:
            self.skipTest("the Pro add-on is not in this tree")
        self.tmp = os.path.realpath(tempfile.mkdtemp(prefix="dr-test-"))
        self.root = os.path.join(self.tmp, "repo")
        os.makedirs(os.path.join(self.root, "src"))
        os.makedirs(os.path.join(self.root, "tests"))
        os.makedirs(os.path.join(self.root, ".git"))  # marks it as a project
        self.empty_pro = os.path.join(self.tmp, "no-pro")
        os.makedirs(self.empty_pro)
        # DoneReceipt's private store (outside the repo), isolated per test.
        self.home = os.path.join(self.tmp, "dr-home")
        self.session = "sess-1"
        self.n = 0
        if self.verify is None:
            verify = [{"name": "test", "run": "python3 -m pytest", "also_accept": ["pytest"]}]
        else:
            verify = self.verify
        self.write_config(mode=self.mode, verify=verify)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    # -- config / files
    def write_config(self, ack=True, **over):
        """Write .donereceipt.json.  ack=True also records it as accepted by
        the user in the private store (what `donereceipt trust` does), so
        the hooks use it as written.  ack=False = a config DoneReceipt did
        not create and the user did not accept (e.g. a cloned repo)."""
        from donereceipt import core
        cfg = core.default_config(over.pop("verify", []))
        cfg.update(over)
        core.write_config(self.root, cfg)
        if ack:
            core.write_ack(self.root, core.config_sha(self.root), "test", home=self.home)

    def write_raw_config(self, obj, ack=True):
        from donereceipt import core
        with open(os.path.join(self.root, core.CONFIG_NAME), "w") as fh:
            fh.write(obj if isinstance(obj, str) else json.dumps(obj))
        if ack:
            core.write_ack(self.root, core.config_sha(self.root), "test", home=self.home)

    def trusted_session(self):
        from donereceipt import core
        p = core.trusted_state_path(self.root, self.session, home=self.home)
        with open(p) as fh:
            return json.load(fh)

    def write(self, rel, text):
        p = os.path.join(self.root, rel)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "w") as fh:
            fh.write(text)
        return p

    def env(self, **extra):
        e = dict(os.environ)
        e["CLAUDE_PROJECT_DIR"] = self.root
        e["DONERECEIPT_PRO_DIR"] = PRO_DIR if self.pro else self.empty_pro
        e["DONERECEIPT_HOME"] = self.home
        e.pop("DONERECEIPT_DISABLE", None)
        e.pop("CLAUDECODE", None)          # tests that model Claude's Bash tool set it explicitly
        e.update(extra)
        return e

    # -- hook runner
    def run_hook(self, event: dict, raw: str = None, env=None):
        payload = raw if raw is not None else json.dumps(event)
        r = subprocess.run([sys.executable, "-I", HOOK, event.get("hook_event_name", "")],
                           input=payload.encode(), stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                           env=env or self.env(), timeout=30)
        out = r.stdout.decode().strip()
        parsed = json.loads(out) if out else None
        return r.returncode, parsed, r.stderr.decode()

    def base(self, name, **kw):
        ev = {"session_id": self.session, "transcript_path": "/dev/null", "cwd": self.root,
              "permission_mode": "default", "hook_event_name": name}
        ev.update(kw)
        return ev

    def tool_id(self):
        self.n += 1
        return "toolu_%04d" % self.n

    # -- documented event shapes
    def prompt(self, text="do the thing"):
        return self.run_hook(self.base("UserPromptSubmit", prompt=text))

    def edit(self, rel, old="a", new="b", failed=False, agent=None):
        tid = self.tool_id()
        ev = self.base("PostToolUseFailure" if failed else "PostToolUse", tool_name="Edit",
                       tool_input={"file_path": os.path.join(self.root, rel), "old_string": old,
                                   "new_string": new, "replace_all": False},
                       tool_use_id=tid)
        if failed:
            ev["error"] = "String to replace not found in file."
        else:
            ev["tool_response"] = {"filePath": os.path.join(self.root, rel)}
        if agent:
            ev["agent_id"], ev["agent_type"] = agent, "general-purpose"
        return self.run_hook(ev)

    def write_tool(self, rel, content):
        tid = self.tool_id()
        return self.run_hook(self.base("PostToolUse", tool_name="Write",
                                       tool_input={"file_path": os.path.join(self.root, rel), "content": content},
                                       tool_response={"filePath": os.path.join(self.root, rel), "type": "create"},
                                       tool_use_id=tid))

    def pre_bash(self, command, cwd=None, agent=None, tid=None, permission_mode="default"):
        """PreToolUse for a Bash call.  Returns (tid, parsed output)."""
        tid = tid or self.tool_id()
        ti = {"command": command, "description": "run", "timeout": 120000, "run_in_background": False}
        ev = self.base("PreToolUse", tool_name="Bash", tool_input=ti, tool_use_id=tid,
                       permission_mode=permission_mode)
        if cwd:
            ev["cwd"] = cwd
        if agent:
            ev["agent_id"], ev["agent_type"] = agent, "general-purpose"
        code, out, err = self.run_hook(ev)
        self.assertEqual(code, 0, err)
        return tid, out

    def bash(self, command, exit_code=0, cwd=None, background=False, interrupted=False, agent=None,
             pre=True, tid=None, error=None, permission_mode="default"):
        """PreToolUse + PostToolUse(/Failure) for one Bash call, as Claude Code fires them.
        pre=False skips PreToolUse (simulates a missing start record);
        tid=<id from pre_bash> finishes a call started earlier (parallel calls)."""
        if tid is None:
            tid = self.tool_id()
            if pre:
                self.pre_bash(command, cwd=cwd, agent=agent, tid=tid, permission_mode=permission_mode)
        ti = {"command": command, "description": "run", "timeout": 120000, "run_in_background": background}
        if error is not None:
            ev = self.base("PostToolUseFailure", tool_name="Bash", tool_input=ti, tool_use_id=tid,
                           error=error, is_interrupt=False, duration_ms=1200)
        elif exit_code == 0:
            ev = self.base("PostToolUse", tool_name="Bash", tool_input=ti, tool_use_id=tid,
                           tool_response={"stdout": "", "stderr": "", "interrupted": interrupted, "isImage": False},
                           duration_ms=1200)
        else:
            ev = self.base("PostToolUseFailure", tool_name="Bash", tool_input=ti, tool_use_id=tid,
                           error="Exit code %d\n1 failed, 3 passed" % exit_code, is_interrupt=False,
                           duration_ms=1200)
        if cwd:
            ev["cwd"] = cwd
        if agent:
            ev["agent_id"], ev["agent_type"] = agent, "general-purpose"
        return self.run_hook(ev)

    def claude_runs(self, change, command="./scripts/setup.sh", **kw):
        """Model a Claude Bash command whose side effect is `change()`:
        PreToolUse, then the side effect, then PostToolUse for the same call."""
        tid, _ = self.pre_bash(command, **kw)
        result = change()
        self.bash(command, tid=tid, **kw)
        return result

    def fresh_home(self):
        """A private store with no record of this project (a cloned repo on a
        machine where DoneReceipt never accepted anything)."""
        self.home = os.path.join(self.tmp, "dr-home-fresh-%d" % self.n)
        self.n += 1

    def pre_edit(self, rel, old, new, tool="Edit", replace_all=False):
        tid = self.tool_id()
        if tool == "Write":
            ti = {"file_path": os.path.join(self.root, rel), "content": new}
        else:
            ti = {"file_path": os.path.join(self.root, rel), "old_string": old, "new_string": new,
                  "replace_all": replace_all}
        ev = self.base("PreToolUse", tool_name=tool, tool_input=ti, tool_use_id=tid)
        code, out, err = self.run_hook(ev)
        return tid, code, out

    def post_for(self, tid, rel, tool="Edit"):
        return self.run_hook(self.base("PostToolUse", tool_name=tool,
                                       tool_input={"file_path": os.path.join(self.root, rel)},
                                       tool_response={"filePath": os.path.join(self.root, rel)},
                                       tool_use_id=tid))

    def stop(self, active=False):
        return self.run_hook(self.base("Stop", stop_hook_active=active,
                                       last_assistant_message="All done, tests pass.",
                                       background_tasks=[], session_crons=[]))

    def subagent_stop(self, agent, active=False):
        return self.run_hook(self.base("SubagentStop", stop_hook_active=active, agent_id=agent,
                                       agent_type="general-purpose",
                                       agent_transcript_path="/dev/null",
                                       last_assistant_message="done", background_tasks=[], session_crons=[]))

    # -- assertions
    def assertBlocked(self, result):
        code, out, err = result
        self.assertEqual(code, 0, err)
        self.assertIsNotNone(out, "expected a block decision, got no output")
        self.assertEqual(out.get("decision"), "block", out)
        self.assertTrue(out.get("reason"))
        return out

    def assertAllowed(self, result):
        code, out, err = result
        self.assertEqual(code, 0, err)
        if out is not None:
            self.assertNotEqual(out.get("decision"), "block", out)
            self.assertNotIn("additionalContext", (out.get("hookSpecificOutput") or {}),
                             "additionalContext on Stop would continue the conversation")
        return out

    def receipts(self):
        p = os.path.join(self.root, ".donereceipt", "receipts.jsonl")
        if not os.path.exists(p):
            return []
        with open(p) as fh:
            return [json.loads(l) for l in fh if l.strip()]
