"""Receipts: one record per finished turn, in Markdown (for people) and
JSONL (for tools).  A receipt holds file paths, configured verify command
names and their exit codes and times, test-weakening flags and the final
state.  It never holds file contents, command output or environment.

Each receipt is written twice: to `.donereceipt/` in the project (for
people and tools) and to the private store (core.trusted_home()), so an
edit to the project copy can be detected (Pro `export-pr` checks this)."""
from __future__ import annotations

import json
import os

from . import core

VERIFIED = "VERIFIED"
UNVERIFIED = "UNVERIFIED"
NO_CODE_CHANGE = "NO-CODE-CHANGE"
# F10: code changed, but no required test command is configured, so there
# was nothing to check against.  Not a failure of Claude's, and not VERIFIED.
NOT_CONFIGURED = "NOT-CONFIGURED"


def flag_count(r: dict) -> int:
    """Flags shown in the header: every weakening/harness flag except the
    'low' ones, which are information only (F9)."""
    return sum(1 for f in r.get("weakening_flags") or [] if f.get("severity") != "low")


def headline(r: dict) -> str:
    """'VERIFIED' / 'VERIFIED, 2 flags' (7)."""
    n = flag_count(r)
    return r["state"] + (", %d flag%s" % (n, "" if n == 1 else "s") if n else "")


def build(state: dict, cfg: dict, final: str, decision: dict, root: str) -> dict:
    turn_files = state.get("turn_files") or {}
    code = sorted(p for p, v in turn_files.items() if v.get("code"))
    other = sorted(p for p, v in turn_files.items() if not v.get("code"))
    stats = {}
    for p in code:
        try:
            st = os.stat(os.path.join(root, p))
            stats[p] = {"size": st.st_size, "mtime_ns": st.st_mtime_ns}
        except OSError:
            stats[p] = {"deleted": True}
    return {
        "receipt_version": 3,
        "product": core.PRODUCT,
        "session": (state.get("session_id") or "")[:8],
        "turn": state.get("turn"),
        "started_at": state.get("turn_started_at"),
        "finished_at": core.now_iso(),
        "mode": cfg.get("mode"),
        "config_accepted": bool(decision.get("config_accepted", True)),
        "state": final,
        "changed_code_files": code,
        "changed_other_files": other,
        "file_stats": stats,
        "verify_runs": list(state.get("turn_verify_log") or []),
        "required": decision.get("required_status", []),
        "weakening_flags": [f for f in (state.get("turn_flags") or [])],
        "stop_blocks": decision.get("blocks_this_turn", 0),
        "would_have_blocked": bool(decision.get("would_block")),
        "note": decision.get("note", ""),
        "tamper": list(decision.get("tamper") or []),
        "notices": list(decision.get("notices") or []),
        "test_output_files": list(state.get("turn_test_output") or []),
        "disk_check": decision.get("disk_check", ""),
        "config_drift": decision.get("config_drift", ""),
    }


