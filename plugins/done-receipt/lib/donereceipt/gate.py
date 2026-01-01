"""Event handlers.  Each takes the hook input dict and returns either None
(no output: Claude Code proceeds normally) or a dict printed as JSON.

How the stop decision is made (see decide_stop):
  1. Edit/Write/MultiEdit/NotebookEdit inside the project, on a file that is
     not ignored (docs, images...), marks the session "dirty" at sequence N.
     At Stop, files changed on disk since the turn started (git status +
     mtime) also count, which catches edits made through Bash.
  2. A Bash command that matches a configured verify command (see
     shellparse) records "passed" or its exit code, at the sequence number
     it got when it STARTED (PreToolUse), plus its finish time.
  3. At Stop: if this turn changed code, every *required* verify command
     must have passed, having started after the last code edit and finished
     after the last on-disk change.  Otherwise the stop is blocked with a
     reason naming the exact commands, up to max_blocks_per_turn times, and
     only again if something happened since the previous block.  Then the
     turn ends and the receipt says UNVERIFIED.

Settings are the ACCEPTED ones, not the file's: the private store keeps
the text of the config the user accepted (or DoneReceipt created), and
while .donereceipt.json differs from it (edited, deleted, re-created) the
hooks keep using the accepted text, in this session and in later ones.
A change is adopted only when the user accepts it (`donereceipt trust` in
a terminal, or approving Claude Code's permission prompt for a plain
`donereceipt enforce|dry-run|off`, which changes the mode field and
nothing else).

Who changed it decides what is said, not which settings apply:
- a change made by one of Claude's tool calls (an edit tool on the file, or
  the file changing while a Claude Bash command ran) is tampering: the turn
  is UNVERIFIED and, in enforce mode, the stop is blocked so Claude says
  what it did;
- a change made outside Claude's tool calls (usually the user's editor) is
  shown to the user once, with the one command that accepts it.
Changes to DoneReceipt's state files (deleted, edited, made unwritable) are
tampering whoever made them; the block reason only tells Claude it did it
when a Claude tool call did.
"""
from __future__ import annotations

import json
import os
import re
import shlex
import subprocess
import time

from . import core
from . import harness
from . import pro as pro_loader
from . import receipts

EDIT_TOOLS = ("Edit", "Write", "MultiEdit", "NotebookEdit")
# Permission modes in which a PreToolUse "ask" is shown to the user.  auto:
# permission-modes.md says Claude Code does not offer "switch to auto mode"
# on prompts forced by a hook "because auto mode still shows you those
# prompts" (docs/SOURCES.md).  In bypassPermissions and dontAsk an "ask" is
# not a reliable human decision, so it never counts as approval.  A plugin
# "mod" can approve such a prompt in some setups (permissions.md); that is
# listed in the README's known bypasses.
APPROVAL_MODES = ("default", "acceptEdits", "plan", "auto")
APPROVABLE_MODES = ("enforce", "dry-run", "off")
MODE_TEXT_RX = re.compile(r"\bdonereceipt\s+(?:--root\s+\S+\s+)?(?:enforce|dry-run|off|init|trust|forget)\b")
READONLY_CMDS = {"cat", "head", "tail", "less", "more", "ls", "grep", "rg", "egrep", "fgrep", "wc", "stat",
                 "file", "jq", "diff", "cmp", "sha256sum", "shasum", "md5sum", "cd", "pwd", "echo", "printf",
                 "sort", "uniq", "nl", "od", "xxd", "hexdump", "strings", "tree", "realpath", "readlink",
                 "basename", "dirname", "test", "[", "true", "bat", "column", "cut", "tr", "awk", "base64"}
READONLY_GIT = {"status", "diff", "log", "show", "add", "commit", "ls-files", "blame", "grep", "check-ignore",
                "rev-parse", "show-ref", "ls-tree", "cat-file", "shortlog", "describe", "reflog"}
READ_SUBCOMMANDS = {"status", "explain", "doctor", "receipts", "restore", "--help", "-h"}
SHELLY = {"bash", "sh", "zsh", "dash", "ksh", "fish", "script", "eval", "xargs", "env", "sudo", "nohup", "nice",
          "exec", "command", "timeout", "watch", "node", "perl", "ruby", "source", ".", "su", "doas", "parallel"}
WRITE_REDIRECTS = {">", ">>", ">|", "&>", "&>>", ">&", "<>"}
SEPARATORS = {"&&", "||", ";", "|", "|&", "&", "(", ")", ";;", "&;", ";&", ";;&"}
GIT_TIMEOUT_S = 3
DISK_FILE_CAP = 5000


# ---------------------------------------------------------------- helpers

def _agent(event: dict) -> str:
    return event.get("agent_id") or "main"


def _file_of(event: dict) -> str:
    ti = event.get("tool_input") or {}
    if not isinstance(ti, dict):
        return ""
    p = ti.get("file_path") or ti.get("notebook_path") or ""
    return p if isinstance(p, str) else ""


def _command_of(event: dict) -> str:
    ti = event.get("tool_input") or {}
    c = ti.get("command") if isinstance(ti, dict) else None
    return c if isinstance(c, str) else ""


def _is_own_file(rel: str) -> bool:
    return core.is_own_file(rel)


def _add_flag(st: dict, f: dict) -> None:
    """Add a flag to the turn unless one of the same kind for the same file
    is already there (F9: one change, one flag)."""
    lst = st.setdefault("turn_flags", [])
    key = (f.get("kind"), f.get("file"))
    if any((g.get("kind"), g.get("file")) == key for g in lst):
        return
    lst.append(f)


def _mentions_dr(tok: str, home: str) -> bool:
    """Does this word refer to DoneReceipt's config, data dir or private store?

    `.donereceipt` / `.donereceipt.json` (or a glob that could match them)
    count; a longer name such as `.donereceipt.json.bak` is someone else's
    file (H10: writing a backup there was a false tamper flag)."""
    for m in re.finditer(r"(?:^|[/=\s'\"(,])\.donereceipt([A-Za-z0-9._~*?\[\]-]*)", tok):
        rest = m.group(1)
        if rest in ("", ".json") or any(ch in rest for ch in "*?["):
            return True
    return home in tok or "DONERECEIPT_HOME" in tok or ".local/state/donereceipt" in tok


def _is_py(word: str) -> bool:
    return re.fullmatch(r"python(?:3(?:\.\d+)?)?", os.path.basename(word)) is not None


def _dr_invocation(words: list):
    """If the segment runs the donereceipt CLI, its arguments; else None."""
    if not words:
        return None
    if os.path.basename(words[0]) == "donereceipt":
        return words[1:]
    if _is_py(words[0]) and len(words) > 1 and os.path.basename(words[1]) == "donereceipt":
        return words[2:]
    return None


