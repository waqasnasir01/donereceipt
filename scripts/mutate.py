#!/usr/bin/env python3
"""Mutation check for DoneReceipt's test suite.

Each mutant breaks one guarantee on purpose (one exact text replacement in a
copy of the project) and runs the test suite.  A mutant is CAUGHT when the
suite fails.  CONTROL_noop must SURVIVE (it changes nothing), CONTROL_break
must be caught; if either control misbehaves, the run is not trustworthy.

Groups:
  ORIG-*   the 10 mutants of the first build, reconstructed from the build
           notes (the original script was not saved; the categories were:
           never block, ignore stop_hook_active, no block cap, docs counted
           as code, pipes accepted, no fail-open, ...)
  SURV-*   the two mutants that survived the first suite (security review)
  REV-*    the reviewer's own mutants M2, M3, M5, ported to the new code
  F*       one revert per review finding: the fix undone, so the suite
           must show the finding again
  BENCH-*  the matcher fixes from the benchmark
  H*/M*/D*/L*  fix pass 2: one revert per finding of review round 2
  V3-*     fix pass 3: one revert per item of review round 3
Mutants whose file is not in the tree are reported as skipped. Lines between
PRO-MUTANTS markers are removed by scripts/make-public-tree.sh.

Usage:  python3 scripts/mutate.py [-j N] [name-substring ...]
Exit 0 only if every mutant except CONTROL_noop is caught and
CONTROL_noop survives.
"""
import argparse
import concurrent.futures as cf
import os
import shutil
import subprocess
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
L = "plugins/done-receipt/lib/donereceipt/"
H = "plugins/done-receipt/lib/hook.py"

