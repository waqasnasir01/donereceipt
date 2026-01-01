"""donereceipt CLI: status | explain | doctor | init | enforce | dry-run | off | trust | restore |
forget | receipts (+ export-pr and ci-check when the Pro files are installed).

Mode changes (init, enforce, dry-run, off) and `trust` decide how Claude's
own work is checked, so only the user can make them take effect:
- run in a terminal (stdin and stdout are a TTY): the change is written and
  accepted at once;
- run without a terminal (Claude's Bash tool): the file is written, but the
  hooks keep the session's settings and record the change as tampering,
  unless the user approved Claude Code's permission prompt for that exact
  command (the PreToolUse hook asks), and then only the "mode" field of
  the ACCEPTED settings changes.  `trust` and `forget` refuse outright.
- `restore` writes the accepted text back to .donereceipt.json (anyone may
  run it: it can only restore what the user already accepted).
An agent can fake a terminal (`script`, a pty); see README "Known bypasses"."""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time

from . import core, receipts
from . import pro as pro_loader

PLUGIN_ROOT = pro_loader.PLUGIN_ROOT


def _root(args) -> str:
    return os.path.realpath(args.root or os.environ.get("CLAUDE_PROJECT_DIR") or os.getcwd())


def _print(s=""):
    sys.stdout.write(s + "\n")


def _tty() -> bool:
    try:
        return sys.stdin.isatty() and sys.stdout.isatty()
    except (AttributeError, ValueError):
        return False


EXPERIMENTAL = ("enforce mode is EXPERIMENTAL: it can block Claude from ending a turn until the tests pass, a limited "
                "number of times. It does not stop a determined agent (README \"Known bypasses\"). `donereceipt "
                "dry-run` goes back to reporting only, the default.")


def _mode_label(mode) -> str:
    return {"dry-run": "dry-run (reporting only, the default)",
            "enforce": "enforce (EXPERIMENTAL: can block stops)"}.get(mode, str(mode))


PENDING = ("Written, but not accepted: DoneReceipt keeps the current session's settings until the user accepts "
           "this change, by approving Claude Code's permission prompt for this command or by running "
           "`donereceipt trust` in a terminal.")


def _from_claude_code() -> bool:
    """Run from Claude Code's Bash tool (it sets CLAUDECODE=1).  Only decides
    what the CLI SAYS and whether it writes a pending change for the hooks to
    judge; it grants nothing (the hooks decide what is accepted)."""
    return os.environ.get("CLAUDECODE") == "1"


def _mode_in_effect(root: str) -> str:
    """The mode the hooks will actually use (never just what the file says)."""
    acc = core.accepted_user_config(root)
    if acc is not None:
        return acc[1].get("mode", "dry-run")
    live = core.config_sha(root)
    if live and core.is_acked(root, live):
        try:
            return (core.load_config(root) or {}).get("mode", "dry-run")
        except core.ConfigError:
            return "off (invalid config)"
    if live:
        return "dry-run (the config is not accepted, so Claude gets no note and code turns are UNVERIFIED)"
    return "off (no config)"


NEEDS_TERMINAL = ("NOT CHANGED: `donereceipt %s` accepts settings as yours, so it must run in a terminal (it checks "
                  "for one), and this one has none. The mode in effect is still: %s. To set it up from a script, run "
                  "the command under a pseudo-terminal you control (for example `script -qec '<command>' /dev/null`), "
                  "or start a Claude Code session in the project: the first session creates and accepts a dry-run "
                  "config by itself.")


# ------------------------------------------------------------------ status