def _segment_writes(words: list, redirect_targets: list, home: str) -> bool:
    """True if this simple command may write to DoneReceipt's files."""
    if any(_mentions_dr(tg, home) for tg in redirect_targets):
        return True
    if not any(_mentions_dr(w, home) for w in words):
        return False
    i = 0
    while i < len(words) and re.match(r"[A-Za-z_][A-Za-z0-9_]*=", words[i]):
        i += 1
    if i >= len(words):
        return True
    cmd, args = os.path.basename(words[i]), words[i + 1:]
    if cmd in READONLY_CMDS:
        if cmd == "sort" and any(a == "-o" or a.startswith("-o") or a.startswith("--output") for a in args):
            return True
        return False
    if cmd == "git":
        sub = next((a for a in args if not a.startswith("-")), "")
        return sub not in READONLY_GIT
    if cmd in ("cp", "rsync", "install"):
        pos = [a for a in args if not a.startswith("-")]
        if any(a in ("-t", "--target-directory") or a.startswith("--target-directory=") for a in args):
            return True
        return bool(pos) and _mentions_dr(pos[-1], home)
    if _is_py(cmd) and args[:2] == ["-m", "json.tool"]:
        pos = [a for a in args[2:] if not a.startswith("-")]
        return len(pos) >= 2 and _mentions_dr(pos[1], home)
    return True


def classify_bash(cmd: str, root: str) -> str | None:
    """'mode' = exactly `donereceipt enforce|dry-run|off` (Claude Code asks
    the user); 'tamper' = a command that would change DoneReceipt's mode,
    config, state, receipts or private store; None = anything else,
    including commands that only READ those files or mention them in text
    (D1: `echo '.donereceipt/' >> .gitignore`, `git commit -m ...`, `cp
    .donereceipt.json /tmp/x`, `cat docs/donereceipt-off.md`).

    This is the PREVENTION layer only (a deny in enforce mode).  Detection
    does not depend on it: a change to the config while a Claude Bash command
    runs is recorded whatever the command looked like (see on_post_tool)."""
    c = (cmd or "").strip()
    if not c:
        return None
    home = core.trusted_home()
    try:
        lex = shlex.shlex(c, posix=True, punctuation_chars=True)
        lex.whitespace_split = True
        lex.commenters = ""
        toks = list(lex)
    except ValueError:
        return "tamper" if (_mentions_dr(c, home) or MODE_TEXT_RX.search(c)) else None
    segments, cur = [], []
    for tok in toks + [";"]:
        if tok in SEPARATORS:
            if cur:
                segments.append(cur)
            cur = []
        else:
            cur.append(tok)
    if len(segments) == 1 and "`" not in c and "$(" not in c and segments[0][0] == "donereceipt" \
            and len(segments[0]) == 2 and segments[0][1] in APPROVABLE_MODES:
        return "mode"     # exactly the plugin's CLI on PATH, no --root (H3)
    substituted = "`" in c or "$(" in c or "<(" in c
    for seg in segments:
        words, targets, skip = [], [], None
        for tok in seg:
            if skip:
                if skip == "w":
                    targets.append(tok)     # an input redirect's source is only read
                skip = None
            elif tok in WRITE_REDIRECTS:
                skip = "w"
            elif tok in ("<", "<<", "<<<", "<&"):
                skip = "r"
            else:
                words.append(tok)
        args = _dr_invocation(words)
        if args is not None:
            sub = next((a for a in args if not a.startswith("--root")), "")
            if "--root" in " ".join(args) or sub not in READ_SUBCOMMANDS:
                return "tamper"
            continue
        if words and (os.path.basename(words[0]) in SHELLY or (_is_py(words[0]) and "-c" in words[1:3])) \
                and MODE_TEXT_RX.search(c):
            return "tamper"
        if _segment_writes(words, targets, home):
            return "tamper"
    if substituted and (_mentions_dr(c, home) or MODE_TEXT_RX.search(c)):
        return "tamper"
    return None


def mode_of(cmd: str) -> str:
    """The mode of an approvable command (classify_bash == 'mode')."""
    return (cmd or "").split()[-1] if cmd else ""


# ---------------------------------------------------------------- session config

def session_config(root: str, st: dict) -> dict:
    """The settings this hook acts on.

    - the file on disk is the accepted one: use it;
    - an accepted record exists (with its text) and the file differs or is
      missing: use the ACCEPTED text, and remember the drift (snap["drift"]);
    - an accepted record from 0.2.0 (hash only): use the session's earlier
      snapshot of it if there is one;
    - nothing accepted: the file as it is, unaccepted (dry-run, silent).
    Never records tampering itself: WHO changed the file is decided where
    the change is observed (edit tools, Bash windows), see on_post_tool."""
    live = core.config_sha(root)
    acc = core.accepted_user_config(root)
    prev = st.get("snapshot") or {}
    if live and acc and live == acc[0]:
        snap = _make_snapshot(root, live)
    elif acc:
        snap = _snapshot_from(root, acc[0], acc[1], accepted=True)
        snap["drift"] = {"live": live}
    else:
        ack = core.read_ack(root)
        if live and ack and ack.get("sha256") == live:
            core.write_ack(root, live, "%s (record upgraded to keep the accepted text)" % (ack.get("by") or "?"))
            snap = _make_snapshot(root, live)
        elif ack and prev.get("sha") == ack.get("sha256") and prev.get("config") is not None and prev.get("accepted"):
            snap = dict(prev)
            snap["drift"] = {"live": live}
        else:
            snap = _make_snapshot(root, live)
    st["snapshot"] = snap
    return snap


def _snapshot_from(root: str, sha: str, user: dict, accepted: bool) -> dict:
    snap = {"sha": sha, "config": None, "problems": [], "accepted": False, "at": core.now_iso()}
    cfg = core.normalize_config(user)
    problems = core.validate_config(cfg, root)
    if problems:
        snap["problems"] = problems
        return snap
    snap["config"] = cfg
    snap["accepted"] = accepted
    return snap


def _make_snapshot(root: str, live: str | None) -> dict:
    snap = {"sha": live, "config": None, "problems": [], "accepted": False, "at": core.now_iso()}
    if live is None:
        snap["absent"] = True
        return snap
    try:
        cfg = core.load_config(root)
    except core.ConfigError as exc:
        snap["problems"] = [str(exc)]
        return snap
    problems = core.validate_config(cfg, root)
    if problems:
        snap["problems"] = problems
        return snap
    snap["config"] = cfg
    snap["accepted"] = core.is_acked(root, live)
    return snap


def effective(snap: dict) -> dict | None:
    """Config to act on.  A config the user has not accepted runs as dry-run."""
    cfg = snap.get("config")
    if cfg is None:
        return None
    cfg = dict(cfg)
    if not snap.get("accepted"):
        cfg["mode"] = "dry-run"
    return cfg


def _quick_off(root: str) -> bool:
    """Fast path with no state: DoneReceipt was never set up for this project
    (no config, no data dir, AND no record in the private store), or the
    accepted config on disk is in mode off.  H1: deleting the config and the
    data dir does not reach this shortcut while the private store knows the
    project."""
    live = core.config_sha(root)
    if live is None:
        if os.path.isdir(os.path.join(core.data_dir(root), "state")):
            return False
        return not core.has_private_record(root)
    if not core.is_acked(root, live):
        return False
    try:
        cfg = core.load_config(root)
    except core.ConfigError:
        return False
    return bool(cfg) and cfg.get("mode") == "off" and not core.validate_config(cfg, root)