def _md(r: dict) -> str:
    lines = ["## %s  turn %s  %s" % (headline(r), r["turn"], r["finished_at"]), ""]
    lines.append("- session `%s`, mode `%s`%s" % (r["session"], r["mode"], "" if r.get("config_accepted", True)
                                                 else " (config not accepted by the user, so dry-run)"))
    for t in r.get("tamper") or []:
        lines.append("- **DoneReceipt's own settings or files were changed during the turn:** %s" % t)
    if r["changed_code_files"]:
        shown = r["changed_code_files"][:20]
        more = len(r["changed_code_files"]) - len(shown)
        lines.append("- code files changed (%d): %s%s" % (
            len(r["changed_code_files"]), ", ".join("`%s`" % p for p in shown),
            " and %d more" % more if more > 0 else ""))
    else:
        lines.append("- code files changed: none")
    for n in r.get("notices") or []:
        lines.append("- notice: %s" % n)
    if r.get("test_output_files"):
        out = r["test_output_files"]
        lines.append("- written during a test run, not counted as code (untracked, never edited by Claude's edit "
                     "tools): %s%s" % (", ".join("`%s`" % p for p in out[:10]),
                                       " and %d more" % (len(out) - 10) if len(out) > 10 else ""))
    if r["changed_other_files"]:
        lines.append("- other files changed (not gated): %s" % ", ".join("`%s`" % p for p in r["changed_other_files"][:10]))
    if r["verify_runs"]:
        lines.append("- verify runs this turn:")
        for v in r["verify_runs"]:
            lines.append("  - `%s` (`%s`) exit %s at %s" % (v["name"], v["run"], v["exit"], v["at"]))
    else:
        lines.append("- verify runs this turn: none")
    if r["required"]:
        lines.append("- required after the last code edit: " + ", ".join(
            "%s %s" % (q["name"], "passed" if q["ok"] else ("FAILED (exit %s)" % q["exit"] if q.get("exit") not in (None, 0) else "not run"))
            for q in r["required"]))
    if r["weakening_flags"]:
        lines.append("- test-weakening flags:")
        for f in r["weakening_flags"]:
            lines.append("  - `%s` %s: %s (%s)%s" % (f.get("file"), f.get("kind"), f.get("detail"),
                                                    "low, for information" if f.get("severity") == "low"
                                                    else f.get("severity"),
                                                    "" if f.get("applied", True) else " [edit not applied]"))
    else:
        lines.append("- test-weakening flags: none")
    if r["stop_blocks"]:
        lines.append("- stop blocked %d time(s) this turn" % r["stop_blocks"])
    if r["would_have_blocked"]:
        lines.append("- dry-run: would have blocked this stop")
    if r.get("config_drift"):
        lines.append("- config: %s" % r["config_drift"])
    if r.get("disk_check"):
        lines.append("- on-disk check: %s" % r["disk_check"])
    if r["note"]:
        lines.append("- note: %s" % r["note"])
    lines.append("")
    return "\n".join(lines) + "\n"


def private_path(root: str) -> str:
    return os.path.join(core.trusted_project_dir(root), "receipts.jsonl")


def write(root: str, cfg: dict, receipt: dict) -> bool:
    """Write the receipt.  Never raises (H2): the private copy first, then
    the project copies; returns False if the project copies could not be
    written (the caller records that as tampering)."""
    rc = cfg.get("receipts") or {}
    try:  # private copy first; if the store is not writable, the project copy still gets written
        core.append_private(private_path(root), json.dumps(receipt, sort_keys=True) + "\n")
    except OSError:
        pass
    try:
        _write_project(root, rc, receipt)
        return True
    except OSError:
        return False


def _write_project(root: str, rc: dict, receipt: dict) -> None:
    ddir = core.data_dir(root)
    os.makedirs(ddir, exist_ok=True)
    if rc.get("jsonl", True):
        with open(os.path.join(ddir, "receipts.jsonl"), "a", encoding="utf-8") as fh:
            fh.write(json.dumps(receipt, sort_keys=True) + "\n")
    if rc.get("markdown", True):
        path = os.path.join(ddir, "receipts.md")
        new = not os.path.exists(path)
        with open(path, "a", encoding="utf-8") as fh:
            if new:
                fh.write("# DoneReceipt receipts\n\nOne entry per finished turn. "
                         "Command names and exit codes only; no output, no file contents.\n\n")
            fh.write(_md(receipt))


def read_all(root: str, private: bool = False) -> list:
    """Receipts from the project copy, or from the private copy."""
    out = []
    path = private_path(root) if private else os.path.join(core.data_dir(root), "receipts.jsonl")
    try:
        with open(path, "r", encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if line:
                    try:
                        out.append(json.loads(line))
                    except ValueError:
                        continue
    except OSError:
        pass
    return out


def render_md(receipt: dict) -> str:
    return _md(receipt)