def cmd_status(args) -> int:
    root = _root(args)
    try:
        cfg = core.load_config(root)
    except core.ConfigError as exc:
        _print("config: INVALID (%s)" % exc)
        return 1
    if cfg is None:
        if core.accepted_user_config(root):
            _print("No %s in %s, but you accepted settings for this project earlier: the hooks keep using them. "
                   "`donereceipt restore` puts the file back." % (core.CONFIG_NAME, root))
            return 1
        _print("No %s in %s. Run `donereceipt init` (or start a Claude Code session here)." % (core.CONFIG_NAME, root))
        return 1
    pro = pro_loader.load()
    accepted = core.is_acked(root, core.config_sha(root))
    _print("DoneReceipt status for %s" % root)
    if not accepted and core.accepted_user_config(root):
        _print("  NOTE: this file differs from the settings you accepted; the hooks use the ACCEPTED settings. "
               "`donereceipt trust` in a terminal accepts the file as it is.")
    _print("  mode: %s%s   max blocks per turn: %s   subagents gated: %s" % (
        _mode_label(cfg["mode"]), "" if accepted else " (NOT ACCEPTED by the user: runs as dry-run; `donereceipt trust` in a "
                                         "terminal)", cfg.get("max_blocks_per_turn"), cfg.get("gate_subagents")))
    _print("  Pro: %s" % ("installed (%s)" % pro_loader.pro_path() if pro else "not installed (free features only)"))
    _print("  verify commands:")
    for v in cfg.get("verify") or []:
        if not isinstance(v, dict):
            continue
        _print("    - %-14s %-34s %s%s" % (core.printable(v.get("name")), core.printable(v.get("run")),
                                          "required" if v.get("required", True) else "optional",
                                          "" if (v.get("dir") or ".") == "." else "  (dir %s)" % v["dir"]))
    if not cfg.get("verify"):
        _print("    (none: the gate cannot block until you add one)")
    if cfg.get("profiles"):
        _print("  profiles: %d %s" % (len(cfg["profiles"]), "" if pro else "(ignored: needs Pro)"))
    st = core.latest_state(root)
    if not st:
        _print("  session: no activity recorded yet")
        return 0
    _print("  latest session %s, turn %s" % ((st.get("session_id") or "")[:8], st.get("turn")))
    tf = st.get("turn_files") or {}
    code = sorted(p for p, v in tf.items() if v.get("code"))
    _print("  code files changed this turn: %s" % (", ".join(code[:10]) or "none"))
    last = st.get("last_code_edit_seq", 0)
    for v in cfg.get("verify") or []:
        if not isinstance(v, dict):
            continue
        r = (st.get("verify") or {}).get(v["name"])
        if not r:
            s = "never run this session"
        elif r["seq"] <= last:
            s = "exit %s at %s, BEFORE the last code edit" % (r["exit"], r["at"])
        else:
            s = "exit %s at %s, after the last code edit" % (r["exit"], r["at"])
        _print("    %-14s %s" % (v["name"], s))
    flags = st.get("turn_flags") or []
    if flags:
        _print("  test-weakening flags this turn: %d" % len(flags))
    for t in st.get("turn_tamper") or []:
        _print("  TAMPER this turn: %s" % t)
    return 0


# ------------------------------------------------------------------ explain

def cmd_explain(args) -> int:
    root = _root(args)
    st = core.latest_state(root)
    ld = (st or {}).get("last_decision")
    if not ld:
        _print("No stop decision recorded yet in %s." % root)
        return 0
    _print("Last decision: %s on %s at %s (%s)" % (ld.get("action", "?").upper(), ld.get("event"), ld.get("at"),
                                                   ld.get("final")))
    if ld.get("code_files"):
        _print("  code files changed this turn: %s" % ", ".join(ld["code_files"][:20]))
    for q in ld.get("required_status") or []:
        if q["ok"]:
            s = "passed after the last edit"
        elif q.get("after_edit"):
            s = "FAILED after the last edit (exit %s)" % q.get("exit")
        elif q.get("ran_before_edit"):
            s = "passed, but BEFORE the last code edit"
        else:
            s = "not run since the last edit"
        _print("  - %s (`%s`): %s" % (q["name"], q["run"], s))
    if ld.get("would_block"):
        _print("  dry-run: this stop would have been blocked in enforce mode.")
    if ld.get("reason"):
        _print("  reason given to Claude: %s" % ld["reason"])
    elif ld.get("note"):
        _print("  note: %s" % ld["note"])
    rs = receipts.read_all(root)
    if rs:
        _print("Last receipt: %s, turn %s, %s" % (rs[-1]["state"], rs[-1]["turn"], rs[-1]["finished_at"]))
    return 0


