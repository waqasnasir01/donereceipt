# Sources relied on

All pages were fetched on **2026-12-14** (UTC) with `curl` from the Markdown
versions of the official docs (`https://code.claude.com/docs/en/<page>.md`).
Local Claude Code used for every check: **`claude --version` = 2.1.346 (Claude Code)**.
Where the docs and memory disagreed, the docs were followed.

## https://code.claude.com/docs/en/hooks.md (hooks reference)

- Hooks are configured in three levels: event, matcher group, handlers. A plugin's hooks live in `hooks/hooks.json`, which has an optional top-level `description` and wraps the event map in `"hooks"`.
- Matchers: a value made only of letters, digits, `_`, `-`, spaces, `,` and `|` is an exact string or a list of exact strings, so `Edit|Write|MultiEdit|NotebookEdit|Bash` matches those tool names exactly. `Stop` and `UserPromptSubmit` have no matcher support; a matcher there is silently ignored. `SubagentStop` matches on agent type; an omitted matcher also matches the empty `agent_type`.
- Exec form: when `args` is set, `command` is spawned directly and `${CLAUDE_PLUGIN_ROOT}` is substituted into each `args` element as a plain string. The docs say to prefer exec form for any hook that references a path placeholder. **Used:** `"command": "python3", "args": ["-I", "${CLAUDE_PLUGIN_ROOT}/lib/hook.py", "<event>"]`.
- `CLAUDE_PROJECT_DIR`, `CLAUDE_PLUGIN_ROOT` and `CLAUDE_PLUGIN_DATA` are exported to hook processes. The `cwd` field in the input follows Claude's `cd`; `CLAUDE_PROJECT_DIR` stays at the directory the session started in. **Used:** project root = `CLAUDE_PROJECT_DIR`, else `cwd`.
- Common input fields: `session_id`, `prompt_id`, `transcript_path`, `cwd`, `permission_mode`, `hook_event_name`; `agent_id` and `agent_type` are present inside subagents.
- Exit codes: 0 = success, and JSON on stdout is applied. 2 = blocking error, with stderr as the reason. Any other code = non-blocking error, and the action proceeds.
- **For `Stop`, `SubagentStop` and a plugin's `UserPromptSubmit`: when stdout is blank and stderr contains `No such file` or `can't open`, exit 2 is treated as a non-blocking error (a missing script). The docs recommend printing `decision: "block"` JSON with a `reason` and exiting 0.** **Used:** every hook exits 0 and blocks only through JSON.
- `onFailure: "block"` has no effect on `Stop`/`SubagentStop`. Unset, a hook that fails or times out lets the action proceed. **Used:** `onFailure` is left unset everywhere, so the hooks fail open.
- Default timeout is 600 s for command hooks and 30 s for `UserPromptSubmit`. **Used:** explicit 10-15 s timeouts.
- Stdout counts as JSON only if it is one JSON object with nothing else around it. **Used:** the hook prints exactly one object or nothing.
- `systemMessage` = a warning shown to the user. `additionalContext` (inside `hookSpecificOutput` with `hookEventName`) = text for Claude.
- **On `Stop`/`SubagentStop`, `hookSpecificOutput.additionalContext` also continues the conversation.** **Used:** dry-run and UNVERIFIED notices use `systemMessage`, never `additionalContext`. A test asserts this.
- Stop input: `stop_hook_active` (true when Claude Code is already continuing because of a stop hook), `last_assistant_message`, `background_tasks`, `session_crons`. Claude Code also has its own cap: after 8 consecutive stop-hook continuations it overrides the block. The count resets each time Claude calls a tool (`CLAUDE_CODE_STOP_HOOK_BLOCK_CAP`, also in env-vars.md).
- Stop decision control: `{"decision": "block", "reason": "..."}`, with `reason` required when blocking.
- SubagentStop input adds `agent_id`, `agent_type`, `agent_transcript_path`; to keep a subagent running, return `decision: "block"` with `reason`.
- PreToolUse decision control: `hookSpecificOutput.permissionDecision` = `allow|deny|ask|defer`, with `permissionDecisionReason` shown to Claude for `deny`. The top-level `decision`/`reason` are deprecated for PreToolUse. `additionalContext` is allowed.
- PreToolUse `tool_input`: Write has `file_path` and `content`; Edit has `file_path`, `old_string`, `new_string`, `replace_all`. `file_path` is always absolute; on Windows it uses backslashes. **Used:** separators normalised before matching.
- PostToolUse "runs immediately after a tool completes successfully". Its input has `tool_input` and `tool_response`; for a failed call `tool_response` is the error string. The Bash `tool_response` has `stdout`, `stderr`, `interrupted`, `isImage`.
- PostToolUseFailure runs when a tool fails. For Bash, the `error` string's first line is `Exit code N`; there is also an `is_interrupt` flag. **Used:** failing verify runs are recorded with N.
- PostToolUse fires concurrently for parallel tool calls (PostToolBatch section). **Used:** an exclusive `flock` on the state file.
- `tool_response.bashEditDiff.changedFiles` (Claude Code v2.1.269+) lists files a Bash command changed. It is "best effort and in public beta ... not to enforce a policy". **Used:** best-effort dirty marking only, described as such in the README.
- UserPromptSubmit also fires for scheduled tasks, background-subagent reports and cross-session messages. Plain stdout is added to Claude's context. **Used:** the hook prints nothing.
- SessionStart matchers `startup|resume|clear|compact|fork`. Output can carry `systemMessage` and `hookSpecificOutput.additionalContext`.
- Hooks run without a controlling terminal.

- Common input field `permission_mode`: `"default"`, `"plan"`, `"acceptEdits"`, `"auto"`, `"dontAsk"` or `"bypassPermissions"`. **The mode labeled Manual arrives as `"default"`, never as `"manual"`.** **Used:** an `ask` approval of `donereceipt enforce|dry-run|off` counts only in `default`, `acceptEdits`, `plan` and `auto` (see permission-modes.md below).
- `systemMessage` is a universal output field (all events): text shown to the user. **Used (fix pass 2):** messages meant for the user only (the config differs from the accepted settings; an approved mode change was not applied) are `systemMessage`, never text for Claude.

## https://code.claude.com/docs/en/permission-modes.md (fetched 2026-12-14, fix pass 2)

- "Claude Code doesn't add the option [Yes, and switch to auto mode] to prompts forced by one of your `ask` rules or by a hook, **because auto mode still shows you those prompts**." **Used:** `auto` stays in the list of permission modes in which an approved mode prompt counts as the user's approval.
- In `dontAsk` mode "anything that would prompt is denied, though a mod you installed can still approve some of those calls". `bypassPermissions` shows no prompts. **Used:** neither counts as an approval.
- "In modes that ask, a `PermissionRequest` hook can answer the prompt", and a mod you installed can approve an action; Claude saves mods it writes for you in `~/.claude/dev-mods/`. `claude -p` answers prompts through `--permission-prompt-tool` (the end-to-end run in fix pass 2 used one to play the human). **Consequence, listed in the README's known bypasses:** DoneReceipt sees only that the prompt was approved, not whether a human or software approved it.
- `claude -p` runs with no permission mode set start in Manual (`default`), and "calls needing approval are denied unless you approve them with an allow rule, hook, `canUseTool` callback, or `--permission-prompt-tool`".

## https://code.claude.com/docs/en/plugins-reference.md (manifest reference)

- The manifest is `.claude-plugin/plugin.json`. Every other file (`hooks/`, `bin/`, `commands/` and so on) sits at the plugin root, not inside `.claude-plugin/`. `name` (kebab-case) is the only required field. `version`, `description`, `author` (with `name` required), `license` and `keywords` are optional.
- Standard layout: `hooks/hooks.json` is loaded by default. **`bin/`: "Files here are on the Bash tool's `PATH` while the plugin is enabled"** (claude.ai and Cowork don't install plugins that have `bin/`). **Used:** `bin/donereceipt`.
- `${CLAUDE_PLUGIN_ROOT}` changes when the plugin updates, so don't write state there. `${CLAUDE_PLUGIN_DATA}` (`~/.claude/plugins/data/<id>/`) survives updates and is deleted on uninstall. **Used:** state lives in the project (`.donereceipt/`). Pro can be placed in `$CLAUDE_PLUGIN_DATA/pro`.
- `engines` is rejected by v2.0.15-v2.1.75. **Used:** omitted.

## https://code.claude.com/docs/en/plugin-marketplaces.md (create a marketplace)

- A marketplace is a directory with `.claude-plugin/marketplace.json` that requires `name`, `owner` and `plugins`. Each entry needs `name` and `source`; a relative `source` is written from the marketplace root, without `..`.
- Keep the entry name the same as the manifest `name`. Install id = `<entry-name>@<marketplace-name>`.
- Commands: `claude plugin validate <dir>`, `claude plugin marketplace add <path|owner/repo>`, `claude plugin install <plugin>@<marketplace>`.

## https://code.claude.com/docs/en/tools-reference.md

- The current built-in tool list has `Edit`, `Write` and `NotebookEdit`. **`MultiEdit` is not listed.** **Used:** `MultiEdit` stays in the matcher only for older versions; matching a tool name that never fires is harmless.
- NotebookEdit edits one cell (`replace`/`insert`/`delete`) by `cell_id`.

## https://code.claude.com/docs/en/env-vars.md

- `CLAUDE_CODE_STOP_HOOK_BLOCK_CAP`: maximum consecutive Stop/SubagentStop blocks before Claude Code overrides (default 8). **Used:** `max_blocks_per_turn` is validated to 0-8.

## https://code.claude.com/docs/en/hooks-guide.md, plugins.md, headless.md

- Read for context: `--plugin-dir` loads a plugin for development, and `-p` runs non-interactively. These flags were used in the end-to-end runs.

## Name check (2026-12-14)

- npm `donegate`: **taken** (HTTP 200). npm `done-gate`: free. PyPI `donegate`, `done-gate`: free.
- GitHub search `donegate`: 12 repos, including `Tetusa1/DoneGate` (33 stars, "Fail-closed completion validation ... for coding agents"). `done-gate`: 65 repos, including several Claude Code plugins with the same purpose (`yaminbinyoosuf/done-gate`, `flabanabba8/done-gate`, `velutinous/donegate`, ...) and `codenotary/agentmon-live` (82 stars, "A done gate for Claude Code").
- Alternatives checked: `donereceipt` / `done-receipt` / `done_receipt`: free on npm and PyPI, 0 GitHub repos. `proofstop`: 2 unrelated repos. `greenturn`: 2 empty unrelated repos. `stopproof`: 1 repo in the same space. `turnproof`: 10 unrelated repos.
- This is a registry and repository check only. It is not a trademark search.
