# PC Monitor best practices

This is the coding-standards file CodeRabbit reads (`.coderabbit.yaml` →
`knowledge_base.code_guidelines.filePatterns`). It follows the same convention as the
owner's other repos (max4, MAX3, netsniff): one `best_practices.md` at the repo root,
because CodeRabbit guideline files only apply to their own directory and below.

How it relates to the other records:

- `ledger.md` is the record of what failed, why, and which test guards it. Each entry has
  a family tag.
- This file holds **one standing rule per ledger family**, so the reviewer checks every
  change against the classes of mistakes already made. When a new family appears in the
  ledger, add its rule here in the same PR (CLAUDE.md rules 12 and 13).
- `docs/DESIGN.md` is the design; CLAUDE.md / AGENTS.md hold the process rules.

Append only: add rules or dated notes; don't delete old ones (CLAUDE.md rule 5).

## Process rules the reviewer should enforce

1. A new or changed feature needs a section or dated *Changes* note in `docs/DESIGN.md`,
   and unit, integration or system tests as applicable, in the same PR.
2. A bug fix needs a test that fails without the fix, plus a `ledger.md` entry with a
   family tag. If the family already exists, the test should guard the whole family.
3. `ledger.md`, `docs/DESIGN.md` and this file are append-only. Flag any removed or
   rewritten line.
4. App files: `app.py` (window), `server.py` (sensor server, port 8765), `index.html`
   (dashboard page). Runtime data files (settings.json, power_log.jsonl, last_sample.json,
   icon.ico) are never committed.

## Rules by ledger family

### `page-startup`
The dashboard page must start and go live in both browser mode (`/`) and app-window mode
(`/?app=1`).
- No undefined names, duplicate keys or other mistakes ESLint catches in the page script
  (`ci/check_page_js.py --lint`).
- An error caught inside the refresh loop (`tick()` and friends) must be reported through
  `console.error`, never swallowed silently. The system test fails on any console error.
- A new card must render in `test_page_goes_live_and_renders_every_card`.
- Tests must fail fast, not hang, if port 8765 is already in use.

### `test-isolation`
Tests must not depend on the developer's machine.
- Never read the real `settings.json`, logs or `last_sample.json`. Redirect them to a temp
  folder and start from `FACTORY_SETTINGS` (`tests/conftest.py`).
- A child process started by a test must get the same reset settings.
- Wait on events (`expect_response`, polling with a deadline), not fixed sleeps.

### `ci-check-accuracy`
A CI check must not flag correct content, and must not miss what it exists to catch.
- Every rule in `ci/check_docs.py` gets a test for a clean case and a bad case
  (`tests/unit/test_check_docs.py`).
- Prose that names a dangerous pattern (for example inside a code span) is not itself
  dangerous.

### `docs-consistency`
Docs must agree with themselves and with the code.
- `docs/DESIGN.md` uses "Not yet covered" for features without CI tests (rule 3 of
  CLAUDE.md), never another wording.
- CLAUDE.md and AGENTS.md stay identical apart from their title line.
- A review finding that changes a doc is fixed by appending a dated note, not by
  rewriting the old text.

### `tooling-access`
Permissions and environment problems (GitHub, CI) are logged in the ledger with the
workaround. Don't remove a check to get around one.

## Changes
- 2026-11-29: File created. CodeRabbit was previously pointed at `ledger.md`,
  `docs/DESIGN.md`, CLAUDE.md and AGENTS.md directly. The owner's repos use a single
  root `best_practices.md` instead, so the rules from each ledger family were distilled
  here and `.coderabbit.yaml` now points at this file.
- 2026-11-29: `.coderabbit.yaml` set to `drafts: false`. The owner's rule is one CodeRabbit
  review per PR, on its first non-draft run, with no re-reviews (CLAUDE.md rule 14).
- 2026-11-29: Added rules for the new ledger families `layout-interaction` and `process`
  (below), and two more `page-startup` rules, from the "connecting…" and dragging fixes.

### `page-startup` (added 2026-11-29)
- The page must recover from a load that stalls or is cut off: the `<head>` watchdog reloads
  if `window.__pmStarted` is not set within 6 s. Keep `__pmStarted = true` as the last line of
  the main script.
- Call pywebview window methods only through `api()`, which is null until the bridge's methods
  exist. App-window tests run with both `FAKE_PYWEBVIEW` and `FAKE_PYWEBVIEW_LATE`.
- Only one `server.py` may own the port (exclusive bind). Don't reintroduce `SO_REUSEADDR`.

### `layout-interaction`
Cards and the app window must stay movable and resizable, and the automatic layout must stay
on screen.
- The automatic layout never uses more columns than fit `screen.availWidth`.
- A guard that refuses moves past a limit must allow moves that don't make things worse, so a
  layout already past the limit can still be fixed by the user.
- Layout changes need a test in the "crowded" fixture (small screen, long lists) in
  `tests/system/test_dashboard.py`, not only at the default size.

### `process`
Work on the person's PC must not disturb what they are using.
- Test windows open off screen and close themselves; test servers use `PC_MONITOR_PORT`.
- Say before restarting the live app (it clears the temperature history).
- Run `python ci/check_page_js.py` before copying `index.html` to the live install.
- 2026-11-29: Added rules for the families `instance-control` and `input-validation`, and one
  more `page-startup` rule, from the CodeRabbit review of PR #2.

### `page-startup` (added 2026-11-29, PR #2 review)
- Every request awaited before the first update (`/api/settings`, `/api/history`) has a
  timeout, so a server that never answers cannot keep the page on "connecting…".
- The main script reaches the `<head>` helpers through `window.` (`window.pmLog`), so ESLint's
  `no-undef` passes for each script on its own.

### `instance-control`
- Anything that stops processes matches the script Python actually runs
  (`instances.script_of`), never any argument on the command line.
- Rename or delete a file other copies may hold open (`debug.log`) only after they have
  exited, close this process's own handle first, and log a failure instead of ignoring it.

### `input-validation`
- Check a request's declared size (`Content-Length`) is within 0..cap before reading the
  body; a negative length makes `read()` read to the end of the stream.
- Every POST endpoint keeps the same-origin check.