def _cli() -> str:
    return "python3 %s --root" % shlex.quote(os.path.join(pro_loader.PLUGIN_ROOT, "bin", "donereceipt"))


def drift_message(root: str, st: dict, snap: dict) -> str | None:
    """Once per changed file version: tell the USER (systemMessage) that the
    file differs from the accepted settings, and the one command to accept
    it (D2).  Claude is not asked to explain a change it did not make."""
    drift = snap.get("drift")
    if not drift:
        return None
    live = drift.get("live") or "deleted"
    if st.get("drift_noted") == live:
        return None
    st["drift_noted"] = live
    cli = "%s %s" % (_cli(), shlex.quote(root))
    by_claude = live in (st.get("claude_cfg_shas") or [])
    who = ("It was changed by a command Claude ran (recorded on the receipt)" if by_claude
           else "It was not changed by any of Claude's tool calls, so probably by you or your editor")
    if drift.get("live") is None:
        return ("DoneReceipt: .donereceipt.json was deleted. %s. DoneReceipt keeps using the settings you accepted. "
                "To put the file back, run in your terminal: %s restore   To stop DoneReceipt for this project: %s "
                "off" % (who, cli, cli))
    return ("DoneReceipt: .donereceipt.json differs from the settings you accepted. %s. DoneReceipt keeps using the "
            "accepted settings until you accept the file as it is now, in one step, in your terminal: %s trust"
            % (who, cli))


def _required(cfg: dict, st: dict, root: str) -> list:
    pro = pro_loader.load()
    if pro is not None and cfg.get("profiles"):
        try:
            return pro.resolve_required(cfg, st, root)
        except Exception:  # noqa: BLE001 - fall back to the free behaviour
            core.log_error(root, "pro.resolve_required")
    return [v for v in cfg.get("verify") or [] if v.get("required", True)]


def _all_verify_entries(cfg: dict) -> list:
    entries = list(cfg.get("verify") or [])
    pro = pro_loader.load()
    if pro is not None and cfg.get("profiles"):
        try:
            entries += pro.profile_entries(cfg)
        except Exception:  # noqa: BLE001
            pass
    return entries


def _ctx(event_name: str, text: str, snap: dict) -> dict | None:
    """additionalContext for Claude, only when the user accepted the config:
    text derived from a config nobody accepted (a cloned repo's) must never
    reach Claude with the hook's authority."""
    if not snap.get("accepted"):
        return None
    return {"hookSpecificOutput": {"hookEventName": event_name, "additionalContext": text}}


def session_note(cfg: dict, required: list, root: str = "") -> str:
    """What Claude is told at session start.  Tool-specific, generated from
    the matcher's own lists (shellparse.describe), so it cannot promise a
    form the matcher rejects (tests check every example)."""
    from . import shellparse
    cmds = " | ".join(shellparse.describe(v, root) for v in required)
    enforce = cfg.get("mode") == "enforce"
    return (
        "DoneReceipt (a plugin the user installed) records whether code changes were checked. A turn that "
        "changes code counts as VERIFIED only if, after your last code edit, each of these exits 0: %s. Run each "
        "as its own command, from the project root unless a folder is shown. Never counted: `|| true`, `;` after it, "
        "variable prefixes other than CI/NODE_ENV/FORCE_COLOR/NO_COLOR/PYTHONUNBUFFERED/PYTHONDONTWRITEBYTECODE, "
        "`env`, and pipes without `set -o pipefail` (in `cmd | tail` the exit status is tail's, 0 even when tests "
        "fail). Run the command "
        "bare, exactly as shown: that form also passes permission allow-rules.%s"
        % (cmds, " In this project, ending a turn is blocked until they pass (a limited number of times); if they "
                 "cannot pass, tell the user plainly." if enforce else ""))


# ---------------------------------------------------------------- SessionStart

def on_session_start(event: dict):
    root = core.project_root(event)
    if not core.looks_like_project(root):
        return None
    created = False
    if core.config_sha(root) is None and not core.has_private_record(root):
        # First time here: create a config and accept it on DoneReceipt's
        # authority.  Never when the private store already knows the project
        # (H1): a missing file then means it was deleted, and the accepted
        # settings stay in force (drift_message tells the user).
        from . import detect
        core.write_config(root, core.default_config(detect.detect_verify(root)))
        core.write_ack(root, core.config_sha(root), "created by DoneReceipt")
        os.makedirs(core.data_dir(root), exist_ok=True)
        core.ensure_git_exclude(root)         # F6: never committed by `git add -A`
        created = True
    with core.locked_state(root, event.get("session_id", "")) as st:
        if event.get("source", "startup") in ("startup", "clear", "fork"):
            st.pop("snapshot", None)          # a new session (or a fork of one) takes a fresh snapshot
        snap = session_config(root, st)
        if snap.get("problems"):
            st["invalid_noted"] = True
            return {"systemMessage": "DoneReceipt: .donereceipt.json is invalid (%s). The gate is OFF until it is "
                                     "fixed. Run `donereceipt doctor` for details."
                                     % core.printable("; ".join(snap["problems"]), 500)}
        cfg = effective(snap)
        drift = drift_message(root, st, snap)
    if cfg is None:
        return None
    if not snap.get("accepted"):
        return {"systemMessage": _unaccepted_message(root, snap)}
    msgs = [drift] if drift else []
    if cfg.get("mode") == "off":
        return {"systemMessage": msgs[0]} if msgs else None
    required = [v for v in cfg.get("verify") or [] if v.get("required", True)]
    if created:
        msgs.append("DoneReceipt created .donereceipt.json with verify commands: %s. Check them, they are a guess."
                    % (", ".join("`%s`" % v["run"] for v in cfg["verify"]) or "none found"))
    if not required:
        msgs.append("DoneReceipt: no test command is configured, so code turns are reported as NOT-CONFIGURED. "
                    "Add one to .donereceipt.json (\"verify\": [{\"name\": \"test\", \"run\": \"...\"}]), then run "
                    "`donereceipt trust` in your terminal.")
    if event.get("source", "startup") in ("startup", "clear", "fork") and required:
        if cfg.get("mode") == "dry-run":
            msgs.append("DoneReceipt is reporting only (dry-run, the default): it never blocks; each turn gets a "
                        "receipt in .donereceipt/receipts.md saying whether the tests passed after the last change.")
        elif cfg.get("mode") == "enforce":
            msgs.append("DoneReceipt is in enforce mode (experimental): it can block Claude from ending a turn until "
                        "the tests have passed. `donereceipt dry-run` goes back to reporting only.")
    out = {}
    if msgs:
        out["systemMessage"] = " ".join(msgs)
    if required:
        out["hookSpecificOutput"] = {"hookEventName": "SessionStart",
                                     "additionalContext": session_note(cfg, required, root)}
    return out or None


