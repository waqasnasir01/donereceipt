# done-receipt (Claude Code plugin)

Plugin folder for DoneReceipt 0.4.0: a receipt of whether the tests were
actually run after the last change. Reports only (dry-run) by default;
enforce mode is opt-in and experimental. Full documentation, including
measured results and the known ways around it: README.md at the repository
root. Not a security boundary.

Install from the repository root (the folder that holds `.claude-plugin/marketplace.json`):

```sh
git clone https://github.com/waqasnasir01/donereceipt
claude plugin marketplace add ./donereceipt
claude plugin install done-receipt@donereceipt
```

- `hooks/hooks.json`: 7 command hooks (SessionStart, UserPromptSubmit, PreToolUse, PostToolUse, PostToolUseFailure, Stop, SubagentStop), each `python3 -I lib/hook.py <event>`.
- `bin/donereceipt`: CLI (`status`, `explain`, `doctor`, `init`, `enforce` (experimental), `dry-run`, `off`, `trust`, `restore`, `forget`, `receipts`).
- `commands/status.md`: `/done-receipt:status`.
- Private store (accepted configs, session state, receipt copies): `$DONERECEIPT_HOME`, else `$XDG_STATE_HOME/donereceipt`, else `~/.local/state/donereceipt`.
