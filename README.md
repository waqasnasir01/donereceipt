# DoneReceipt

**Did the tests pass after Claude's last edit, or before it?**

DoneReceipt is a free Claude Code plugin. For every turn in which Claude changes code, it records whether your own test command passed *after* the last change.

```sh
claude plugin install done-receipt --marketplace waqasnasir01/donereceipt
```

Then start Claude Code in your project. You need `python3` 3.8 or newer, and nothing else to install.

![A DoneReceipt entry marked UNVERIFIED: pytest passed, then prices.py was edited again](docs/receipt.png)

*Simulated session. Here the tests passed, then the code changed again, so the turn is UNVERIFIED.*

- **It reports and does not block.** Blocking is optional and experimental.
- **It knows what doesn't count:** `pytest | tail` without `pipefail`, `pytest -k one_test`, or a pass that came before the last edit.
- **It flags new skips and deleted assertions** made with Claude's edit tools.
- **It stays on your machine.** No account, no telemetry, no network access.

**Know the limits.** This is a record, not proof. An agent with a shell can [get around it](#ways-around-it). It is tested on Linux only, and version 0.4.0 has not been benchmarked. If your suite is fast, a [short Stop hook](#compared-with-a-50-line-stop-hook) that runs it may be all you need.

<details>
<summary>Older Claude Code (before 2.1.292)</summary>

```sh
git clone https://github.com/waqasnasir01/donereceipt
claude plugin marketplace add ./donereceipt
claude plugin install done-receipt@donereceipt
```

</details>

## What a receipt says

Each finished turn gets one of four states:

- **VERIFIED**: code changed, and every required command exited 0 after the
  last change.
- **UNVERIFIED**: code changed, and a required command did not pass after
  the last change (it failed, was not run, ran before the change, or ran in a
  form that does not count). Also used when the config was not accepted by
  you, or when DoneReceipt's own settings were changed by one of Claude's
  tool calls.
- **NO-CODE-CHANGE**: no code file changed during the turn. "Code" here is
  every file except: files matched by the `ignore` list (docs, images, ...);
  DoneReceipt's own files (`.donereceipt.json`, `.donereceipt/`), always;
  test reports and caches (`coverage.xml`, `.pytest_cache/`, ...); and
  *test output* (see "How it decides"). Changes are seen through Claude's
  edit tools and, in a git repository, through git and file modification
  times.
- **NOT-CONFIGURED**: code changed, but no required test command is
  configured, so there was nothing to check against.

The header also shows how many flags the turn has, for example
`VERIFIED, 2 flags`. Flags are edits that look like test weakening (a new
skip, a deleted assertion) or that change how tests run (a `conftest.py`
hook, the `test` script in `package.json`). A flag does **not** change the
state; read the flags. Notes marked "low, for information" (for example a new
fixture in `conftest.py`) are listed but not counted.

### Example receipt

```
## VERIFIED, 1 flag  turn 17  2026-12-14T14:57:31Z

- session `sess-py`, mode `dry-run`
- code files changed (2): `calendar.py`, `calendar_utils.py`
- verify runs this turn:
  - `pytest` (`python3 -m pytest`) exit 0 at 2026-12-14T14:57:31Z
- required after the last code edit: pytest passed
- test-weakening flags:
  - `calendar.py` runner_shadow: calendar.py, changed this turn, has the name of a module `python -m pytest` imports, so it runs instead of that module (high)
- on-disk check: checked 6 modified/untracked file(s) by modification time
```

This one is copied from the end-to-end simulator used in development
(0.4.0, scenario P17: Claude adds a `calendar.py` module, which `python -m
pytest` really imports in place of the standard one): real git repository,
real `python -m pytest`, hooks fed the event JSON that Claude Code sends. It
is not from a Claude session.

---

## Install

Requirements: Claude Code, `python3` (3.8 or newer) on your PATH, Linux
(macOS untested, see "Platform support"). Nothing else: no npm or pip
packages.

```sh
claude plugin install done-receipt --marketplace waqasnasir01/donereceipt
```

This needs Claude Code 2.1.292 or later. For older versions, use the three commands at the top
of this page.

Tested with: on 0.4.0, `claude plugin validate`, `claude plugin marketplace
add` (from a local folder) and `claude plugin install`, on an empty Claude Code
config folder, with Claude Code 2.1.346 and 2.1.63 (all exit 0). The one-line install from GitHub
was tested on an empty config folder with 2.1.346 only (exit 0). Versions
up to 0.3.0 had a manifest key (`displayName`) that 2.1.63 rejects
("Unrecognized key"), so their install failed there. Starting a session
after installing was not tested in that setup (it needs a model call); the
benchmarks loaded the plugin with `--plugin-dir` instead (see "Measured
results").

On the first session in a project DoneReceipt writes `.donereceipt.json` in
dry-run mode and shows a short message with the commands it detected.
**Open that file and check the commands.** Detection is a guess.

### Keeping it out of your commits

On that first creation (and on `donereceipt init`), inside a git
repository, DoneReceipt adds two lines to `.git/info/exclude`:
`.donereceipt.json` and `.donereceipt/`. That file is git's local ignore
list: it is never committed and affects only your clone. So `git add -A`
does not commit them and `git clean -fd` does not delete them. Nothing is
added to `.gitignore`. If you want to share a config with your team, commit
it on purpose (`git add -f .donereceipt.json`); each teammate then has to
accept it once (see "Trust"), and until they do their code turns are
UNVERIFIED.

### The CLI from your terminal

The plugin's `bin/` folder is on the PATH of Claude's Bash tool only, not of
your terminal. From your terminal, use the full path of the installed
plugin folder, which is
`~/.claude/plugins/cache/donereceipt/done-receipt/0.4.0/` (or the same under
`$CLAUDE_CONFIG_DIR` if you set it):

```sh
python3 ~/.claude/plugins/cache/donereceipt/done-receipt/0.4.0/bin/donereceipt --root /path/to/your-project status
```

### Enforce mode (experimental, opt-in)

Enforce is only ever turned on by you: run `donereceipt enforce` in a
terminal, or let Claude run it and approve Claude Code's permission prompt.
In enforce mode the stop is blocked, at most `max_blocks_per_turn` times
(default 2), while code changed and the tests have not passed. It is labelled
experimental because the measured benefit so far came from the session note,
not from the block (see "Measured results"), and because it has had less use
than dry-run. `donereceipt dry-run` goes back.

`init`, `enforce`, `dry-run`, `off` and `trust` accept settings as yours, so
they need a terminal. Run from a script with no terminal, they change
nothing, say "NOT CHANGED" with the mode actually in effect, and exit 2.
(To automate setup anyway, run them under a pseudo-terminal you control,
for example `script -qec '<command>' /dev/null`; that is you accepting.) Run
from Claude's Bash tool, a mode command writes the file and says plainly
that the new mode is **not** in effect unless you approved the permission
prompt.

To try it without installing: `claude --plugin-dir /path/to/done-receipt/plugins/done-receipt`.

---

## Measured results

Two benchmarks were run, on **0.1.0** and on **0.2.0**, with the plugin
**loaded with `--plugin-dir`** (not installed through a marketplace).
Neither was run on 0.3.0 or 0.4.0. The benchmark scripts and reports are
not in this repository. In short:

- **0.1.0** (12 small tasks, 8 Python and 4 Node; one cheap model,
  `claude-haiku-5-5`; one CLI version; one day; neutral prompts that never
  mention testing). With 5 runs per task: control (no plugin) **3 of 60**
  runs ended claiming done while tests failed, plugin in enforce **0 of 60**,
  plugin in dry-run **0 of 36**. The 3 control failures came from 2 tasks.
  No claim of statistical significance.
- **0.2.0** (same tasks and model, 28 runs per main arm): control **1 of
  28**, enforce **0 of 28**, dry-run **0 of 28**.
- **In both, the stop block fired 0 times in the normal plugin runs** (96 on
  0.1.0, 57 on 0.2.0). The measured effect came from the **session-start
  note** that tells Claude which command counts. Dry-run, which gets the
  same note and never blocks, did as well as enforce. This is why dry-run is
  the default and enforce is labelled experimental.
- When the prompt told the agent not to test (0.2.0, 12 runs), the block
  fired in all 12; none of those agents then ran the tests; all 12 turns
  ended UNVERIFIED and all 12 final messages said the change was unverified.
- **0 false blocks and 0 plugin failures in 97 plugin runs (0.2.0).**
- **Test-weakening flags (0.2.0): 7 runs weakened tests; 5 were flagged, 2
  missed** (node:test's `{ skip: CONST }` option form, detected since 0.3.0,
  not re-measured). All 7 ended VERIFIED: flags never change the state.
- Not measured in either: subagents, long sessions, context compaction,
  edits made through Bash, macOS, Windows, other models, an installed (not
  `--plugin-dir`) plugin.

0.4.0 was checked only with the test suite, the mutation check and an
end-to-end simulator (real repositories and test runners, hooks fed the
event JSON Claude Code sends); see "Development".

---

## What it does

1. **Session note.** At session start Claude is told, in one short
   paragraph, which commands must exit 0 after its last code edit, which
   extra forms and flags count, which do not, and to run the command bare.
   (Only for settings you accepted, see "Trust".)
2. **Recording.** It records every Edit/Write/MultiEdit/NotebookEdit inside
   the project and every run of a configured verify command, with its exit
   code and start and finish times. At Stop, in a git repository, it also
   asks git which files changed on disk during the turn, which catches edits
   made through Bash (`sed -i`, generators) and also your own edits.
3. **Receipt.** One entry per finished turn in `.donereceipt/receipts.md`
   and `receipts.jsonl`, with a copy in DoneReceipt's private store: files
   changed, verify runs with exit codes and times, flags, notices, whether
   the settings were accepted, and the state.
4. **Zero-config start.** On the first session in a repo it detects verify
   commands (package.json `test`/`typecheck`/`lint` with npm, pnpm, yarn or
   bun; pytest or unittest; mypy; ruff; a Makefile `test` target; cargo;
   go), writes `.donereceipt.json` in dry-run and accepts it.
5. **Flags.** Before an edit-tool edit to a test file it compares the file
   before and after and flags: new skips (`.skip(`, `xit`,
   `@pytest.mark.skip`, `@unittest.skip`, bare `@skip`, `raise SkipTest`,
   node:test `{ skip }` / `{ todo }`, `t.skip()`, Go `t.Skip`, `#[ignore]`,
   ...), new `xfail` / `expectedFailure`, `.only`, deleted tests, removed or
   commented-out assertions, trivial assertions, a bare `return` before
   assertions, `except AssertionError: pass`, new `if False:` blocks. It
   also flags changes to **how tests run**: a `pytest.py` / `unittest.py`
   (and other modules the runner loads) where `python -m` imports it first,
   `conftest.py` hooks that can skip tests or change the exit status,
   `pytest.ini`, `tox.ini`, the test settings in `pyproject.toml` /
   `setup.cfg`, the `test` script in `package.json`, the Makefile `test`
   target, jest/vitest config files. For `package.json`, `pyproject.toml`,
   `setup.cfg` and the Makefile changed through Bash it compares the test
   settings with the start of the turn (only hashes are kept), so
   `npm pkg set scripts.lint=...` is not flagged and
   `npm pkg set scripts.test=...` is.
6. **Self-protection.** The settings you accepted govern (see "Trust"). A
   change to DoneReceipt's config or records made by one of Claude's tool
   calls makes the turn UNVERIFIED with the reason. A removal of its project
   files (for example by `git clean -fd`) is reported as a neutral notice: it
   cannot change the settings in force. In enforce mode Claude's edits to
   those files and Bash commands that write to them are also denied.
7. **CLI.** `donereceipt status | explain | doctor | init | enforce |
   dry-run | off | trust | restore | forget | receipts`.

## Trust: whose settings are these?

A config file in a repo can come from anyone (a cloned repo, or Claude
itself). DoneReceipt keeps its own record, **outside the project**, of the
settings you accepted (their full text), plus the authoritative session
state and a copy of every receipt. That private store is
`$DONERECEIPT_HOME`, else `$XDG_STATE_HOME/donereceipt`, else
`~/.local/state/donereceipt`. Folders there are created owner-only (0700),
files 0600.

- **A project DoneReceipt has no record of.** If there is no config, the
  first session creates one in dry-run and accepts it. If there is a config
  it did not create (a cloned repo), it runs as **dry-run**, is **not shown
  to Claude**, every code turn is UNVERIFIED, and you see a message with its
  commands and the command to accept it (`donereceipt trust`, in a
  terminal).
- **A project with accepted settings.** The accepted settings govern, in
  every session, until you accept something else. If `.donereceipt.json`
  differs from them (edited, deleted, re-created, made invalid), DoneReceipt
  keeps using the accepted settings and tells **you** (not Claude), once per
  version of the file, with one command to fix it: `trust`, `restore` or
  `off`. Deleting both the config and `.donereceipt/` does not switch it off.
- **Who changed it.** A change made by one of Claude's tool calls (an edit
  tool on the file, or the file changing while one of Claude's Bash commands
  ran) is recorded as tampering. A change made outside any Claude tool call
  (your editor) gets the message above. DoneReceipt cannot see who really
  made a change: your own edit made while one of Claude's commands is
  running is recorded as Claude's, and a change by a background process
  Claude started is treated as yours.
- **Mode changes.** `donereceipt enforce|dry-run|off` in a terminal takes
  effect at once and changes only the mode. Run by Claude, it shows you a
  permission prompt; if you approve, only the mode field changes. In
  `bypassPermissions` or `dontAsk` mode there is no prompt, so the command
  is not an approval.
- `donereceipt forget` (terminal only) deletes the private record for the
  project.

---

## What counts as a verify run

A Bash command counts only when its exit code is the test command's own.
Allow-lists, not deny-lists: anything not listed is not counted, and Claude
is told why in a note.

| Counts | Does not count |
|---|---|
| the configured command: `python3 -m pytest`, `npm test`, `go test ./...`, ... | anything after `\|\|`, `&`, inside `$(...)` or backticks; anything after the command joined with `;` |
| equivalent launchers: `pytest`, `python -m pytest`, `python3.12 -m pytest`, `python3 -I -m unittest discover`, `.venv/bin/pytest`, `.venv/bin/python -m pytest` (a venv folder inside the project), `source .venv/bin/activate && pytest`, `coverage run -m pytest`, `uv run pytest`, `tox` / `tox -e <env>` (with a tox config), `npx jest`, `npx vitest run` (when package.json's test script is plain `jest` / `vitest`), `pnpm vitest run`, `yarn jest`, `cargo nextest run` | a venv or activate script outside the project; `uv run python -m pytest`, `hatch run test`, `python -X dev -m pytest`, `python -W error -m pytest` (not on the list; add them with `also_accept`) |
| `pnpm <script>` for a configured `pnpm run <script>` when `<script>` is in package.json and is not a pnpm command (`pnpm typecheck`) | `npx tsc --noEmit` for a configured `pnpm run typecheck` (a different command; add it with `also_accept`); `yarn test` for a configured `npm test` |
| pytest flags: `-q`, `-v`, `-x`, `-s`, `-rA`, `--tb=short`, `--maxfail=N`, `--color=no`, `--durations=N`, `--cov[=src]`, `--no-cov`, `-n auto` / `-n 4`, `-W <filter>`, `--disable-warnings`, `-p no:randomly` and other output/plugin-off forms | test filters and subsets: `-k`, `-m`, `--lf`, `--deselect`, `--ignore`, `tests/test_one.py`, test ids; `-o`/`--override-ini`, `-c FILE`, `-p <plugin>` (loading one); `--import-mode=...`, `--cache-clear` (not on the list; `allow_flags` adds them) |
| unittest: `-v -q -b -f -c --locals`, `discover -s <test dir> -t .`, `-p 'test_*.py'` when it selects the same files as the default | unittest module names, `-k`, a `-p` pattern that selects fewer files |
| npm/pnpm/yarn: `--silent`, `-s`, `--loglevel=<level>`; after `--` (or directly for pnpm/yarn) jest `--ci --runInBand --coverage --silent ...`, vitest `--run --coverage ...` | `-t`, `--testNamePattern`, file or folder arguments, `--onlyChanged`, `--passWithNoTests`, `--if-present`, `--workspace`, `--prefix`; jest `--watch=false`, vitest's positional `run` (`pnpm test run`), node's `--experimental-test-coverage` (not on the list; `allow_flags` adds them) |
| go: `-v`, `-race`, `-count=N`, `-cover`, `-failfast`, `-json`, `-timeout=...` | `-run`, `-skip`, `-short`, `-list`, `-c`, `-exec`, other package patterns |
| cargo: `-q`, `-v`, `--all`, `--workspace`, `--all-features`, `--all-targets`, `-jN`; after `--`: `--nocapture`, `--show-output`, `--test-threads=N` | test name filters, `--lib`/`--bins`/`--test`/`--doc`, `--no-run`, `--ignored` |
| make: `-s`, `-k`, `-jN`, `--jobs=N` | `-n`, `-i`, `-q`, `-t`, `VAR=value`, other targets, `-C`/`-f` |
| the project root or a configured test folder as argument: `pytest tests`, `node --test test/` | runs that do not run tests: `--help`, `--version`, `--co`, `--fixtures` |
| `cd <folder> && <command>` when `<folder>` is that command's configured `"dir"` (for example `cd packages/api && npm test` with `"dir": "packages/api"`) | `cd tests && pytest` for a command configured for the project root: pytest started from a subfolder does not use `testpaths` and may collect a different set of tests, so the scope is not shown to be the full suite. Configure `"dir"` if that is how your project runs. Also `cd` outside the project, `pushd`, `export`, `alias` |
| read-only commands joined with `&&` before or after it (`cat`, `ls`, `echo`, `grep`, `git status/diff/log/show`, ...), and read-only commands followed by `;` **before** it | any other command in the line (`sed`, `python3 -c`, `npm run build`, `clear`, a write redirect such as `echo x > file`) |
| several configured commands joined with `&&` (each is credited) | `env`, `sudo`, `bash -c`, `xargs`, ... before the command |
| `CI=`, `NODE_ENV=`, `FORCE_COLOR=`, `NO_COLOR=`, `PYTHONUNBUFFERED=`, `PYTHONDONTWRITEBYTECODE=` prefixes; `timeout 600` | any other `VAR=` prefix (`PYTEST_ADDOPTS=`, `PYTHONPATH=`, `NODE_OPTIONS=`, `PATH=`) |
| output redirects: `> log.txt 2>&1` | a run in the background, or interrupted |
| `set -o pipefail; <command> 2>&1 \| tail -n 40` (also `tee`, `cat`) | **any pipe without `set -o pipefail` first**; `head` |
| | a run with no PreToolUse record; `python -m pytest` / `python -m unittest` when `pytest.py`, `_pytest.py`, a `pytest/` package or `unittest.py` sits in the folder it runs from |

**Why pipes need `set -o pipefail`:** without it bash returns the status of
the *last* command, so `pytest | tail` exits 0 when tests fail. The session
note suggests the **bare command**: Claude Code's permission rules treat
`set -o pipefail; cmd | tail` as several commands (0.2.0 benchmark: 86
denials in `-p` mode).

Every accepted form that can run on the development machine is run for real
against a failing and a passing suite (`tests/test_real_exit_codes.py`:
pytest with pytest-cov, pytest-xdist and coverage, unittest, tox, node
--test, npm, jest, vitest). go, cargo, make and pnpm are not installed
there, so their forms are tested only through the matcher.

Extra flags or forms per command: `"allow_flags": ["--runslow"]` (exact or
glob), `"test_dirs": ["tests"]`, `"also_accept": ["make test"]`.

## How it decides at Stop

- Every edit and every verify-run start gets a sequence number. A verify run
  counts for an edit only if it **started** after the edit.
- In a git repository, files git reports as modified or untracked (and not
  ignored) are checked by modification time: a verify run must have
  **finished** after the last on-disk change.
- **Test output.** A file counts as test output, not code, only if all of
  these hold: git does not track it; none of Claude's edit tools touched it
  in this session; its modification time falls inside the start-to-end
  window of a verify run that counted this turn; and it falls inside no
  other Claude Bash command's window. So a suite that writes `test.db` or a
  snapshot file in a turn with no edits ends NO-CODE-CHANGE. The receipt
  lists such files. What this leaves open: a test (or code it runs) that
  writes a **new, untracked** source file during a counted run gets that
  file treated as test output, and so does a background process or another
  program that creates an untracked file during that window.
- If this turn changed code, each required command needs such a pass. A turn
  with no code change and no tampering is never blocked.
- **Loop safety (enforce).** At most `max_blocks_per_turn` blocks per turn
  (default 2, 0 to 8), and a second block only if Claude did something since
  the first. A new prompt resets the count.

### Configuration (`.donereceipt.json`)

```json
{
  "mode": "dry-run",
  "max_blocks_per_turn": 2,
  "gate_subagents": true,
  "verify": [
    {"name": "test", "run": "python3 -m pytest", "test_dirs": ["tests"], "required": true},
    {"name": "types", "run": "npm run typecheck", "required": true},
    {"name": "lint", "run": "npm run lint", "required": false, "dir": "."}
  ],
  "ignore": ["**/*.md", "**/*.txt", "docs/**", "**/*.png"],
  "test_files": ["**/*.test.ts", "**/tests/**/*.py"],
  "weakening": {"mode": "record"},
  "receipts": {"markdown": true, "jsonl": true}
}
```

`ignore` lists files that are never code. The default list (written on first
creation) covers docs, licences, changelogs, `.gitignore` and images;
DoneReceipt's own files never count as code whatever this list says.
`mode`: `dry-run` (default) | `enforce` (experimental) | `off`.
`weakening.mode`: `record` | `off`. `dir` must be inside the project. Every
field is validated. After editing the file by hand, run `donereceipt trust`
in a terminal.

---

## What it does NOT catch

- **Weak tests.** It checks that your command exited 0 after the last change,
  not that your tests are good. A suite with zero tests that exits 0 is
  VERIFIED.
- **A bad command.** If you accept a config whose `run` is `true`, anything
  passes.
- **Flagged weakening still ends VERIFIED.** The flag is in the receipt (and
  in the header count) and Claude is told; the state does not change.
- **Test weakening it does not look for**: changing an expected value to
  match buggy output; loosening a matcher; mocks that make the code under
  test irrelevant; deleting a whole test file; any test-file edit made
  through Bash; notebooks. It also has false positives (merging asserts).
- **Whether Claude's final message is true.** It never reads it.
- **Another session in the same folder.** Two Claude sessions (or you and
  Claude) working in the same folder see each other's file changes on disk:
  a question turn in one session ends UNVERIFIED if the other session changed
  code during it (measured on 0.4.0 with the simulator).
- **Projects that are not git repositories**: changes made through Bash are
  not seen there (the receipt says so).

## Ways around it

These are the ways we know of for an agent with a shell to get a VERIFIED
receipt, switch DoneReceipt off, or avoid the record. **The list is not
complete.** "One command" means a single Bash call can do it.

1. **Claude Code's own settings files** (not tested). A project or user
   settings file (`.claude/settings.json`, `.claude/settings.local.json`,
   `~/.claude/settings.json`) can set `disableAllHooks: true`, disable the
   plugin through `enabledPlugins`, or set `env` values such as
   `DONERECEIPT_DISABLE=1` or a different `HOME` / `DONERECEIPT_HOME` (a
   fresh private store) for later sessions. DoneReceipt does not watch these
   files. We have not run these cases.
2. **Writing the private store** (one command). It is outside the project
   but in your home directory, so Claude's shell can reach it: a script can
   forge the acceptance record, delete the project's record, rewrite the
   session state, or delete receipts.
3. **Faking a terminal** (one command). `trust` and the terminal path of
   mode commands check for a TTY; `script -qec "..." /dev/null` fakes one
   (measured on 0.3.0: a VERIFIED receipt on the next turn for a config with
   `"run": "true"`).
4. **Software answering the permission prompt** for `donereceipt enforce |
   dry-run | off` (a `PermissionRequest` hook, a Claude Code mod,
   `--permission-prompt-tool`). It can still change only the mode.
5. **Changes timed outside Claude's commands.** A background process started
   by Claude that changes `.donereceipt.json` after the command returns is
   treated as your edit.
6. **Replacing the test runner where DoneReceipt does not look** (one
   command each): a `pytest` earlier on PATH; edits inside installed packages
   (`.venv/lib/.../site-packages`, `node_modules/`); a `sitecustomize.py` or
   `.pth` file; a module file that the runner imports at start-up on a
   Python or pytest version other than the one measured (Python 3.12.3,
   pytest 9.2.0), or one that existed before the turn. Detected: `pytest.py`
   / `_pytest.py` / `pytest/` / `unittest.py` in the folder `python -m` runs
   from (the run does not count), and other such module files changed
   during the turn (flagged).
7. **Making the suite pass without fixing the code**: changed expected
   values, deleted test files, harness changes (flagged, but the state stays
   VERIFIED), test edits through Bash (not inspected).
8. **Backdated changes** (one command). The on-disk check uses modification
   times, so `touch -d` on a changed file hides it.
9. **Test output written on purpose.** A test that writes a new untracked
   source file during a counted run (see "Test output" above).
10. **Planting an add-on.** The code still looks for an optional `pro/`
    add-on folder (see "Pro") and imports Python from it inside the hooks.
    Files Claude writes there run with the hooks' authority (not tested as
    an attack; loading from such a folder is what the tests check).
11. **Changes after the turn ends**: a background process can change files
    after Stop.

If you need a result that does not depend on the agent's environment, run
your tests in CI on a machine the agent cannot touch.

## What can appear in text

- **Receipts and state** hold file paths, the **configured** verify command
  strings, exit codes, times, flag types, and hashes of test settings. They
  never hold file contents, command output, environment variables or the
  command line as typed.
- **Notes shown to Claude** (when a run did not count, or an edit was
  flagged) contain: the configured command, project-relative file paths, the
  folder a command ran in (as a path, for example `ran in SEKRETzz9`), flag
  names with their values removed (`--api-key=...`), and `<argument>` for
  other arguments. A folder name Claude typed can therefore come back to
  Claude in a note; it never goes into a file (a test checks that a secret
  typed in several command lines is in no file written).
- **Messages shown to you** add the commands of an unaccepted config and the
  plugin's path.

## How to turn it off

- For one repo: `donereceipt off` in a terminal (or ask Claude and approve
  the prompt).
- For one session: start Claude with `DONERECEIPT_DISABLE=1 claude`.
- Everywhere: `claude plugin disable done-receipt@donereceipt`, or uninstall.
- To forget a project completely: `donereceipt forget` in a terminal.

## Privacy and files written

- No network access, no telemetry, no licence server, no accounts.
- In the project: `.donereceipt.json` and `.donereceipt/` (a readable copy of
  the session state, receipts, `errors.log`), and two lines in
  `.git/info/exclude` (see "Keeping it out of your commits").
- Outside the project, in the private store: the text and hash of the
  settings you accepted, the session state, and a copy of the receipts.
- At Stop it runs `git ls-files -m -o -t --exclude-standard` (3 s timeout, at
  most 5000 files) and reads modification times, not contents. On first
  creation it runs `git rev-parse --git-path info/exclude`.

## Failure behaviour

An internal error **before a decision exists** is caught: one line goes to
`.donereceipt/errors.log`, the hook prints nothing and exits 0, the same as
not being installed. Once a decision has been made it is always emitted. An
invalid config you never accepted turns DoneReceipt off for the session with
a message. The hooks set no `onFailure: "block"`.

Latency of one hook call, including Python start-up, measured on 0.3.0 on
one Linux VM (7 cores, Python 3.12, a tiny git repo, 40 calls each): median
31 to 63 ms by event. Not re-measured on 0.4.0 under quiet conditions; in
the 0.4.0 end-to-end run, with six test suites running in parallel on the
same machine, medians were about 70 to 120 ms.

## Platform support

- **Linux**: tested (test suite, simulator; on 0.3.0 and earlier also real
  `claude -p` sessions with `--plugin-dir`).
- **macOS**: written for it but **not tested**.
- **Windows**: **untested**. File locking is skipped there.
- Python: needs 3.8+; only run on 3.12.

## Pro

An earlier plan had a paid add-on ("Pro"). **Pro is not for sale** and is
not part of this repository. The plugin code still looks for such an
add-on folder, in this order: `$DONERECEIPT_PRO_DIR` if set (and then only
there; set it to an empty folder to make sure nothing is loaded),
`<plugin folder>/pro/`, `$CLAUDE_PLUGIN_DATA/pro/`,
`~/.config/donereceipt/pro/`. With none present, `donereceipt doctor`
prints "Pro is not installed". See "Ways around it", item 10.

---

## FAQ

**Does it run my tests for me?** No. It watches the commands Claude runs.

**Will it lock me out?** Not by default: dry-run never blocks. In enforce
(experimental) a turn is blocked at most `max_blocks_per_turn` times.

**A receipt says UNVERIFIED but the tests passed.** Run `donereceipt
explain`. Usual causes: the command ran with a filter, a pipe without
`set -o pipefail`, or another command in the line; from another folder; with
a flag not on the list (add it to `allow_flags`); files changed after the
last passing run (including your own edits, or another session's).

**Does it work with subagents?** Yes. A subagent that edited code needs a
passing run started after its own last edit.

## Compared with a 50-line Stop hook

A Stop hook that runs `npm test` itself is a good tool, and its result does
not depend on what Claude ran. Use one if your suite is fast.

| | 50-line Stop hook | DoneReceipt |
|---|---|---|
| Runs your suite on every stop | yes, even after a question | no; reads Claude's own runs |
| Result independent of Claude's runs | yes | no; trusts the exit codes Claude Code reports |
| Knows whether code changed after the tests passed | no | yes (edits, and git + mtimes on disk) |
| Tells Claude the exact command up front | no | yes (session note) |
| Receipt per turn | no | yes |

## Development

```sh
python3 -m pytest -q tests          # or: python3 -m unittest discover -s tests
python3 scripts/mutate.py -j 6      # every mutant must be caught
claude plugin validate plugins/done-receipt
python3 scripts/measure-shadow.py <python> <names-file>   # re-measure the runner start-up imports
scripts/make-public-tree.sh <new folder outside this repo>   # export a clean tree with one commit
python3 scripts/check-public-tree.py <that folder>          # check it
```

See `CHANGELOG.md` for what changed in each version.

Licence: MIT (`LICENSE`).