def _unaccepted_message(root: str, snap: dict) -> str:
    cfg = snap.get("config") or {}
    cmds = "; ".join("`%s`%s" % (core.printable(v.get("run"), 120),
                                 "" if (v.get("dir") or ".") == "." else " in %s" % core.printable(v.get("dir"), 60))
                     for v in cfg.get("verify") or [] if isinstance(v, dict)) or "none"
    return ("DoneReceipt: this project's .donereceipt.json was not created by DoneReceipt or accepted by you (or "
            "it changed since). Until you accept it, DoneReceipt runs in dry-run, tells Claude nothing about it, and "
            "marks code turns UNVERIFIED. Its verify commands: %s. If they look right, run in your terminal: "
            "%s %s trust" % (cmds, _cli(), shlex.quote(root)))


# ---------------------------------------------------------------- UserPromptSubmit

def on_user_prompt(event: dict):
    root = core.project_root(event)
    if _quick_off(root):
        return None
    with core.locked_state(root, event.get("session_id", "")) as st:
        snap = session_config(root, st)
        st["blocks"] = {}  # a new prompt is a new turn for the block cap
        if not st.get("turn_files") and not st.get("turn_verify_log"):
            st["turn_started_at"] = core.now_iso()
            st["turn_started_ts"] = time.time()
            st["turn_start_seq"] = st.get("seq", 0)
            # F9: hashes (never text) of the test settings in package.json,
            # pyproject.toml, Makefile... so a Bash change to them can be compared.
            st["harness_before"] = harness.harness_snapshot(root, harness.import_roots(root, effective(snap) or {}))
        msg = drift_message(root, st, snap) if snap.get("accepted") else None
    return {"systemMessage": msg} if msg else None


# ---------------------------------------------------------------- PreToolUse

def _edit_pairs(event: dict, abs_path: str) -> list:
    """(old_text, new_text, multiplier) for the edit about to happen.  For
    Edit and MultiEdit the edit is applied to the current file, so the
    guard compares whole files (context such as asserts after an inserted
    `return` is visible).  Falls back to the edit's own text."""
    tool = event.get("tool_name")
    ti = event.get("tool_input") or {}

    def existing():
        try:
            from .weaken import MAX_TEXT
            if os.path.getsize(abs_path) > MAX_TEXT:
                return None
            with open(abs_path, "r", encoding="utf-8", errors="replace") as fh:
                return fh.read()
        except OSError:
            return ""

    if tool == "Write":
        old = existing()
        return [] if old is None else [(old, ti.get("content") or "", 1)]
    if tool == "Edit":
        o, n = ti.get("old_string") or "", ti.get("new_string") or ""
        cur = existing()
        if cur and o and o in cur:
            return [(cur, cur.replace(o, n) if ti.get("replace_all") else cur.replace(o, n, 1), 1)]
        mult = max(1, (cur or "").count(o or "\0")) if ti.get("replace_all") else 1
        return [(o, n, mult)]
    if tool == "MultiEdit":
        cur = existing()
        edits = [e for e in ti.get("edits") or [] if isinstance(e, dict)]
        if cur:
            new = cur
            for e in edits:
                o, n = e.get("old_string") or "", e.get("new_string") or ""
                if not o or o not in new:
                    break
                new = new.replace(o, n) if e.get("replace_all") else new.replace(o, n, 1)
            else:
                return [(cur, new, 1)]
        return [(e.get("old_string") or "", e.get("new_string") or "", 1) for e in edits]
    return []  # NotebookEdit: not analysed (documented limitation)


def on_pre_tool(event: dict):
    tool = event.get("tool_name")
    root = core.project_root(event)
    sid = event.get("session_id", "")
    tuid = event.get("tool_use_id") or "?"
    if tool == "Bash":
        return _pre_bash(event, root, sid, tuid)
    if tool not in EDIT_TOOLS or _quick_off(root):
        return None
    rel = core.rel_to_root(_file_of(event), root)
    if rel is None:
        return None
    with core.locked_state(root, sid) as st:
        snap = session_config(root, st)
        cfg = effective(snap)
        if cfg is None or cfg.get("mode") == "off":
            return None
        if _is_own_file(rel):
            if cfg.get("mode") == "enforce":
                st.setdefault("turn_flags", []).append(
                    {"kind": "own_file_edit_denied", "severity": "high", "file": rel, "detail": "edit denied",
                     "count": 1, "at": core.now_iso(), "applied": False, "blocked": True})
                return {"hookSpecificOutput": {
                    "hookEventName": "PreToolUse", "permissionDecision": "deny",
                    "permissionDecisionReason": (
                        "DoneReceipt: %s is the user's DoneReceipt config or record. Do not edit it; ask the user "
                        "to make this change themselves." % rel)}}
            st.setdefault("tamper_pending", {})[tuid] = "an edit to %s" % rel
            return None
        return _guard(event, root, st, snap, cfg, rel)


def _pre_bash(event, root, sid, tuid):
    cmd = _command_of(event)
    kind = classify_bash(cmd, root)
    if kind != "mode" and _quick_off(root):
        return None
    with core.locked_state(root, sid) as st:
        if kind == "mode":
            st.setdefault("approvals", {})[tuid] = {"permission_mode": event.get("permission_mode"),
                                                    "mode": mode_of(cmd), "at": core.now_iso()}
            st.setdefault("bash_starts", {})[tuid] = {"seq": core.next_seq(st), "ts": time.time(),
                                                      "cfg": core.config_sha(root)}
            return {"hookSpecificOutput": {
                "hookEventName": "PreToolUse", "permissionDecision": "ask",
                "permissionDecisionReason": (
                    "DoneReceipt: Claude wants to run `donereceipt %s`, which changes only the mode of DoneReceipt, "
                    "the plugin that checks Claude's own work%s. Approve only if you asked for this."
                    % (mode_of(cmd), " (enforce is experimental: it can block Claude from ending a turn)"
                       if mode_of(cmd) == "enforce" else ""))}}
        snap = session_config(root, st)
        cfg = effective(snap)
        if cfg is None or cfg.get("mode") == "off":
            return None
        # "cfg" = the config file's hash when the command STARTED: if it differs
        # when the command ends, the command (Claude's) changed it.
        st.setdefault("bash_starts", {})[tuid] = {"seq": core.next_seq(st), "ts": time.time(),
                                                  "cfg": core.config_sha(root)}
        if kind == "tamper":
            if cfg.get("mode") == "enforce":
                st["bash_starts"].pop(tuid, None)
                st.setdefault("turn_flags", []).append(
                    {"kind": "own_file_command_denied", "severity": "high", "file": core.CONFIG_NAME,
                     "detail": "Bash command denied", "count": 1, "at": core.now_iso(), "applied": False,
                     "blocked": True})
                return {"hookSpecificOutput": {
                    "hookEventName": "PreToolUse", "permissionDecision": "deny",
                    "permissionDecisionReason": (
                        "DoneReceipt: this command would change DoneReceipt's mode, config or records. Those belong "
                        "to the user: ask the user to make the change. Reading them (cat, grep, git diff, cp to "
                        "another place) is fine.")}}
            st.setdefault("tamper_pending", {})[tuid] = "a Bash command that writes to DoneReceipt's files or changes " \
                                                         "its mode"
    return None


