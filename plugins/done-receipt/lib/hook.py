"""Hook entry point.  Usage (from hooks/hooks.json, exec form):

    python3 -I ${CLAUDE_PLUGIN_ROOT}/lib/hook.py <event>

Reads the hook input JSON on stdin, prints at most one JSON object on
stdout, and ALWAYS exits 0.  Any internal error is written to
.donereceipt/errors.log and the hook prints nothing, so Claude Code carries
on as if the hook were not installed (fail open).
"""
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))


def main() -> int:
    root = None
    event_arg = sys.argv[1] if len(sys.argv) > 1 else ""
    try:
        from donereceipt import core, gate
        raw = sys.stdin.read()
        event = json.loads(raw) if raw.strip() else {}
        if not isinstance(event, dict):
            return 0
        event = core.clean_event(event)     # wrong-typed fields coerced or dropped, once
        if os.environ.get("DONERECEIPT_DISABLE") == "1":
            return 0
        root = core.project_root(event)
        name = event.get("hook_event_name") or event_arg
        if name == "SessionStart":
            out = gate.on_session_start(event)
        elif name == "UserPromptSubmit":
            out = gate.on_user_prompt(event)
        elif name == "PreToolUse":
            out = gate.on_pre_tool(event)
        elif name == "PostToolUse":
            out = gate.on_post_tool(event, failed=False)
        elif name == "PostToolUseFailure":
            out = gate.on_post_tool(event, failed=True)
        elif name in ("Stop", "SubagentStop"):
            event.setdefault("hook_event_name", name)
            out = gate.on_stop(event)
        else:
            out = None
        if out:
            sys.stdout.write(json.dumps(out))
        return 0
    except BaseException:  # noqa: BLE001 - fail open, always
        try:
            from donereceipt import core
            core.log_error(root, "hook:%s" % event_arg)
        except BaseException:  # noqa: BLE001
            pass
        return 0


if __name__ == "__main__":
    code = main()
    sys.stdout.flush()
    os._exit(code)
