# Changelog

## 0.4.0 (not benchmarked)

Repositioned as a reporting tool: "a receipt of whether the tests were
actually run after the last change". Dry-run (report only) stays the
default; enforce mode is opt-in and labelled experimental in the CLI,
messages and docs. Pro is not for sale and is not in the public tree.

Fixes from review round 3 of 0.3.0:

- **Install** (F1): removed the `displayName` key from `plugin.json`.
  Claude Code 2.1.63 rejected it ("Unrecognized key"), so `claude plugin
  validate` and `claude plugin install` failed there. A test checks the
  manifest keys against an allow-list.
- **Own files are never code** (F2): `.donereceipt.json` and
  `.donereceipt/**` no longer count as code changes, whatever the `ignore`
  list says. A question turn with the README's old example ignore list was
  UNVERIFIED (blocked twice in enforce); now NO-CODE-CHANGE.
- **Test output** (F5): an untracked file that no edit tool touched, written
  inside a counted verify run's window and no other Bash command's window,
  is test output, not code (a suite writing `test.db`). Tracked files never
  qualify. The receipt lists such files.
- **Local git exclude** (F6): on first creation, inside a git repository,
  `.donereceipt.json` and `.donereceipt/` are added to `.git/info/exclude`
  (local, never committed, idempotent). `git add -A` no longer commits the
  config.
- **NOT-CONFIGURED** (F10): code turns in a project with no required test
  command get their own state instead of UNVERIFIED.
- **Neutral removal notice** (F8): DoneReceipt's project files removed during
  a turn (e.g. `git clean -fd`) are a notice on the receipt, not tampering.
  The accepted settings still govern.
- **Flags** (F9): no duplicate flags (one per kind and file). A module file
  with a standard-library name is flagged only when a counted
  `python -m pytest` / `python -m unittest` run would import it at start-up
  (set measured with `scripts/measure-shadow.py` on Python 3.12.3, pytest
  9.2.0). A `conftest.py` change that adds no exit-status or collection hook
  is a low note, not counted. `package.json` / `pyproject.toml` /
  `setup.cfg` / Makefile changed through Bash are compared with hashes of
  their test settings taken at turn start: `npm pkg set scripts.lint=...`
  is no longer flagged.
- **Forms** (F11): `pnpm <script>` counts for a configured `pnpm run
  <script>` (e.g. `pnpm typecheck`). `cd <subfolder> && pytest` still does
  not count for a project-root command (scope not shown to be the full
  suite); the README table now says so.
- **Fork** (F14): the SessionStart hook also matches `fork`.
- **Receipt header** shows the flag count, e.g. `VERIFIED, 2 flags`.
- **Wrong-typed hook input**: every hook input is cleaned once on entry
  (numbers in text fields become text; None, lists and dicts in text fields
  are dropped; a non-object `tool_input` becomes empty). An Edit with a
  number as `new_string` used to raise in the test-weakening check (logged,
  hook failed open); it is now analysed like any other edit.
- `.donereceipt.json.bak` and similar longer names are not DoneReceipt's
  files: writing them is not tampering.
- `donereceipt doctor` says "Pro is not installed", and checks that git
  ignores DoneReceipt's files.
- `scripts/make-public-tree.sh` and `scripts/check-public-tree.py` export
  and check a clean public tree with one neutral commit.

Behaviour changes to note: a removed config or state copy is no longer
recorded as tampering; a project with no test command is NOT-CONFIGURED.

## 0.3.0

Second fix pass (review round 2): accepted settings kept outside the
project, approved mode changes adopt only the mode, runner shadowing and
harness flags, honest matcher forms, test artifacts not counted.

## 0.2.0

Tamper evidence, allow-list matcher with pipefail, honest docs.

## 0.1.0

First build.