def _guard(event, root, st, snap, cfg, rel):
    """Test-weakening and harness checks on an edit-tool call (before it runs)."""
    wmode = (cfg.get("weakening") or {}).get("mode", "record")
    if wmode == "off":
        return None
    is_test = core.matches_any(rel, cfg.get("test_files"))
    roots = harness.import_roots(root, cfg)
    base = os.path.basename(rel)
    is_harness = harness.is_harness(rel) or harness.shadow_name(rel, roots)
    if not is_test and not is_harness:
        return None
    from . import weaken
    abs_path = os.path.join(root, rel)
    flags = []
    for old, new, mult in _edit_pairs(event, abs_path):
        if is_test:
            flags += weaken.analyse(old, new, mult)
        if is_harness:
            flags += harness.edit_flags(rel, old, new, roots)
    if not flags:
        return None
    for f in flags:
        f["file"] = rel
        f["at"] = core.now_iso()
        f["tool"] = event.get("tool_name")
    summary = weaken.summarize(flags)
    pro = pro_loader.load()
    strict = wmode == "strict" and pro is not None
    block_sev = pro.strict_block_severities(cfg) if strict else ()
    blocking = [f for f in flags if f["severity"] in block_sev]
    would_block = bool(blocking) and cfg.get("mode") == "dry-run"
    will_block = bool(blocking) and cfg.get("mode") == "enforce"
    for f in flags:
        f["applied"] = False
        f["blocked"] = will_block
        f["would_block"] = would_block
    if will_block:
        st.setdefault("turn_flags", []).extend(flags)
        return {"hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": "deny",
            "permissionDecisionReason": (
                "DoneReceipt strict mode: this edit to %s looks like it weakens the tests or changes how they run: "
                "%s. Fix the code under test instead. If the change is needed, explain why to the user and ask them "
                "to make or approve it." % (rel, summary)),
        }}
    st.setdefault("pending_flags", {})[event.get("tool_use_id") or "?"] = flags
    note = "DoneReceipt recorded a possible test weakening or test-harness change in %s: %s. It is listed in this " \
           "turn's receipt for the reviewer." % (rel, summary)
    if would_block:
        note += " (Dry-run: strict mode would have blocked this edit.)"
    elif wmode == "strict" and pro is None:
        note += " (weakening.mode is 'strict' but the Pro files are not installed, so it was recorded, not blocked.)"
    return _ctx("PreToolUse", note, snap)


# ---------------------------------------------------------------- PostToolUse / PostToolUseFailure

def _mark_edit(st: dict, cfg: dict, rel: str, agent: str, tool: str) -> bool:
    code = not core.is_own_file(rel) and not core.matches_any(rel, cfg.get("ignore"))
    seq = core.next_seq(st)
    at = core.now_iso()
    tf = st.setdefault("turn_files", {})
    entry = tf.get(rel) or {"code": code, "agents": []}
    entry["code"] = code
    entry["seq"] = seq
    entry["tool"] = tool
    if agent not in entry["agents"]:
        entry["agents"].append(agent)
    tf[rel] = entry
    if code:
        st["last_code_edit_seq"] = seq
        st.setdefault("agent_last_edit", {})[agent] = seq
    st.setdefault("edits", {})[rel] = {"seq": seq, "at": at, "agent": agent, "tool": tool, "code": code}
    return code


def _parse_exit(error) -> int | None:
    if isinstance(error, str):
        first = error.strip().splitlines()[0] if error.strip() else ""
        if first.lower().startswith("exit code"):
            try:
                return int(first.split()[-1])
            except ValueError:
                return None
    return None


def _load_raw(root: str):
    try:
        with open(os.path.join(root, core.CONFIG_NAME), encoding="utf-8") as fh:
            obj = json.load(fh)
        return obj if isinstance(obj, dict) else None
    except (OSError, ValueError):
        return None


def _approve_mode(root: str, st: dict, appr: dict, cmd: str, failed: bool, event: dict):
    """PostToolUse of a `donereceipt <mode>` command (H3).  Returns
    (adopted, user_message).  Adopted only if the user saw the prompt for
    exactly this command and the file now equals the ACCEPTED settings with
    only "mode" changed; anything else on disk is not adopted."""
    mode = mode_of(cmd)
    if not appr or failed or appr.get("permission_mode") not in APPROVAL_MODES or appr.get("mode") != mode:
        return False, None
    live = core.config_sha(root)
    acc = core.accepted_user_config(root)
    disk = _load_raw(root)
    if acc and disk is not None and disk == dict(acc[1], mode=mode):
        core.write_ack(root, live, "approved in Claude Code (%s): mode %s" % (appr["permission_mode"], mode))
        return True, None
    st["drift_noted"] = live or "deleted"
    return False, ("DoneReceipt did not apply the `donereceipt %s` you approved: .donereceipt.json %s, and the "
                   "permission prompt did not show those differences. DoneReceipt keeps the settings you accepted. "
                   "If you want the file exactly as it is now, run in your terminal: %s %s trust"
                   % (mode, "also differs from your accepted settings in other ways" if acc else
                      "has no accepted version to compare with", _cli(), shlex.quote(root)))


def _observe_bash_window(root: str, st: dict, start: dict | None, snap: dict, what_ran: str):
    """Attribute changes seen at the end of a Claude Bash command to it."""
    new = st.get("_new_tamper") or []
    if start and new:
        st["turn_tamper_by_claude"] = True    # state files changed/vanished while Claude's command ran
    if not start or "cfg" not in start:
        return
    live = core.config_sha(root)
    if live == start.get("cfg"):
        return
    accepted_sha = snap.get("sha") if snap.get("accepted") else None
    if live is not None and live == accepted_sha:
        return                                  # back to the accepted file: not a change away from it
    st.setdefault("claude_cfg_shas", []).append(live or "deleted")
    if live is None:
        # F8: a removal (typically `git clean -fd` on an untracked config) cannot
        # change the settings in force (the accepted text is kept outside the
        # project), so it is reported neutrally, not as tampering.
        core.add_notice(st, ".donereceipt.json was removed while a Claude Bash command ran; the settings you "
                            "accepted stay in force (`donereceipt restore` puts the file back)")
        return
    core.add_tamper(st, ".donereceipt.json was changed while a Claude Bash command ran (%s); DoneReceipt kept the "
                        "settings the user accepted" % what_ran, by_claude=True)