M = [
    ("CONTROL_noop", L + "gate.py", "EDIT_TOOLS = (", "EDIT_TOOLS = ("),
    ("CONTROL_break", L + "shellparse.py", "            if ok:\n                return entry, \"\"",
     "            if ok:\n                return None, \"\""),

    # ---- the first build's 10 (reconstructed)
    ("ORIG-01_never_block", L + "gate.py", '    d["action"] = "block"', '    d["action"] = "allow"'),
    ("ORIG-02_ignore_stop_hook_active", L + "gate.py", 'if event.get("stop_hook_active") and (',
     'if False and ('),
    ("ORIG-03_no_block_cap", L + "gate.py", '    if b["count"] >= cap:', '    if False:'),
    ("ORIG-04_ignored_files_count_as_code", L + "gate.py",
     '    code = not core.is_own_file(rel) and not core.matches_any(rel, cfg.get("ignore"))',
     '    code = not core.is_own_file(rel)'),
    ("ORIG-05_pipes_accepted", L + "shellparse.py", "            if not pipefail:", "            if False:"),
    ("ORIG-06_no_fail_open", H, "    except BaseException:  # noqa: BLE001 - fail open, always",
     "    except ZeroDivisionError:  # mutant"),
    ("ORIG-07_verify_before_edit_counts", L + "gate.py",
     '            after = bool(r) and r.get("seq", 0) > last_edit', '            after = bool(r)'),
    ("ORIG-08_failed_exit_code_counts", L + "gate.py",
     '                exit_code = _parse_exit(event.get("error"))\n                if exit_code is None:',
     '                exit_code = 0\n                if exit_code is None:'),
    ("ORIG-09_dry_run_blocks", L + "gate.py", '    if cfg.get("mode") == "dry-run":\n        d["would_block"] = True',
     '    if False:\n        d["would_block"] = True'),
    ("ORIG-10_weakening_never_flagged", L + "weaken.py", "    if old == new or len(old) > MAX_TEXT",
     "    if True or len(old) > MAX_TEXT"),

    # ---- survivors of the first suite
    ("SURV-1_failed_unknown_exit_counts_as_pass", L + "gate.py",
     "                if exit_code is None:\n                    exit_code = -1",
     "                if exit_code is None:\n                    exit_code = 0"),
    ("SURV-2_userprompt_no_block_reset", L + "gate.py", '        st["blocks"] = {}  # a new prompt',
     '        pass  # a new prompt'),

    # ---- reviewer's mutants, ported
    ("REV-M2_npm_args_after_dashdash_unchecked", L + "shellparse.py",
     "            if self.user_ok(r) or (runner and _runner_flag_ok(runner, r)):\n                continue",
     "            if True:\n                continue"),
    ("REV-M2b_pytest_args_after_dashdash_unchecked", L + "shellparse.py",
     "            nxt = x[i + 1] if i + 1 < len(x) else None\n            if self.user_ok(t) or t in PYTEST_FLAGS",
     "            nxt = x[i + 1] if i + 1 < len(x) else None\n            if t == \"--\":\n"
     "                return True, \"\"\n            if self.user_ok(t) or t in PYTEST_FLAGS"),
    ("REV-M3_drop_subagent_scope", L + "gate.py",
     'if v.get("code") and agent in (v.get("agents") or []))', 'if v.get("code"))'),
    ("REV-M5_flags_marked_applied_on_failure", L + "gate.py", 'f["applied"] = not failed', 'f["applied"] = True'),

    # ---- one revert per finding
    ("F1a_unaccepted_config_change_adopted", L + "gate.py",
     "        snap = _snapshot_from(root, acc[0], acc[1], accepted=True)",
     "        snap = dict(_make_snapshot(root, live), accepted=True)"),
    ("F1b_own_file_edits_not_denied", L + "gate.py", "        if _is_own_file(rel):", "        if False:"),
    ("F1c_bash_mode_and_tamper_not_classified", L + "gate.py",
     "    kind = classify_bash(cmd, root)\n    if kind != \"mode\"",
     "    kind = None\n    if kind != \"mode\""),
    ("F1d_state_mirror_edit_not_detected", L + "core.py",
     '            elif sha256_bytes(mirror_bytes) != state["mirror_sha"]:', '            elif False:'),
    ("F1e_cli_trusts_without_terminal", L + "cli.py",
     "        return sys.stdin.isatty() and sys.stdout.isatty()", "        return True"),
    ("F1f_tamper_not_unverified", L + "gate.py",
     "    if tamper:\n        problems.append(", "    if False:\n        problems.append("),
    ("F2a_any_env_prefix_accepted", L + "shellparse.py", "            if m.group(1) not in ALLOWED_ENV:",
     "            if False:"),
    ("F2b_prefix_commands_accepted", L + "shellparse.py",
     "            problem = (\"`%s` before the command is not accepted (it can change the environment or the program \"\n"
     "                       \"that runs)\" % tok)",
     "            pass"),
    ("F2c_pytest_unknown_flags_accepted", L + "shellparse.py",
     "            else:\n                return False, self.flag_reason(t)\n        return True, \"\"\n\n"
     "    def _unittest(self):",
     "            else:\n                i += 1\n        return True, \"\"\n\n    def _unittest(self):"),
    ("F2d_other_commands_in_and_chain", L + "shellparse.py", "    if matched and other:", "    if False:"),
    ("F2e_cd_outside_project", L + "shellparse.py", "            if not _inside(here, root):",
     "            if False:"),
    ("F4_disk_changes_ignored", L + "gate.py", "        if m > since_ts:", "        if False:"),
    ("F5a_unaccepted_text_reaches_claude", L + "gate.py",
     "    if not snap.get(\"accepted\"):\n        return None\n    return {\"hookSpecificOutput\"",
     "    if False:\n        return None\n    return {\"hookSpecificOutput\""),
    ("F5b_unaccepted_config_enforced", L + "gate.py",
     "    if not snap.get(\"accepted\"):\n        cfg[\"mode\"] = \"dry-run\"",
     "    if False:\n        cfg[\"mode\"] = \"dry-run\""),
    ("F5c_dir_outside_root_valid", L + "core.py",
     "    return full == root or _inside(full, root) is not None", "    return True"),
    ("F6a_trivial_assert_not_flagged", L + "weaken.py",
     '    delta_flags("trivial_assertion", TRIVIAL_PATTERNS, HIGH)', "    pass"),
    ("F6b_xfail_not_flagged", L + "weaken.py", '    delta_flags("xfail_added", XFAIL_PATTERNS, HIGH)',
     "    pass"),
    ("F7_seq_at_end_not_start", L + "gate.py", '"seq": start["seq"], "at": at', '"seq": post_seq, "at": at'),
    ("F8_no_region_trim_for_large_text", L + "weaken.py", "    if len(old) + len(new) > LARGE:",
     "    if False:"),
    ("F9_invalid_config_silent", L + "gate.py",
     '        if snap.get("problems"):\n            if st.get("invalid_noted"):',
     '        if False:\n            if st.get("invalid_noted"):'),
    ("F10_symlink_resolution_dropped", L + "core.py",
     "        return _inside(os.path.realpath(p), root)", "        return None"),

    # ---- benchmark matcher fixes
    ("BENCH-1_any_pipe_consumer_accepted", L + "shellparse.py",
     "            bad = _consumer_problem(consumers)", "            bad = \"\""),
    ("BENCH-2_any_dir_argument_accepted", L + "shellparse.py",
     "        return any(full == _real(self.root, td)", "        return True or any(full == _real(self.root, td)"),
    ("BENCH-3_discover_pattern_unchecked", L + "shellparse.py",
     "                if positional == 2 and not self._same_selection(start, t, x):", "                if False:"),

    # ---- fix pass 2: one revert per finding (tests/test_fixv2.py)
    ("H1a_quick_off_ignores_private_record", L + "gate.py", "        return not core.has_private_record(root)",
     "        return True"),
    ("H1b_session_start_recreates_and_accepts", L + "gate.py",
     "    if core.config_sha(root) is None and not core.has_private_record(root):",
     "    if core.config_sha(root) is None:"),
    ("H2_unwritable_mirror_raises_fail_open", L + "core.py",
     "        except OSError:\n            if private_ok and had_mirror:",
     "        except OSError:\n            raise\n            if private_ok and had_mirror:"),
    ("H3a_approval_adopts_whatever_is_on_disk", L + "gate.py",
     "    if acc and disk is not None and disk == dict(acc[1], mode=mode):", "    if True:"),
    ("H3b_root_flag_approvable", L + "gate.py",
     "            and len(segments[0]) == 2 and segments[0][1] in APPROVABLE_MODES:",
     "            and segments[0][-1] in APPROVABLE_MODES:"),
    ("H3d_cli_mode_command_adopts_other_changes", L + "cli.py",
     "    if acc is not None and dict(raw, mode=None) != dict(acc[1], mode=None):",
     "    if False:"),
    ("H3c_refused_approval_not_attributed", L + "gate.py",
     "            if not adopted:\n                # H3", "            if not adopted and msg is None:\n                # H3"),
    ("Ma1_shadowed_runner_counted", L + "gate.py", "                if blocking:\n                    note = (",
     "                if False:\n                    note = ("),
    ("Ma2_harness_edits_not_checked", L + "gate.py", "    if not is_test and not is_harness:",
     "    is_harness = False\n    if not is_test and not is_harness:"),
    ("Ma3_harness_changed_on_disk_not_flagged", L + "gate.py",
     "                for f in harness.disk_flags(rel, roots, root, before.get(rel)):", "                for f in []:"),
    ("Ma4_launcher_change_not_flagged", L + "gate.py",
     '            flags = harness.launcher_flags(info.get("launchers"), root, since)', "            flags = []"),
    ("Mb1_venv_launchers_not_accepted", L + "shellparse.py", "    m = VENV_RX.fullmatch(h[0])\n    if m:",
     "    m = None\n    if m:"),
    ("Mb2_pytest_cov_not_accepted", L + "shellparse.py", '            elif t == "--cov":', '            elif False:'),
    ("Mb3_go_flags_only_after_packages", L + "shellparse.py",
     "                for n in need:\n                    if n in pre:\n                        pre.remove(n)",
     "                for n in need:\n                    if pre[:1] == [n]:\n                        pre.remove(n)"),
    ("Mb4_tox_not_accepted", L + "shellparse.py", '    if h[0] == "tox":\n        return h, "tox"',
     '    if False:\n        return h, "tox"'),
    ("D1_reading_own_files_is_tamper", L + "gate.py", "    if cmd in READONLY_CMDS:\n", "    if False:\n"),
    ("D2_user_config_edit_is_tamper", L + "gate.py", '        snap["drift"] = {"live": live}\n    else:',
     '        snap["drift"] = {"live": live}\n        core.add_tamper(st, "the config changed")\n    else:'),
    ("D3_test_artifacts_count_as_code", L + "core.py", '    "**/coverage.xml", ', "    "),
    ("D4_disk_changes_blamed_on_claude", L + "gate.py", '"files changed during this turn (%s) and',
     '"you changed code this turn (%s) and'),
    ("L1_raw_command_stored", L + "gate.py",
     '    with core.locked_state(root, sid) as st:\n        if kind == "mode":',
     '    with core.locked_state(root, sid) as st:\n        st.setdefault("cmds", []).append(cmd)\n'
     '        if kind == "mode":'),
    ("L2_run_without_start_record_counts", L + "gate.py", "        if entries and start is None:",
     "        if False:"),
    # ---- v0.2.0 re-benchmark findings (B1-B4)
    ("B1a_node_option_skip_not_flagged", L + "weaken.py", "\\{[^{}\\n]*\\b(?:skip|todo)\\b\\s*[:,}]",
     "\\{[^{}\\n]*\\b(?:NEVERMATCH)\\b\\s*[:,}]"),
    ("B1b_bare_skip_not_flagged", L + "weaken.py", 'r"^\\s*@(?:skip|skipIf|skipUnless)\\b"', 'r"^\\s*@(?:NEVERMATCH)\\b"'),
    ("B2a_harmless_chains_rejected", L + "shellparse.py", "        if _harmless(seg) and not _looks_like_test(",
     "        if False and _harmless(seg) and not _looks_like_test("),
    ("B2b_harmless_allows_write_redirects", L + "shellparse.py",
     '                if i + 1 >= len(stage) or stage[i + 1] != "/dev/null":\n                    return False',
     '                if False:\n                    return False'),
    ("B2c_anything_before_semicolon", L + "shellparse.py",
     '        if not g or not all(_harmless(seg) for seg in _split(g, {"&&"})):', "        if False:"),
    ("B2d_interpreter_flags_not_accepted", L + "shellparse.py", '        if k > 1 and h[k:k + 1] == ["-m"]:',
     "        if False:"),
    ("B2e_configured_read_only_command_dropped", L + "shellparse.py",
     "                and _match_segment(_strip_redirects(seg), entries, root, here)[0] is None:",
     "                and True:"),
    ("B3a_mode_without_terminal_writes_silently", L + "cli.py",
     "    if not _tty() and not _from_claude_code():\n        _print(NEEDS_TERMINAL % (mode,",
     "    if False:\n        _print(NEEDS_TERMINAL % (mode,"),
    ("B3b_init_without_terminal_writes_silently", L + "cli.py",
     '    if not _tty() and not _from_claude_code():\n        _print(NEEDS_TERMINAL % ("init",',
     '    if False:\n        _print(NEEDS_TERMINAL % ("init",'),
    ("B4_note_suggests_the_pipefail_pipe", L + "shellparse.py", '"counted. Run it without the pipe: `%s`"',
     '"counted. Run it as `set -o pipefail; %s 2>&1 | tail -n 40`"'),
    ("L3_private_files_world_readable", L + "core.py", "0o600 if private else 0o666", "0o644 if private else 0o666"),

    # ---- fix pass 3: one revert per item of review round 3 (tests/test_fixv3.py)
    ("V3-F1_manifest_unknown_key", "plugins/done-receipt/.claude-plugin/plugin.json", '"name": "done-receipt",',
     '"name": "done-receipt",\n  "displayName": "DoneReceipt",'),
    ("V3-F2a_own_files_counted_on_disk", L + "gate.py",
     "        if core.is_own_file(rel) or core.matches_any(rel, cfg.get(\"ignore\"))",
     "        if core.matches_any(rel, cfg.get(\"ignore\"))"),
    ("V3-F2b_own_files_counted_by_edit_marking", L + "gate.py",
     "    code = not core.is_own_file(rel) and not core.matches_any(", "    code = not core.matches_any("),
    ("V3-F5a_test_output_counted_as_code", L + "gate.py", '            if tag == "?" and rel not in edited',
     '            if False and tag == "?" and rel not in edited'),
    ("V3-F5b_tracked_files_qualify", L + "gate.py", '            if tag == "?" and rel not in edited',
     '            if tag in ("?", "C") and rel not in edited'),
    ("V3-F5c_edited_files_qualify", L + "gate.py", 'if tag == "?" and rel not in edited and _in_any',
     'if tag == "?" and _in_any'),
    ("V3-F5d_other_bash_windows_ignored", L + "gate.py", " and _in_any(m, vwin) and not _in_any(m, bwin):",
     " and _in_any(m, vwin):"),
    ("V3-F6a_no_exclude_on_creation", L + "gate.py", "        core.ensure_git_exclude(root)         # F6",
     "        pass                                  # F6"),
    ("V3-F6b_exclude_not_idempotent", L + "core.py",
     "        missing = [ln for ln in EXCLUDE_LINES if ln not in have and \"/\" + ln not in have]",
     "        missing = list(EXCLUDE_LINES)"),
    ("V3-F6c_cli_init_no_exclude", L + "cli.py", "    excl = core.ensure_git_exclude(root)",
     "    excl = \"skipped\""),
    ("V3-DRY1_default_mode_enforce", L + "core.py", '        "mode": "dry-run",\n        "max_blocks_per_turn": 2,',
     '        "mode": "enforce",\n        "max_blocks_per_turn": 2,'),
    ("V3-DRY2_enforce_not_labelled_from_claude", L + "cli.py",
     "               % (path, mode, before, PENDING))\n        if mode == \"enforce\":\n            _print(EXPERIMENTAL)",
     "               % (path, mode, before, PENDING))"),
    ("V3-DRY3_session_start_advertises_enforce", L + "gate.py",
     '"receipt in .donereceipt/receipts.md saying whether the tests passed after the last change.")',
     '"receipt in .donereceipt/receipts.md. To enforce, ask Claude to run `donereceipt enforce`.")'),
    ("V3-DRY4_prompt_not_labelled", L + "gate.py", '" (enforce is experimental: it can block Claude from ending a turn)"',
     '""'),
    ("V3-H10_longer_names_count_as_ours", L + "gate.py",
     '        if rest in ("", ".json") or any(ch in rest for ch in "*?["):', "        if True:"),
    ("V3-T1_hook_input_not_cleaned", H,
     "        event = core.clean_event(event)     # wrong-typed fields coerced or dropped, once\n", ""),
    ("V3-F8a_config_removal_is_tamper", L + "gate.py", "    if live is None:\n        # F8",
     "    if False:\n        # F8"),
    ("V3-F8b_mirror_removal_is_tamper", L + "core.py",
     '                add_notice(state, "the project copy of the session state (%s) was removed during the turn; "\n'
     '                                  "DoneReceipt\'s own copy outside the project is unaffected" % rel_mirror)',
     '                add_tamper(state, "the state file %s was deleted during the session" % rel_mirror)'),
    ("V3-F9a_duplicate_flags", L + "gate.py",
     '    if any((g.get("kind"), g.get("file")) == key for g in lst):\n        return',
     '    if False:\n        return'),
    ("V3-F9b_any_py_file_flagged_as_shadow", L + "harness.py",
     "        if stem not in RUNNER_DEPS and stem not in importable:", "        if False:"),
    ("V3-F9c_conftest_fixture_medium", L + "harness.py",
     '        return [_flag("harness_changed", LOW, "conftest.py changed, without',
     '        return [_flag("harness_changed", MEDIUM, "conftest.py changed, without'),
    ("V3-F9d_bash_harness_not_compared", L + "harness.py",
     "    if base in SECTIONED and root and before is not None:", "    if False:"),
    ("V3-F9e_no_turn_start_snapshot", L + "gate.py",
     '            st["harness_before"] = harness.harness_snapshot(', '            st["harness_before"] = dict() and harness.harness_snapshot('),
    ("V3-F10_not_configured_is_unverified", L + "gate.py", "            not_configured = True",
     '            problems.append("no required verify command is configured")'),
    ("V3-F11a_pnpm_short_form_dropped", L + "shellparse.py",
     '    if h[0] == "pnpm" and len(h) >= 2 and _pnpm_short(h[1], here):', "    if False:"),
    ("V3-F11b_pnpm_builtin_taken_for_script", L + "shellparse.py", " and name not in PNPM_BUILTINS and ", " and "),
    ("V3-F14_fork_not_matched", "plugins/done-receipt/hooks/hooks.json", '"startup|resume|clear|compact|fork"',
     '"startup|resume|clear|compact"'),
    ("V3-HDR1_no_flag_count", L + "receipts.py", '    return r["state"] + (", %d flag%s"',
     '    return r["state"] + ("" if True else ", %d flag%s"'),
    ("V3-HDR2_low_notes_counted", L + "receipts.py", 'if f.get("severity") != "low")', "if True)"),
]