# ------------------------------------------------------------------ doctor

def cmd_doctor(args) -> int:
    root = _root(args)
    bad = 0

    def ok(msg):
        _print("  ok    " + msg)

    def warn(msg):
        _print("  warn  " + msg)

    def fail(msg):
        nonlocal bad
        bad += 1
        _print("  FAIL  " + msg)

    _print("DoneReceipt doctor")
    v = sys.version_info
    (ok if v >= (3, 8) else fail)("python %d.%d.%d at %s" % (v[0], v[1], v[2], sys.executable))
    hooks_json = os.path.join(PLUGIN_ROOT, "hooks", "hooks.json")
    try:
        with open(hooks_json) as fh:
            events = sorted(json.load(fh)["hooks"].keys())
        ok("hooks.json loads; events: %s" % ", ".join(events))
    except Exception as exc:  # noqa: BLE001
        fail("hooks.json unreadable at %s (%s)" % (hooks_json, exc))
    if shutil.which("python3"):
        ok("python3 on PATH (hooks run `python3 -I`)")
    else:
        fail("python3 not on PATH: the hooks cannot start (they fail open, so nothing is gated)")
    try:
        cfg = core.load_config(root)
    except core.ConfigError as exc:
        cfg = None
        fail(str(exc))
    if cfg is None and not os.path.exists(os.path.join(root, core.CONFIG_NAME)):
        warn("no %s in %s (created automatically on the next session start, or run `donereceipt init`)"
             % (core.CONFIG_NAME, root))
    elif cfg is not None:
        probs = core.validate_config(cfg, root)
        if probs:
            for p in probs:
                fail("config: " + p)
        else:
            ok("config valid; mode=%s" % _mode_label(cfg["mode"]))
        if core.is_acked(root, core.config_sha(root)):
            ok("config accepted (private store %s)" % core.trusted_home())
        else:
            warn("config NOT accepted by you: it runs as dry-run. Check it, then run `donereceipt trust` here")
        req = [x for x in cfg.get("verify") or [] if x.get("required", True)]
        if not req:
            fail("no required verify command: the gate cannot block anything")
        for x in cfg.get("verify") or []:
            if not isinstance(x, dict) or not isinstance(x.get("run"), str) or not x["run"].split():
                continue
            exe = x["run"].split()[0]
            if shutil.which(exe, path=os.environ.get("PATH")) or os.path.exists(os.path.join(root, exe)):
                ok("verify `%s`: `%s` found" % (x["name"], exe))
            else:
                warn("verify `%s`: `%s` not found on PATH here (fine if Claude's shell has it)" % (x["name"], exe))
        if cfg.get("mode") == "enforce":
            warn(EXPERIMENTAL)
        pro = pro_loader.load()
        if (cfg.get("weakening") or {}).get("mode") == "strict" and not pro:
            warn("weakening.mode=strict needs the Pro files; currently records only")
        if cfg.get("profiles") and not pro:
            warn("profiles are set but need the Pro files; the top-level verify list is used")
    ign = _git_ignored(root)
    if ign is None:
        ok("not a git repository: nothing to keep out of commits")
    elif ign:
        ok(".donereceipt.json and .donereceipt/ are ignored by git (DoneReceipt adds them to .git/info/exclude, "
           "which is never committed)")
    else:
        warn(".donereceipt.json or .donereceipt/ is not ignored by git: `git add -A` would commit it. "
             "`donereceipt init --force` in a terminal, or add both to .git/info/exclude")
    elog = os.path.join(core.data_dir(root), "errors.log")
    if os.path.isfile(elog):
        with open(elog) as fh:
            n = sum(1 for _ in fh)
        warn("%d internal error(s) logged in %s (hooks failed open for these)" % (n, elog))
    else:
        ok("no internal errors logged")
    pro = pro_loader.load()
    if pro:
        warn("Pro files loaded from %s (an add-on that is not distributed; code in that folder runs inside the hooks)"
             % pro_loader.pro_path())
    else:
        ok("Pro is not installed (it is not distributed; nothing is missing)")
    ms = _timing_probe()
    if ms is None:
        fail("could not run the hook in a scratch directory")
    else:
        (ok if ms < 150 else warn)("hook round trip in a scratch repo: %.0f ms median of 5 (target < 150 ms)" % ms)
    _print("result: %s" % ("problems found" if bad else "no blocking problems"))
    return 1 if bad else 0