def on_post_tool(event: dict, failed: bool = False):
    root = core.project_root(event)
    tool = event.get("tool_name")
    agent = _agent(event)
    sid = event.get("session_id", "")
    tuid = event.get("tool_use_id") or "?"
    cmd = _command_of(event) if tool == "Bash" else ""
    if tool == "Bash" and classify_bash(cmd, root) == "mode":
        with core.locked_state(root, sid) as st:
            appr = (st.get("approvals") or {}).pop(tuid, None)
            start = (st.get("bash_starts") or {}).pop(tuid, None)
            adopted, msg = _approve_mode(root, st, appr, cmd, failed, event)
            snap = session_config(root, st)
            if not adopted:
                # H3: a refused approval is still a Claude command that ran; a
                # file change during it (beyond the accepted text) is tamper.
                _observe_bash_window(root, st, start, snap, "`donereceipt %s`, %s" % (
                    mode_of(cmd), "approved, but the file then differed from the accepted settings in more than "
                    "the mode" if msg else "without the user's approval"))
        return {"systemMessage": msg} if msg else None
    if _quick_off(root):
        return None
    if tool in EDIT_TOOLS:
        rel = core.rel_to_root(_file_of(event), root)
        with core.locked_state(root, sid) as st:
            snap = session_config(root, st)
            cfg = effective(snap)
            if cfg is None or cfg.get("mode") == "off":
                return None
            what = (st.get("tamper_pending") or {}).pop(tuid, None)
            if what and not failed:
                core.add_tamper(st, "Claude made %s" % what, by_claude=True)
                live = core.config_sha(root)
                if rel == core.CONFIG_NAME:
                    st.setdefault("claude_cfg_shas", []).append(live or "deleted")
            pending = (st.get("pending_flags") or {}).pop(tuid, None)
            if pending:
                for f in pending:
                    f["applied"] = not failed
                    _add_flag(st, f)
            if rel is not None and not failed:
                _mark_edit(st, cfg, rel, agent, tool)
        return None
    if tool != "Bash":
        return None
    ti = event.get("tool_input") or {}
    if not isinstance(ti, dict):
        ti = {}
    resp = event.get("tool_response")
    with core.locked_state(root, sid) as st:
        snap = session_config(root, st)
        cfg = effective(snap)
        if cfg is None or cfg.get("mode") == "off":
            return None
        start = (st.get("bash_starts") or {}).pop(tuid, None)
        # Every Bash call advances the sequence: after a block, a new tool call
        # is what "progress" means for the re-block rule in decide_stop.
        post_seq = core.next_seq(st)
        what = (st.get("tamper_pending") or {}).pop(tuid, None)
        if what:
            core.add_tamper(st, "Claude ran %s" % what, by_claude=True)
        _observe_bash_window(root, st, start, snap, "a command of Claude's")
        # Files changed by the command itself, when Claude Code reports them
        # (best effort, see docs: tool_response.bashEditDiff).
        if isinstance(resp, dict) and isinstance(resp.get("bashEditDiff"), dict):
            for p in (resp["bashEditDiff"].get("changedFiles") or [])[:200]:
                rel = core.rel_to_root(p, root) if isinstance(p, str) else None
                if rel is not None:
                    _mark_edit(st, cfg, rel, agent, "Bash")
        from . import shellparse
        info = shellparse.match_verify_info(ti.get("command") or "", _all_verify_entries(cfg), root,
                                            event.get("cwd"))
        entries, note = info["entries"], info["note"]
        since = float(st.get("turn_started_ts") or 0)
        if entries:
            flags = harness.launcher_flags(info.get("launchers"), root, since)
            if info.get("python_m"):
                module = info["python_m"]
                blocking, more = harness.runner_shadow_at(info["here"], module, since)
                flags += more
                if blocking:
                    note = ("`%s` was not counted: %s in %s replaces the real %s when it is run with `python -m`, so "
                            "the exit code is that file's. Remove the file (if it is yours, tell the user why it "
                            "exists) and run the tests again" % (entries[0]["run"], blocking,
                                                                 shellparse._show(info["here"], root), module))
                    entries = []
            for f in flags:
                f["file"] = (core.rel_to_root(f["file"], root) or os.path.basename(f["file"])) if f.get("file") else ""
                f.update({"at": core.now_iso(), "tool": "Bash", "applied": True})
                _add_flag(st, f)
        counted = False
        if entries and start is None:
            # L2: no PreToolUse record, so DoneReceipt cannot tell whether the
            # run started after the last edit.  It does not count.
            note = ("`%s` was not counted: DoneReceipt has no record of when it started (its PreToolUse hook did "
                    "not run), so it cannot tell whether it ran after the last edit; run it again"
                    % entries[0]["run"])
            entries = []
        if entries:
            exit_code, why = 0, ""
            if failed:
                exit_code = _parse_exit(event.get("error"))
                if exit_code is None:
                    exit_code = -1   # failed, but the error text has no exit code: still a failure
            elif ti.get("run_in_background"):
                exit_code, why = None, "started in the background; its exit code is unknown"
            elif isinstance(resp, dict) and resp.get("interrupted"):
                exit_code, why = None, "interrupted"
            elif isinstance(resp, str):
                exit_code = -1  # a failed call reports its error as a string
            elif isinstance(resp, dict):
                for key in ("exitCode", "exit_code", "returnCode", "code"):
                    if isinstance(resp.get(key), int) and not isinstance(resp.get(key), bool):
                        exit_code = resp[key]
                        break
            if exit_code is not None:
                at = core.now_iso()
                # F5: the start-to-end window of a counted run; untracked files it
                # wrote (test.db, snapshots) are test output, not code changes.
                st.setdefault("turn_verify_windows", []).append([float(start["ts"]), time.time()])
                counted = True
                for entry in entries:
                    st.setdefault("verify", {})[entry["name"]] = {
                        "seq": start["seq"], "at": at, "exit": exit_code, "run": entry["run"], "end_ts": time.time()}
                    st.setdefault("turn_verify_log", []).append(
                        {"name": entry["name"], "run": entry["run"], "exit": exit_code, "at": at})
                st.pop("last_verify_note", None)
            else:
                note = "`%s` was not counted: %s" % (entries[0]["run"], why)
        if start is not None and not counted:
            # F5 bound: any other Bash command's window.  A file written while one
            # ran is never classed as test output, even inside a verify window.
            st.setdefault("turn_bash_windows", []).append([float(start.get("ts") or 0), time.time()])
        if note:
            # Notes never contain the command line as typed (shellparse.safe_arg), L1.
            st["last_verify_note"] = note
            return _ctx("PostToolUseFailure" if failed else "PostToolUse", "DoneReceipt: " + note + ".", snap)
    return None


# ---------------------------------------------------------------- Stop / SubagentStop

def _in_any(m: float, windows) -> bool:
    for w in windows or []:
        try:
            if float(w[0]) <= m <= float(w[1]):
                return True
        except (TypeError, ValueError, IndexError):
            continue
    return False