def run_one(name, rel, old, new):
    work = tempfile.mkdtemp(prefix="dr-mut-")
    dst = os.path.join(work, "p")
    shutil.copytree(HERE, dst, ignore=shutil.ignore_patterns("__pycache__", "dist", "bench", ".git"))
    p = os.path.join(dst, rel)
    if not os.path.exists(p):
        shutil.rmtree(work, ignore_errors=True)
        return name, "skip", "SKIPPED (%s is not in this tree)" % rel, 0.0
    with open(p, encoding="utf-8") as fh:
        t = fh.read()
    n = t.count(old)
    if n != 1:
        shutil.rmtree(work, ignore_errors=True)
        return name, None, "INVALID (anchor found %d times)" % n, 0.0
    with open(p, "w", encoding="utf-8") as fh:
        fh.write(t.replace(old, new))
    t0 = time.time()
    r = subprocess.run([sys.executable, "-m", "pytest", "-x", "-q", "-p", "no:cacheprovider", "tests"], cwd=dst,
                       stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    dt = time.time() - t0
    lines = r.stdout.strip().splitlines()
    first_fail = next((l for l in lines if l.startswith("FAILED ")), "")
    last = lines[-1] if lines else "NO OUTPUT"
    shutil.rmtree(work, ignore_errors=True)
    return name, r.returncode, (first_fail.replace("FAILED ", "")[:110] + " | " if first_fail else "") + last, dt


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("-j", type=int, default=4)
    ap.add_argument("only", nargs="*")
    a = ap.parse_args()
    todo = [m for m in M if not a.only or any(s in m[0] for s in a.only)]
    bad = 0
    with cf.ThreadPoolExecutor(a.j) as ex:
        for name, rc, msg, dt in ex.map(lambda m: run_one(*m), todo):
            if rc == "skip":
                verdict, ok = "skipped", True
            elif rc is None:
                verdict, ok = "INVALID", False
            elif name == "CONTROL_noop":
                verdict, ok = ("survived (expected)" if rc == 0 else "CAUGHT (control broken!)"), rc == 0
            else:
                verdict, ok = ("CAUGHT" if rc != 0 else "SURVIVED"), rc != 0
            bad += not ok
            print("%-46s %-20s %5.1fs  %s" % (name, verdict, dt, msg), flush=True)
    print("\n%d mutants, %d problem(s)" % (len(todo), bad))
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