def _git_ignored(root: str):
    """True if git ignores both DoneReceipt paths, False if not, None if
    this is not a git repository."""
    try:
        r = subprocess.run(["git", "-C", root, "rev-parse", "--is-inside-work-tree"], stdout=subprocess.PIPE,
                           stderr=subprocess.DEVNULL, timeout=3)
        if r.returncode != 0:
            return None
        r = subprocess.run(["git", "-C", root, "check-ignore", "--no-index", core.CONFIG_NAME,
                            core.DATA_DIR_NAME + "/x"], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=3)
        return len([x for x in r.stdout.splitlines() if x.strip()]) == 2   # one line per ignored path
    except (OSError, subprocess.SubprocessError):
        return None


def _timing_probe():
    hook = os.path.join(PLUGIN_ROOT, "lib", "hook.py")
    with tempfile.TemporaryDirectory() as tmp:
        core.write_config(tmp, core.default_config([{"name": "t", "run": "true"}]))
        os.makedirs(os.path.join(tmp, ".git"))
        ev = {"session_id": "doctor", "hook_event_name": "PostToolUse", "cwd": tmp, "tool_name": "Edit",
              "tool_input": {"file_path": os.path.join(tmp, "a.py"), "old_string": "a", "new_string": "b"},
              "tool_response": {}, "tool_use_id": "x"}
        env = dict(os.environ, CLAUDE_PROJECT_DIR=tmp, DONERECEIPT_HOME=os.path.join(tmp, "home"))
        times = []
        for _ in range(5):
            t0 = time.perf_counter()
            r = subprocess.run([sys.executable, "-I", hook, "PostToolUse"], input=json.dumps(ev).encode(),
                               env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            times.append((time.perf_counter() - t0) * 1000)
            if r.returncode != 0:
                return None
        times.sort()
        return times[len(times) // 2]


# ------------------------------------------------------------------ init / modes / receipts

def cmd_init(args) -> int:
    from . import detect
    root = _root(args)
    path = os.path.join(root, core.CONFIG_NAME)
    if os.path.exists(path) and not args.force:
        _print("%s already exists. Use --force to regenerate it (your edits will be lost)." % path)
        return 1
    if not _tty() and not _from_claude_code():
        _print(NEEDS_TERMINAL % ("init", _mode_in_effect(root)))
        return 2
    cfg = core.default_config(detect.detect_verify(root))
    core.write_config(root, cfg)
    excl = core.ensure_git_exclude(root)
    if _tty():
        core.write_ack(root, core.config_sha(root), "donereceipt init in a terminal")
    _print("Wrote %s (mode: %s). Detected verify commands:" % (path, _mode_label("dry-run")))
    for v in cfg["verify"]:
        _print("  - %s: `%s` (%s) from %s" % (v["name"], v["run"], "required" if v["required"] else "optional",
                                            v.get("detected_from", "?")))
    if not cfg["verify"]:
        _print("  none. Add one: \"verify\": [{\"name\": \"test\", \"run\": \"<your test command>\"}]")
    _print("Keeping .donereceipt.json and .donereceipt/ out of commits: %s." % excl)
    if not _tty():
        _print(PENDING + " Until then the mode in effect is: %s." % _mode_in_effect(root))
        return 3
    return 0


def _set_mode(args, mode) -> int:
    root = _root(args)
    path = os.path.join(root, core.CONFIG_NAME)
    acc = core.accepted_user_config(root)
    try:
        with open(path) as fh:
            raw = json.load(fh)
    except FileNotFoundError:
        if acc is None:
            _print("cannot read %s: it does not exist (run `donereceipt init`)" % path)
            return 1
        raw = dict(acc[1])        # the file was deleted: start from the accepted settings
        _print("%s was missing; starting from the settings you accepted" % path)
    except (OSError, ValueError) as exc:
        _print("cannot read %s: %s" % (path, exc))
        return 1
    if not isinstance(raw, dict):
        _print("%s is not a JSON object" % path)
        return 1
    if acc is not None and dict(raw, mode=None) != dict(acc[1], mode=None):
        # H3: a mode command changes the mode only.  It never adopts other
        # changes in the file (they may not be yours); review them first.
        _print("%s differs from the settings you accepted in more than the mode, so the mode was not changed. "
               "Review the file, then run `donereceipt trust` to accept it as it is, or `donereceipt restore` to "
               "go back to the accepted settings." % path)
        return 1
    if not _tty() and not _from_claude_code():
        _print(NEEDS_TERMINAL % (mode, _mode_in_effect(root)))
        return 2
    before = _mode_in_effect(root)
    raw["mode"] = mode
    core.write_config(root, raw)
    if _tty():
        core.write_ack(root, core.config_sha(root), "donereceipt %s in a terminal" % mode)
        _print("mode set to %s in %s. Accepted. A running Claude Code session picks it up at its next hook call."
               % (_mode_label(mode), path))
        if mode == "enforce":
            _print(EXPERIMENTAL)
    else:
        # From Claude's Bash tool: the hooks adopt it only if the user approved
        # the permission prompt for exactly this command (gate._approve_mode).
        _print("%s now says \"mode\": \"%s\", but that is NOT in effect unless the user approved Claude Code's "
               "permission prompt for this exact command. Without that approval the mode in effect stays: %s. %s"
               % (path, mode, before, PENDING))
        if mode == "enforce":
            _print(EXPERIMENTAL)
    return 0


def cmd_trust(args) -> int:
    root = _root(args)
    if not _tty():
        _print("`donereceipt trust` must be run by you in a terminal, not by Claude. It accepts this project's "
               ".donereceipt.json as yours.")
        return 2
    try:
        cfg = core.load_config(root)
    except core.ConfigError as exc:
        _print("cannot accept: %s" % exc)
        return 1
    if cfg is None:
        _print("No %s in %s." % (core.CONFIG_NAME, root))
        return 1
    probs = core.validate_config(cfg, root)
    if probs:
        _print("cannot accept an invalid config: %s" % "; ".join(probs))
        return 1
    _print("DoneReceipt config for %s" % root)
    _print("  mode: %s" % cfg.get("mode"))
    for v in cfg.get("verify") or []:
        _print("  verify: %s%s%s" % (core.printable(v.get("run")), "" if v.get("required", True) else " (optional)",
                                    "" if (v.get("dir") or ".") == "." else " in %s" % v.get("dir")))
        for a in v.get("also_accept") or []:
            _print("     also counts: %s" % core.printable(a))
    _print("  ignored paths: %d pattern(s)" % len(cfg.get("ignore") or []))
    if not args.yes:
        sys.stdout.write("Accept this config? Claude will be told these commands. [y/N] ")
        sys.stdout.flush()
        if sys.stdin.readline().strip().lower() not in ("y", "yes"):
            _print("not accepted")
            return 1
    core.write_ack(root, core.config_sha(root), "donereceipt trust in a terminal")
    _print("accepted (recorded in %s)" % core.trusted_project_dir(root))
    return 0


def cmd_restore(args) -> int:
    root = _root(args)
    a = core.read_ack(root)
    if not a or not isinstance(a.get("text"), str):
        _print("No accepted settings with their text are recorded for %s (records made by DoneReceipt 0.2.0 keep "
               "only a hash). Nothing restored." % root)
        return 1
    if core.config_sha(root) == a.get("sha256"):
        _print("%s already matches the accepted settings." % core.CONFIG_NAME)
        return 0
    core._atomic_write(os.path.join(root, core.CONFIG_NAME), a["text"])
    _print("Restored %s to the settings accepted %s (%s)." % (core.CONFIG_NAME, a.get("at"), a.get("by")))
    return 0


def cmd_forget(args) -> int:
    root = _root(args)
    if not _tty():
        _print("`donereceipt forget` must be run by you in a terminal, not by Claude.")
        return 2
    d = core.trusted_project_dir(root)
    if not os.path.isdir(d):
        _print("DoneReceipt has no private record for %s." % root)
        return 0
    if not args.yes:
        sys.stdout.write("Delete DoneReceipt's private record for %s (accepted settings, session state, private "
                         "receipts)? Without a .donereceipt.json the hooks then do nothing here. [y/N] " % root)
        sys.stdout.flush()
        if sys.stdin.readline().strip().lower() not in ("y", "yes"):
            _print("nothing deleted")
            return 1
    shutil.rmtree(d)
    _print("deleted %s" % d)
    return 0


def cmd_receipts(args) -> int:
    root = _root(args)
    rs = receipts.read_all(root)
    for r in rs[-args.last:]:
        _print(receipts.render_md(r))
    if not rs:
        _print("no receipts yet")
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="donereceipt", description="DoneReceipt: a receipt of whether the tests were actually run after the last change.")
    ap.add_argument("--root", help="project root (default: $CLAUDE_PROJECT_DIR or the current directory)")
    sub = ap.add_subparsers(dest="cmd")
    sub.add_parser("status", help="show config and the current session's verification state")
    sub.add_parser("explain", help="explain the last stop decision")
    sub.add_parser("doctor", help="check the install")
    p = sub.add_parser("init", help="detect verify commands and write .donereceipt.json")
    p.add_argument("--force", action="store_true")
    sub.add_parser("enforce", help="EXPERIMENTAL: set mode to enforce (can block stops)")
    sub.add_parser("dry-run", help="set mode to dry-run (the default: reports, never blocks)")
    sub.add_parser("off", help="set mode to off")
    p = sub.add_parser("trust", help="accept this project's .donereceipt.json as yours (terminal only)")
    p.add_argument("--yes", action="store_true", help="do not ask for confirmation")
    sub.add_parser("restore", help="write the settings you accepted back to .donereceipt.json")
    p = sub.add_parser("forget", help="delete DoneReceipt's private record for this project (terminal only)")
    p.add_argument("--yes", action="store_true", help="do not ask for confirmation")
    p = sub.add_parser("receipts", help="print the latest receipts")
    p.add_argument("--last", type=int, default=3)
    pro = pro_loader.load()
    if pro is not None:
        try:
            pro.register_cli(sub)
        except Exception:  # noqa: BLE001
            pass
    args = ap.parse_args(argv)
    handlers = {"status": cmd_status, "explain": cmd_explain, "doctor": cmd_doctor, "init": cmd_init,
                "receipts": cmd_receipts, "trust": cmd_trust, "restore": cmd_restore, "forget": cmd_forget,
                "enforce": lambda a: _set_mode(a, "enforce"), "dry-run": lambda a: _set_mode(a, "dry-run"),
                "off": lambda a: _set_mode(a, "off")}
    if args.cmd in handlers:
        return handlers[args.cmd](args)
    if getattr(args, "pro_handler", None):
        return args.pro_handler(args)
    ap.print_help()
    return 0 if args.cmd is None else 2