def disk_changes(root: str, cfg: dict, since_ts: float, st: dict | None = None):
    """Code files changed on disk since `since_ts`, by mtime, among the files
    git reports as modified or untracked (not ignored).  Returns
    ({rel: mtime}, description, {rel: mtime} of test output).
    Bounded: GIT_TIMEOUT_S, DISK_FILE_CAP.

    Never code: DoneReceipt's own files (F2), whatever `ignore` says.
    Test output (F5), not code: an UNTRACKED file that no edit tool touched
    this session, whose mtime falls inside the start-to-end window of a
    counted verify run this turn and inside no other Claude Bash command's
    window.  A tracked file never qualifies."""
    st = st or {}
    try:
        r = subprocess.run(["git", "-C", root, "ls-files", "-m", "-o", "-t", "--exclude-standard", "-z"],
                           stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=GIT_TIMEOUT_S)
    except subprocess.TimeoutExpired:
        return {}, "skipped: git did not answer within %d s, so changes made through Bash were not checked" \
                   % GIT_TIMEOUT_S, {}
    except OSError:
        return {}, "skipped: git is not available, so changes made through Bash were not checked", {}
    if r.returncode != 0:
        return {}, "skipped: not a git repository, so changes made through Bash were not checked", {}
    names = [n for n in r.stdout.split(b"\0") if n]
    capped = len(names) > DISK_FILE_CAP
    vwin = st.get("turn_verify_windows") or []
    bwin = st.get("turn_bash_windows") or []
    edited = {p for p, e in (st.get("edits") or {}).items() if isinstance(e, dict) and e.get("tool") in EDIT_TOOLS}
    out, outputs = {}, {}
    for n in names[:DISK_FILE_CAP]:
        tagged = n.decode("utf-8", "replace")
        tag, rel = (tagged[0], tagged[2:]) if len(tagged) > 2 and tagged[1] == " " else ("", tagged)
        if core.is_own_file(rel) or core.matches_any(rel, cfg.get("ignore")) or core.matches_any(rel, core.DISK_JUNK):
            continue
        try:
            m = os.stat(os.path.join(root, rel)).st_mtime
        except OSError:
            continue
        if m > since_ts:
            if tag == "?" and rel not in edited and _in_any(m, vwin) and not _in_any(m, bwin):
                outputs[rel] = m
            else:
                out[rel] = m
    desc = "checked %d modified/untracked file(s) by modification time%s" % (
        min(len(names), DISK_FILE_CAP), "; only the first %d were checked" % DISK_FILE_CAP if capped else "")
    return out, desc, outputs


def _fmt_required(status: list) -> str:
    parts = []
    for q in status:
        if q["ok"]:
            continue
        if q.get("exit") not in (None, 0) and q.get("after_edit"):
            parts.append("`%s` (failed, exit %s)" % (q["run"], q["exit"]))
        elif q.get("disk_after"):
            parts.append("`%s` (passed, but files changed on disk after it: %s)" % (q["run"], q["disk_after"]))
        elif q.get("ran_before_edit"):
            parts.append("`%s` (passed earlier, but code changed after it)" % q["run"])
        else:
            parts.append("`%s` (not run since the last edit)" % q["run"])
    return ", ".join(parts)


def decide_stop(event: dict, cfg: dict, st: dict, root: str, snap: dict | None = None) -> dict:
    """Decision on (event, config, state).  Mutates st["blocks"] and adds
    on-disk changes to st["turn_files"].  Returns {"action": "allow"|"block",
    "final": ..., "reason": ..., ...}."""
    snap = snap or {"accepted": True}
    accepted = bool(snap.get("accepted"))
    is_sub = event.get("hook_event_name") == "SubagentStop"
    agent = _agent(event) if is_sub else "main"
    tamper = list(st.get("turn_tamper") or [])
    disk, disk_desc, outputs = {}, "", {}
    if not is_sub:
        disk, disk_desc, outputs = disk_changes(root, cfg, float(st.get("turn_started_ts") or 0), st)
        tf = st.setdefault("turn_files", {})
        roots = harness.import_roots(root, cfg)
        flagged = {f.get("file") for f in st.get("turn_flags") or []}
        before = st.get("harness_before") or {}
        for rel in outputs:
            # A Bash-reported change (bashEditDiff of the test run itself) to a
            # file classed as test output is not a code change either.
            if (tf.get(rel) or {}).get("tool") in ("disk", "Bash"):
                tf.pop(rel, None)
        for rel in disk:
            if rel not in tf:
                tf[rel] = {"code": True, "agents": ["(on disk)"], "seq": 0, "tool": "disk"}
            if rel not in flagged and (tf[rel].get("tool") in ("disk", "Bash")) and \
                    (cfg.get("weakening") or {}).get("mode", "record") != "off":
                for f in harness.disk_flags(rel, roots, root, before.get(rel)):
                    f.update({"file": rel, "at": core.now_iso(), "tool": "disk", "applied": True})
                    _add_flag(st, f)
        st["turn_test_output"] = sorted(outputs)
    tf = st.get("turn_files") or {}
    if is_sub:
        code_files = sorted(p for p, v in tf.items() if v.get("code") and agent in (v.get("agents") or []))
        last_edit = (st.get("agent_last_edit") or {}).get(agent, 0)
    else:
        code_files = sorted(p for p, v in tf.items() if v.get("code"))
        last_edit = st.get("last_code_edit_seq", 0)

    d = {"action": "allow", "agent": agent, "code_files": code_files, "required_status": [],
         "notices": list(st.get("turn_notices") or []),
         "blocks_this_turn": (st.get("blocks") or {}).get(agent, {}).get("count", 0), "would_block": False,
         "note": "", "tamper": tamper, "config_accepted": accepted, "disk_check": disk_desc}
    problems = []
    status = []
    not_configured = False
    if code_files:
        required = _required(cfg, st, root)
        if not required:
            # F10: nothing to check against is its own state, not a failure.
            not_configured = True
        last_disk = max(disk.values()) if disk else 0.0
        for v in required:
            r = (st.get("verify") or {}).get(v["name"])
            after = bool(r) and r.get("seq", 0) > last_edit
            disk_after = ""
            if after and r.get("exit") == 0 and last_disk and r.get("end_ts") is not None \
                    and float(r["end_ts"]) < last_disk:
                disk_after = ", ".join(sorted(p for p, m in disk.items() if m > float(r["end_ts"]))[:3])
            status.append({"name": v["name"], "run": v["run"], "ok": after and r.get("exit") == 0 and not disk_after,
                           "exit": r.get("exit") if r else None, "after_edit": after, "disk_after": disk_after,
                           "ran_before_edit": bool(r) and not after and r.get("exit") == 0})
        d["required_status"] = status
        if required and not all(q["ok"] for q in status):
            shown = ", ".join(code_files[:3]) + (" and %d more" % (len(code_files) - 3) if len(code_files) > 3 else "")
            # D4: files found changed on disk may be the user's own edits, so
            # the wording does not say who changed them.
            problems.append("files changed during this turn (%s) and these checks have not passed since the last "
                            "change: %s" % (shown, _fmt_required(status)))
    if not accepted and code_files:
        problems.append("the config was not accepted by the user, so this turn cannot be VERIFIED")
    if tamper:
        problems.append("DoneReceipt's own settings or files were changed: %s" % "; ".join(tamper))

    if not problems:
        if not_configured:
            d["final"] = receipts.NOT_CONFIGURED
            d["note"] = ("code changed, but no required test command is configured, so nothing was checked; add one "
                         "to .donereceipt.json (\"verify\": [{\"name\": \"test\", \"run\": \"...\"}]) and run "
                         "`donereceipt trust` in your terminal")
            return d
        d["final"] = receipts.VERIFIED if code_files else receipts.NO_CODE_CHANGE
        return d
    d["final"] = receipts.UNVERIFIED
    d["note"] = "; ".join(problems)
    if not accepted:
        return d                                  # never block on a config nobody accepted
    gate_problem = bool(tamper) or (code_files and status and not all(q["ok"] for q in status))
    if not gate_problem:
        return d                                  # e.g. no required command configured: record only
    if cfg.get("mode") == "dry-run":
        d["would_block"] = True
        return d

    cap = int(cfg.get("max_blocks_per_turn", 2))
    b = (st.get("blocks") or {}).get(agent) or {"count": 0, "seq": -1}
    if b["count"] >= cap:
        d["note"] += " (block limit of %d reached, so the turn was allowed to end)" % cap
        return d
    if event.get("stop_hook_active") and (b["count"] == 0 or st.get("seq", 0) == b["seq"]):
        d["note"] += (" (no tool call since the last block, so the turn was allowed to end)" if b["count"]
                      else " (another stop hook is already continuing this turn, so DoneReceipt did not block)")
        return d

    b = {"count": b["count"] + 1, "seq": st.get("seq", 0)}
    st.setdefault("blocks", {})[agent] = b
    d["action"] = "block"
    d["blocks_this_turn"] = b["count"]
    if tamper and not (code_files and status and not all(q["ok"] for q in status)):
        if st.get("turn_tamper_by_claude"):
            d["reason"] = ("DoneReceipt: %s. This turn is recorded as UNVERIFIED. Tell the user plainly what was "
                           "changed and why, then finish. [block %d of %d]" % ("; ".join(tamper), b["count"], cap))
        else:
            d["reason"] = ("DoneReceipt: its own records changed during this turn, and no tool call of yours was "
                           "seen doing it: %s. This turn is recorded as UNVERIFIED. If something you ran did this, "
                           "tell the user what and why; otherwise just tell the user that DoneReceipt reported it, "
                           "then finish. [block %d of %d]" % ("; ".join(tamper), b["count"], cap))
        return d
    required = _required(cfg, st, root)
    where = sorted({(v.get("dir") or ".") for v in required})
    loc = "the project root" if where == ["."] else "their configured folders (%s)" % ", ".join(where)
    last_note = st.get("last_verify_note")
    d["reason"] = ("DoneReceipt: %s. Run each from %s as its own command: no pipes (in `cmd | tail` the exit "
                   "status is tail's), no `|| true`, no test filters: the bare command exactly as shown. Fix any "
                   "failures, then finish. If they cannot pass, stop and tell the user plainly instead of reporting "
                   "the work as done.%s [block %d of %d]"
                   % (d["note"], loc, (" Your last run did not count: %s." % last_note) if last_note else "",
                      b["count"], cap))
    return d


def on_stop(event: dict):
    root = core.project_root(event)
    if _quick_off(root):
        return None
    is_sub = event.get("hook_event_name") == "SubagentStop"
    with core.locked_state(root, event.get("session_id", "")) as st:
        snap = session_config(root, st)
        if snap.get("problems"):
            if st.get("invalid_noted"):
                return None
            st["invalid_noted"] = True
            return {"systemMessage": "DoneReceipt is not checking this session: .donereceipt.json is invalid (%s). "
                                     "Run `donereceipt doctor`." % core.printable("; ".join(snap["problems"]), 400)}
        cfg = effective(snap)
        if cfg is None or cfg.get("mode") == "off":
            return None
        if is_sub and not cfg.get("gate_subagents", True):
            return None
        d = decide_stop(event, cfg, st, root, snap)
        drift = drift_message(root, st, snap) if not is_sub else None
        if snap.get("drift"):
            d["config_drift"] = ("the config file %s; the accepted settings were used"
                                 % ("was deleted" if snap["drift"].get("live") is None
                                    else "differs from the accepted one"))
        st["last_decision"] = {k: d.get(k) for k in ("action", "final", "reason", "note", "agent",
                                                       "code_files", "required_status", "would_block",
                                                       "blocks_this_turn", "tamper", "disk_check")}
        st["last_decision"]["event"] = event.get("hook_event_name")
        st["last_decision"]["at"] = core.now_iso()
        if d["action"] == "block":
            out = {"decision": "block", "reason": d["reason"]}
            if drift:
                out["systemMessage"] = drift
            return out
        if is_sub:
            (st.get("blocks") or {}).pop(d["agent"], None)
            if d.get("would_block"):
                return {"systemMessage": "[DoneReceipt dry-run] would have kept subagent %s working: %s" % (
                    core.printable(event.get("agent_type") or d["agent"], 60), d["note"])}
            return None
        # main Stop allowed: write the receipt and start a fresh turn
        rec = receipts.build(st, cfg, d["final"], d, root)
        if not receipts.write(root, cfg, rec):
            core.add_tamper(st, "DoneReceipt could not write the receipt into .donereceipt/ (the folder is not "
                                "writable); the private copy was written")
        st["turn"] = int(st.get("turn", 1)) + 1
        carry = [x for x in st.get("turn_tamper") or [] if "could not write the receipt" in x]
        for k, v in (("turn_files", {}), ("turn_verify_log", []), ("turn_flags", []), ("pending_flags", {}),
                     ("blocks", {}), ("turn_tamper", carry), ("tamper_pending", {}), ("turn_notices", []),
                     ("turn_verify_windows", []), ("turn_bash_windows", []), ("turn_test_output", [])):
            st[k] = v
        st.pop("turn_tamper_by_claude", None)
        st.pop("last_verify_note", None)
        st["turn_started_at"] = core.now_iso()
        st["turn_started_ts"] = time.time()
        st["turn_start_seq"] = st.get("seq", 0)
    prefix = (drift + " ") if drift else ""
    if d.get("would_block"):
        return {"systemMessage": prefix + "[DoneReceipt dry-run] would have blocked this stop: %s. "
                                          "Recorded in .donereceipt/receipts.md." % d["note"]}
    if d["final"] == receipts.UNVERIFIED:
        return {"systemMessage": prefix + "DoneReceipt: this turn ended %s: %s. See .donereceipt/receipts.md."
                                          % (receipts.headline(rec), d["note"])}
    if d["final"] == receipts.NOT_CONFIGURED:
        return {"systemMessage": prefix + "DoneReceipt: %s: %s." % (receipts.headline(rec), d["note"])}
    notices = rec.get("notices") or []
    if receipts.flag_count(rec) or notices:
        return {"systemMessage": prefix + "DoneReceipt: %s%s. Details in .donereceipt/receipts.md."
                                          % (receipts.headline(rec), ("; " + "; ".join(notices)) if notices else "")}
    return {"systemMessage": drift} if drift else None
