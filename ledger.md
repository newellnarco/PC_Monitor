# Ledger

A running record of every failure (bugs, regressions, CI breaks, process mistakes) so that the
same mistake isn't made twice. **Read this before starting any change.**

**Append only.** Never delete or rewrite an entry. If a later finding changes an entry, add a
new dated entry that refers back to it.

Each entry has: date, **family** (the class of failure), what failed, root cause, fix, the
test that now guards it, and the lesson.

**Families.** Tag every entry with a family from the list below, or add a new family here
(append only). When a failure becomes a test, first read the other entries in the same family
and write a test that guards the whole family where you can, not just this one bug. Then
record that family-level test next to the family.

| Family | What it covers | Family-level guard |
|---|---|---|
| `page-startup` | The dashboard script fails to start or stalls: syntax errors, runtime errors during load, a missing element, a failed first fetch, app-window-only breakage. The page sits on "connecting…" or cards are missing. | `node --check` in the lint job. `tests/system/test_dashboard.py::test_page_goes_live_and_renders_every_card`, which runs in both browser and app-window mode and fails on any script error, any missing or collapsed card, or a status that never goes live. |
| `tooling-access` | CI, GitHub or environment permissions block the workflow. | None yet (process: see entries). |
| `layout-interaction` | Card moves and resizes, window resizing and the automatic layout stop working or put cards off screen. | `tests/system/test_dashboard.py` "crowded" fixture tests: layout never wider than the screen; cards and window still drag and resize when the cards overflow. |
| `process` | Working practices that cost the person time or data (test windows on their screen, restarts of the live app). | None (see entries). |
| `instance-control` | Finding, stopping or coordinating with other running copies of the app, and files they hold open. | `tests/unit/test_instances.py`, `tests/unit/test_log_rotation.py`, integration `test_second_server_on_the_same_port_refuses_to_start`. |
| `input-validation` | Request data that reaches the server unchecked (sizes, types, origins). | integration `test_negative_content_length_is_refused`, `test_post_from_other_origin_is_forbidden`, settings validation unit tests. |

---

## 2026-11-29: Dashboard stuck on "connecting…" after the Memory card change
- **Family:** `page-startup`
- **What failed:** After commit 73035a5 (Memory card and adjustable list lengths) was pushed
  straight to main and the app was relaunched, the window stayed on "connecting…" with only an
  empty Temperature card. The page script never got going in the app window. The server itself
  was fine.
- **Root cause:** Still being investigated in the fix PR from the "Add RAM card with top apps"
  work. That PR will add a dated entry below with the confirmed cause and fix.
- **Guarding tests (added here):**
  `tests/system/test_dashboard.py::test_page_goes_live_and_renders_every_card` (browser and
  app-window variants) fails if the status never reaches "live", if any card doesn't render or
  if the page throws a script error. The lint job's `node --check` of the page script fails on
  syntax errors. The fix PR must add a test that fails without its fix.
- **Lesson:** The change went to main without any automated check that the page still loads, and
  without running in app-window mode (`?app=1`). From now on every change goes through a PR,
  and CI loads the page in both modes.

## 2026-11-29: Pull request creation refused by GitHub
- **Family:** `tooling-access`
- **What failed:** The cloud session could push branches, but creating the PR returned
  "403 Resource not accessible by integration".
- **Root cause:** The Claude GitHub integration lacked pull-request permission on the repo. The
  owner updated the permission.
- **Fix:** Permissions updated, and the PR was created on retry.
- **Lesson:** If PR creation gets a 403, push the branch anyway and give the owner the compare
  link. Don't push to main as a workaround.

## 2026-11-29: Review found two ways a broken page could still pass the tests
- **Family:** `page-startup`
- **What failed (near miss, found in review):** CodeRabbit pointed out two gaps in the first
  smoke test. (1) `tick()` wraps each update in `try/catch`. If a later call such as
  `checkDirty()` throws (for example a misspelt or removed function), the status has already
  been set to "live", so neither the status check nor the `pageerror` listener sees it.
  (2) If something else was already serving port 8765, the test would have checked that server
  instead of this checkout's.
- **Root cause:** The page-level checks only see errors that escape to the window. Errors caught
  inside the page are invisible to them. The test also trusted whatever answered on the port.
- **Fix / guarding tests:** The lint job now runs ESLint (`no-undef` and related rules) on the
  page script through `ci/check_page_js.py --lint`. It catches undefined names at build time
  whether or not the page would swallow them. I confirmed it fails on `checkDirtyy()` inside
  `tick()`. The system-test fixture fails in CI (and skips locally) if port 8765 is already
  in use before it starts its own `server.py`.
- **Family-level guard (addition to the table above):** `page-startup` now also has ESLint
  `no-undef` on the page script in the lint job.
- **Lesson:** A test that watches for uncaught errors misses errors the code catches itself.
  Pair runtime checks with static analysis for the same family.

## 2026-11-29: Docs check flagged our own design doc (false positive)
- **Family:** `ci-check-accuracy` (new: a CI check that blocks good changes or lets bad ones through)
- **What failed:** The first version of `ci/check_docs.py` treated any appearance of
  `javascript:` as active content, so it failed `docs/DESIGN.md` for a sentence that *describes*
  the check.
- **Root cause:** The pattern matched the bare word instead of only places where a link would
  actually run it.
- **Fix:** Active-content patterns now match only real link targets (`](javascript:`,
  `href=`/`src=` attributes, reference definitions), event-handler attributes inside HTML tags,
  and script/iframe/object/embed tags. Text inside Markdown code spans is ignored.
- **Guarding tests:** `tests/unit/test_check_docs.py::test_clean_docs_pass` (prose mentioning
  `javascript:` and `onload=` passes) plus `test_bad_docs_fail` (real `href="javascript:…"`,
  `onerror=` and `[x](javascript:…)` still fail).
- **Family-level guard:** Each CI check script gets both "must pass" and "must fail" unit tests,
  and every new check is run against the repo's own files before it's pushed.
- **Lesson:** Run a new checker against the real repo before relying on it.

## 2026-11-29: Tests depended on the developer's own saved settings
- **Family:** `test-isolation` (new: tests whose result depends on local files, saved
  preferences, timing or other state outside the test)
- **What failed (found in review, reproduced):** `server.py` loads `settings.json` when it's
  imported. The `srv` fixture copied those loaded values as its "defaults", and the sampler
  child process kept them. With a saved `{"interval": 60, "top_procs": 9}` on the PC, 4 tests
  failed: `test_settings_get_includes_choices`, `test_settings_post_validates_and_persists`,
  `test_post_from_other_origin_is_forbidden` and `test_sampler_snapshot_and_issues`. CI has no
  `settings.json`, so it would have stayed green while local runs failed. The system tests also
  waited a fixed 500 ms for saves to finish, which could have been flaky on a slow runner.
- **Root cause:** Fixtures took their baseline from the module's live state instead of fixed
  values, and the browser tests waited a guessed time instead of waiting for the save itself.
- **Fix:** `tests/conftest.py` defines `FACTORY_SETTINGS` explicitly. The sampler child resets
  its settings before starting. The system tests wait for each settings POST to finish and check
  that it succeeded (`page.expect_response`).
- **Guarding tests:** `tests/unit/test_server_logic.py::test_fixture_starts_from_factory_defaults_not_saved_settings`.
  I reran the whole suite with a non-default `settings.json` in the repo folder, and it passes.
- **Family-level guard:** Fixtures use explicit values, never copies of state loaded at import.
  Data files are redirected to a temp folder. System tests run the server from a temp copy. Waits
  are on events, never fixed sleeps. Before pushing, run the suite once with a non-default
  `settings.json` present.
- **Lesson:** A test that passes in CI but fails on the developer's PC is still a broken test.

## 2026-11-29: Follow-up on errors `tick()` catches (see the "two ways" entry above)
- **Family:** `page-startup`
- **What's still open:** ESLint catches undefined names, but other run-time errors inside
  `tick()` (for example a property read on `null`) are still caught and dropped without a trace,
  as review pointed out.
- **Done in this PR:** The system tests now also fail on any `console.error` from the page
  (except the browser's own "Failed to load resource" network lines). I checked this with a
  `null.x` inside `tick()` plus `console.error(e)` in its `catch`: the test failed with the
  TypeError and the line number.
- **Still to do (page change, left to the "connecting…" fix PR to avoid clashing edits to
  `index.html`):** make `tick()`'s `catch` call `console.error(e)` (and write to the planned
  debug.log). Once it does, the existing system tests guard the whole class.

## 2026-11-29: "connecting…" confirmed cause and fix (follows the first entry above)
- **Family:** `page-startup`
- **What failed:** See the first entry. Reproduced on the PC with a debug log: on a cold start
  the app window's page was still in `readyState "loading"` 6 s after it began, so the main
  script at the end of the body never ran (no menu bar, cards stacked, "connecting…"). The
  server answered normally. Most launches were fine, so it was intermittent.
- **Root cause:** Nothing on the page could recover from a load that stalls or is cut off, and
  nothing logged it. Three faults made such loads likely or hid them:
  1. Two `server.py` copies could hold port 8765 at once (Python sets `SO_REUSEADDR`, which on
     Windows lets a second process bind a busy port), so requests went to either at random.
  2. Relaunching the app opened a second window beside the old one instead of replacing it.
  3. The page called pywebview's window methods before pywebview had attached them
     (`api().resize is not a function`), and `tick()` swallowed its errors.
- **Fix:** A watchdog in `<head>` reloads the page if the main script hasn't started within 6 s
  and logs why. `server.py` binds the port exclusively and a second copy exits. `app.py` stops
  earlier copies (window and server) from its own folder before starting. `debug.log` collects
  server, app and page errors. The page waits for the bridge's methods. `tick()` reports
  failures with `console.error`.
- **Guarding tests:** system `test_page_recovers_when_its_main_script_never_arrives` (browser,
  app window, late bridge: fails without the watchdog), `test_page_goes_live_and_renders_every_card[app-window-late-bridge]`
  (fails on the bridge timing), `test_page_goes_live_when_a_reading_is_missing`,
  `test_startup_script_error_is_written_to_debug_log`; integration
  `test_second_server_on_the_same_port_refuses_to_start` (fails with `SO_REUSEADDR`),
  `test_page_messages_reach_debug_log`; unit `tests/unit/test_instances.py`.
- **Family-level guard (addition to the table above):** the `FAKE_PYWEBVIEW_LATE` stand-in runs
  every "goes live" check with the real pywebview's late bridge, and the cut-off-load test
  covers any cause of the main script not arriving or not starting.
- **Lesson:** Make the page able to recover and say why, rather than only preventing the one
  cause you found. Intermittent startup faults need a log on the user's machine.

## 2026-11-29: A generated edit put a raw line break inside a JavaScript string
- **Family:** `page-startup`
- **What failed:** While adding the watchdog, a Python script that edited `index.html` wrote
  `'\\n'` inside a non-raw string, which became a real line break inside a JS string literal.
  The `<head>` script then failed to parse. It was copied to the live install before any check
  ran. The same slip happened again in a test file and was caught by ruff.
- **Root cause:** Escape sequences pass through two languages (Python, then JS). Nothing ran the
  page-script syntax check before deploying to the PC.
- **Fix:** Replaced the string. `ci/check_page_js.py` (node --check, ESLint) catches it.
- **Lesson:** Run `python ci/check_page_js.py` before copying `index.html` to the live install,
  not only in CI. Prefer the Edit tool over generated edits for strings containing escapes.

## 2026-11-29: Cards and the app window could not be dragged or resized
- **Family:** `layout-interaction` (new: card moves/resizes, window resize and the automatic
  layout stop working or put cards off screen)
- **What failed:** In the app window, dragging or resizing cards did nothing, and the window
  could not be resized narrower.
- **Root cause:** The automatic layout added columns until the cards fitted the screen's height,
  with no limit on width. With the Memory card (one more card) and a long Events list it needed
  more columns than fit, so the cards were wider than the screen. The drag guard undoes any move
  that leaves the cards bigger than the screen, so it undid every move. The window's minimum
  width was capped at the full screen width, so the window could not shrink either.
- **Fix:** The automatic layout never uses more columns than fit the screen's width; if the
  cards are still too tall the graph shrinks and, as a last resort, the window scrolls. The
  drag guard only undoes a move that makes the cards wider than before, or taller than the
  screen while they still fit it.
- **Guarding tests:** system `test_automatic_layout_is_never_wider_than_the_screen` and
  `test_cards_and_window_can_be_dragged_and_resized_when_cards_overflow`, run on a small screen
  with a long Events list. Both failed before the fix.
- **Family-level guard:** the "crowded" fixture (small screen, long lists) is the place to add
  any further layout checks. Card dragging and resizing are no longer "not covered" in F11.
- **Lesson:** A guard that rejects any state over a limit must allow moves that don't make it
  worse, or it locks the user out once the limit is passed for another reason. Adding a card
  changes the layout's limits, so test the layout with more content than the default.

## 2026-11-29: Test windows and server restarts on the person's PC
- **Family:** `process`
- **What failed:** While reproducing the fault, test pywebview windows titled "probe" appeared
  on the person's screen, and the live server was restarted several times, clearing the
  temperature history.
- **Fix / lesson:** Run test windows off screen and close them, test servers on another port
  (`PC_MONITOR_PORT`), and say before restarting the live app.

## 2026-11-29: Design doc gap wording didn't match its own rule (review finding)
- **Family:** `docs-consistency` (new: project docs that contradict their own rules or each other)
- **What failed:** `docs/DESIGN.md` said "Tests: none yet" for F7 and F9. The rule in CLAUDE.md
  says gaps are listed as "Not yet covered".
- **Fix:** A dated note in DESIGN.md marks F7 and F9 as Not yet covered. The old lines stay,
  because the file is append-only.
- **Guarding check:** CodeRabbit now reads CLAUDE.md, DESIGN.md and this ledger as code
  guidelines (`.coderabbit.yaml`).
- **Lesson:** When a rule names an exact form, use that form.

## 2026-11-29: CodeRabbit findings index for PR #1 (kept in sync with this ledger)
Every CodeRabbit finding gets a ledger entry (or "not valid", with the reason), and every
ledger entry from a review links back to its finding. Later PRs append their own index entry.

| CodeRabbit finding (PR #1) | Valid? | Ledger entry | Family |
|---|---|---|---|
| [tick() swallows runtime errors](https://github.com/newellnarco/PC_Monitor/pull/1#discussion_r4733021619) | Yes. ESLint guard added; logging belongs to the fix PR | "Review found two ways…" + "Follow-up on errors tick() catches" | `page-startup` |
| [Fail fast when port 8765 is in use](https://github.com/newellnarco/PC_Monitor/pull/1#discussion_r4733021617) | Yes, fixed | "Review found two ways…" | `page-startup` |
| [Fixtures copy saved user settings](https://github.com/newellnarco/PC_Monitor/pull/1#discussion_r4733053599) | Yes, reproduced and fixed | "Tests depended on the developer's own saved settings" | `test-isolation` |
| [Sampler child keeps saved interval](https://github.com/newellnarco/PC_Monitor/pull/1#discussion_r4733053607) | Yes, reproduced and fixed | same | `test-isolation` |
| [Fixed sleeps before reading settings](https://github.com/newellnarco/PC_Monitor/pull/1#discussion_r4733053611) | Yes, fixed | same | `test-isolation` |
| F7/F9 "Tests: none yet" wording (review body) | Yes, fixed by appending | "Design doc gap wording…" | `docs-consistency` |

## 2026-11-29: CodeRabbit was pointed at the wrong documents
- **Family:** `docs-consistency`
- **What failed:** `.coderabbit.yaml` listed `ledger.md`, `docs/DESIGN.md`, CLAUDE.md and
  AGENTS.md as guideline files. The owner noticed CodeRabbit uses a different document.
- **Root cause:** the owner's other repos (max4, MAX3, netsniff) give CodeRabbit one
  repo-root `best_practices.md`, holding a rule per failure class, and keep the failure
  ledger separate. This repo didn't follow that convention.
- **Fix:** added `best_practices.md` with one rule per ledger family, and rewrote
  `.coderabbit.yaml` to the fleet standard pointing at it alone. `best_practices.md` is now
  a required, append-only doc in `ci/check_docs.py`. CLAUDE.md/AGENTS.md rule 13: a new
  family goes into both files in the same PR.
- **Guarding test:** `tests/unit/test_check_docs.py` (deleting or rewriting
  `best_practices.md` fails the docs check), and
  `test_every_ledger_family_has_a_best_practices_rule`.
- **Lesson:** before wiring a tool, check how the owner's other repos already wire it.

## 2026-11-29: PR #2 CI failed on ESLint `no-undef` for `pmLog`
- **Family:** `page-startup`
- **What failed:** The lint job failed: `'pmLog' is not defined` (3 places) in the main page
  script. `pmLog` is set on `window` by the `<head>` script, and ESLint checks each script on
  its own, so it can't see that.
- **Root cause:** I ran `node --check` locally but not `--lint` (npx would not install ESLint
  without confirmation), so the gap only showed in CI.
- **Fix:** the main script calls `window.pmLog(...)`.
- **Guarding test:** the existing lint job (`ci/check_page_js.py --lint`).
- **Lesson:** run the same lint CI runs before pushing; if a tool won't install locally, say
  so rather than treating the check as passed.

## 2026-11-29: PR #2 startup requests could hang the page before updates started
- **Family:** `page-startup`
- **Review:** [CodeRabbit](https://github.com/newellnarco/PC_Monitor/pull/2#discussion_r4733192124)
- **What failed:** the page awaited `/api/settings` and `/api/history` before starting
  `tick()`. A server that accepted those requests but never answered left the page on
  "connecting…", and the watchdog didn't help because the script itself had started.
- **Fix:** both requests time out after 5 s (`AbortSignal.timeout`); the existing catch logs
  it and the updates start anyway.
- **Guarding test:** system `test_page_goes_live_when_startup_requests_never_answer`.
- **Lesson:** "the script started" is not "the page is live". Every await on the way to the
  first update needs a bound.

## 2026-11-29: PR #2 earlier-copy detection matched arguments, not the script run
- **Family:** `instance-control` (new: finding, stopping or coordinating with other running
  copies of the app, and the files they hold open)
- **Review:** [CodeRabbit](https://github.com/newellnarco/PC_Monitor/pull/2#discussion_r4733192132)
- **What failed:** `runs_our_script` looked at every command-line argument, so
  `python other.py C:\...\server.py` counted as our server and would have been stopped.
- **Fix:** `instances.script_of()` finds the script Python actually runs: skips options (and
  the values of `-W`, `-X`, `--check-hash-based-pycs`), returns nothing for `-c`/`-m`, and
  ignores arguments after the script.
- **Guarding test:** unit `test_arguments_after_another_script_are_not_matched`,
  `test_module_and_command_runs_are_not_scripts`, `test_options_with_values_before_the_script`.
- **Lesson:** anything that stops processes must match exactly what they run.

## 2026-11-29: PR #2 debug.log rotation ran while the log was still open
- **Family:** `instance-control`
- **Review:** [CodeRabbit](https://github.com/newellnarco/PC_Monitor/pull/2#discussion_r4733192117)
- **What failed:** `app.py` renamed an over-size `debug.log` at import, before stopping the
  earlier copies that still had it open. On Windows that rename fails, and the error was
  ignored, so the log kept growing.
- **Fix:** `rotate_log()` runs after `stop_previous()`, closes this process's own handler,
  renames, reopens, and logs a warning if the rename still fails.
- **Guarding test:** unit `tests/unit/test_log_rotation.py`.
- **Lesson:** on Windows, rename or delete a shared file only after everything holding it has
  let go, and never swallow the failure.

## 2026-11-29: PR #2 negative Content-Length bypassed the body cap
- **Family:** `input-validation` (new: request data from the page or anything else that
  reaches the server unchecked)
- **Review:** [CodeRabbit](https://github.com/newellnarco/PC_Monitor/pull/2#discussion_r4733192140)
- **What failed:** `/api/log` capped the read with `min(length, 20000)`, but a length of -1
  made `read(-1)` read to the end of the stream. `/api/settings` had the same pattern
  (found while fixing the first, same family).
- **Fix:** both endpoints answer 400 to a length outside 0..cap before reading.
- **Guarding test:** integration `test_negative_content_length_is_refused` (both endpoints).
- **Lesson:** check a declared size before using it; a cap on a value is not a cap on what
  gets read.

## 2026-11-29: CodeRabbit findings index for PR #2
| CodeRabbit finding (PR #2) | Valid? | Ledger entry | Family |
|---|---|---|---|
| [Rotate debug.log only after earlier copies release it](https://github.com/newellnarco/PC_Monitor/pull/2#discussion_r4733192117) | Yes, fixed | "debug.log rotation ran while the log was still open" | `instance-control` |
| [Bound the startup fetches](https://github.com/newellnarco/PC_Monitor/pull/2#discussion_r4733192124) | Yes, fixed | "startup requests could hang the page" | `page-startup` |
| [Match the executed script, not later arguments](https://github.com/newellnarco/PC_Monitor/pull/2#discussion_r4733192132) | Yes, fixed | "earlier-copy detection matched arguments" | `instance-control` |
| [Reject negative lengths before reading](https://github.com/newellnarco/PC_Monitor/pull/2#discussion_r4733192140) | Yes, fixed (and the same bug in `/api/settings`) | "negative Content-Length bypassed the body cap" | `input-validation` |

## 2026-11-29: Ledger ids and fleet fields adopted (format note)
From here on, each new entry also gets a stable id, `PCM-<FAMILY>-NNN` (never reused), and
the fields the owner's other repos use in `KNOWN_FAILURE_PATTERNS.md`: **Discovered**,
**Symptom**, **Root cause**, **Prevention** (the test that guards it). Older entries keep
their text (append only) and get ids in this index:

| Id | Entry |
|---|---|
| PCM-PAGE-001 | Dashboard stuck on "connecting…" after the Memory card change |
| PCM-TOOL-001 | Pull request creation refused by GitHub |
| PCM-PAGE-002 | Review found two ways a broken page could still pass the tests |
| PCM-CICHECK-001 | Docs check flagged our own design doc (false positive) |
| PCM-ISO-001 | Tests depended on the developer's own saved settings |
| PCM-PAGE-003 | Follow-up on errors `tick()` catches |
| PCM-DOCS-001 | Design doc gap wording didn't match its own rule |
| PCM-DOCS-002 | CodeRabbit was pointed at the wrong documents |
| PCM-GIT-001 | Commit made with a partial set of staged files (below) |

Scopes: PAGE = `page-startup`, TOOL = `tooling-access`, CICHECK = `ci-check-accuracy`,
ISO = `test-isolation`, DOCS = `docs-consistency`, GIT = `commit-hygiene`.

## 2026-11-29: PCM-GIT-001 — commit made with a partial set of staged files
- **Family:** `commit-hygiene` (new family: what goes into a commit isn't what was meant)
- **Discovered:** 2026-11-29, PR #1, commit a2ab7e3.
- **Symptom:** a commit meant to carry the whole CodeRabbit change held only
  `best_practices.md`. The config, docs check and tests landed in a second commit.
- **Root cause:** files were staged with `git add -A`, then a `git stash` / `git stash apply`
  round trip unstaged them before the commit. Nothing checked what was staged.
- **Fix:** a follow-up commit (869f351). New rule (CLAUDE.md rule 15, from the fleet): stage
  files by name, never `git add -A`, `git add .` or `git commit -a`, and read
  `git status` and `git diff --cached --stat` before every commit.
- **Prevention:** process rule only. CI can't see local staging; each commit's own CI run is
  the backstop. Recorded as "Not yet covered" in docs/DESIGN.md F16.
- **Lesson:** check the staged set right before committing, every time.

| Family (added 2026-11-29) | What it covers | Family-level guard |
|---|---|---|
| `commit-hygiene` | A commit or push doesn't contain what was meant: missing or extra files, unintended deletions. | Process: stage by name, check `git diff --cached` (CLAUDE.md rule 15). |

## 2026-11-29: Ids for the entries PR #2 added (continues the id index above)
| Id | Entry |
|---|---|
| PCM-PAGE-004 | "connecting…" confirmed cause and fix |
| PCM-PAGE-005 | A generated edit put a raw line break inside a JavaScript string |
| PCM-LAYOUT-001 | Cards and the app window could not be dragged or resized |
| PCM-PROC-001 | Test windows and server restarts on the person's PC |
| PCM-PAGE-006 | PR #2 CI failed on ESLint `no-undef` for `pmLog` |
| PCM-PAGE-007 | PR #2 startup requests could hang the page before updates started |
| PCM-INST-001 | PR #2 earlier-copy detection matched arguments, not the script run |
| PCM-INST-002 | PR #2 debug.log rotation ran while the log was still open |
| PCM-INPUT-001 | PR #2 negative Content-Length bypassed the body cap |

Scopes added: LAYOUT = `layout-interaction`, PROC = `process`, INST = `instance-control`,
INPUT = `input-validation`.

## 2026-11-29: PCM-CICHECK-002 — title check missed CodeRabbit's own skip keywords
- **Family:** `ci-check-accuracy`
- **Discovered:** 2026-11-29, CodeRabbit review of PR #3
  ([r4733567586](https://github.com/newellnarco/PC_Monitor/pull/3#discussion_r4733567586)).
- **Symptom:** a code PR titled `fix: update docs: examples` or `[skip review] update server`
  passed the new title check, yet CodeRabbit would skip it.
- **Root cause:** the check used its own anchored regex, while CodeRabbit matches
  `ignore_title_keywords` anywhere in the title, case-insensitively. Two lists that can drift.
- **Fix:** `ci/check_docs.py` reads `ignore_title_keywords` from `.coderabbit.yaml` and uses the
  same containment match (plus the `docs:` prefix rule).
- **Prevention:** `test_title_with_configured_skip_keyword_on_code_change_fails` (4 titles),
  `test_skip_keyword_title_ok_on_docs_only_change`,
  `test_repo_title_check_reads_the_real_coderabbit_keywords`. Mutation-checked: with keyword
  matching removed, 4 tests fail.
- **Lesson:** a check that mirrors another tool's rule reads that tool's config, not a copy.

## 2026-11-29: PCM-CICHECK-003 — title check didn't re-run when the title changed
- **Family:** `ci-check-accuracy`
- **Discovered:** 2026-11-29, CodeRabbit review of PR #3
  ([r4733567584](https://github.com/newellnarco/PC_Monitor/pull/3#discussion_r4733567584)).
- **Symptom:** editing a PR's title, or readying a draft, didn't re-run CI, so a title changed
  to `docs:` after CI passed would skip review with CI still green.
- **Root cause:** the workflow used the default `pull_request` activities, which leave out
  `edited` and `ready_for_review`.
- **Fix:** `.github/workflows/ci.yml` lists `opened, synchronize, reopened, edited,
  ready_for_review`.
- **Prevention:** `test_ci_reruns_on_title_edit_and_ready_for_review`. Mutation-checked: with the
  two activities removed, the test fails.
- **Lesson:** a check on event data (a title) needs the events that change that data.

## 2026-11-29: CodeRabbit findings index for PR #3
| CodeRabbit finding (PR #3) | Valid? | Ledger entry | Family |
|---|---|---|---|
| [Match the reviewer's configured title filters](https://github.com/newellnarco/PC_Monitor/pull/3#discussion_r4733567586) | Yes, fixed | PCM-CICHECK-002 | `ci-check-accuracy` |
| [Run title validation when the PR title changes](https://github.com/newellnarco/PC_Monitor/pull/3#discussion_r4733567584) | Yes, fixed | PCM-CICHECK-003 | `ci-check-accuracy` |

## 2026-11-29: PCM-CICHECK-004 — title check passed when it couldn't read CodeRabbit's config
- **Family:** `ci-check-accuracy`
- **Discovered:** 2026-11-29, CodeRabbit follow-up on PR #3
  ([r4733578125](https://github.com/newellnarco/PC_Monitor/pull/3#discussion_r4733578125)).
- **Symptom:** with `.coderabbit.yaml` missing or unreadable, the keyword list came back empty,
  so `[skip review] update server` on a code change passed.
- **Root cause:** "could not read" collapsed into "no keywords" (fleet class F-STATUS-001,
  "could not look" reported as an answer).
- **Fix:** `review_skip_keywords()` returns `None` when the config can't be read, and the title
  check fails with an error naming the file.
- **Prevention:** `test_title_check_fails_closed_without_coderabbit_config`. Mutation-checked:
  returning an empty list again fails the test.
- **Lesson:** an unreadable input is an error, never an empty answer.

| CodeRabbit finding (PR #3, continued) | Valid? | Ledger entry | Family |
|---|---|---|---|
| [Config read failure must fail the title check](https://github.com/newellnarco/PC_Monitor/pull/3#discussion_r4733578125) | Yes, fixed | PCM-CICHECK-004 | `ci-check-accuracy` |

## 2026-11-29: PCM-LAYOUT-002 — PR #2's drag fix missed the saved layout (the earlier fix guessed wrong)
- **Family:** `layout-interaction`
- **Discovered:** 2026-11-29, the person after PR #2: "resizing is still not working on cards
  or window, or moving".
- **Symptom:** in the app window, cards could not be moved or resized, the window could not be
  resized, and the temperature card's resize corner could not be reached.
- **Root cause:** PCM-LAYOUT-001 was diagnosed in a browser with a pywebview stand-in and the
  *automatic* layout. The person's app uses a *saved manual* layout (their `settings.json`):
  1840 px wide on a 1641 CSS px screen (1920 px at 117 %). PR #2 capped only the automatic
  layout, so the saved one stayed wider than the screen. The window's minimum size was then the
  whole screen, the right-hand cards (and the graph's corner at x = 1840) were off screen, and
  moves were refused. Reproduced this time in the real pywebview window (WebView2 over its
  DevTools port) with the person's saved layout.
- **Fix:** a saved layout wider than the screen is not used in the app window; the automatic
  layout takes over, it is logged, and Save offers to keep it.
- **Prevention:** `test_saved_layout_wider_than_the_screen_is_replaced` (stand-in, also checks
  the graph's corner is on screen) and the new real-window tests
  `tests/system/test_app_window.py` (`test_real_window_cards_fit_the_screen`,
  `test_real_window_resizes_and_cards_move`), which start the real `app.py` with the person's
  saved layout. Mutation-checked: with the old `index.html`, the stand-in test and both
  real-window tests fail.
- **Lesson:** reproduce a UI bug in the real app with the person's own saved state before
  declaring it fixed. A stand-in browser with default settings tested a different situation.

## 2026-11-29: PCM-LAYOUT-003 — cards could be resized smaller than their content
- **Family:** `layout-interaction`
- **Discovered:** 2026-11-29, the person: "allows me to make the card smaller than it can show
  without scrolling and cards don't dynamically adjust", with a screenshot of Power, Network and
  Fans showing scrollbars and overlapping numbers.
- **Symptom:** a card could be dragged down to 200 x 70 px. Its content then scrolled inside it
  or ran together, and a card with a chosen height did not grow when its content did.
- **Root cause:** the resize handle allowed any size above 200 x 70, and a chosen height was a
  fixed height with `overflow:auto`, so content that didn't fit scrolled.
- **Fix:** cards are at least 300 px wide (the width every card is designed for). A chosen
  height is a minimum (`min-height`), so a card always grows to fit its content and the layout
  pushes neighbours down. Only the graph card has a fixed height, at least 240 px. Saved
  layouts with smaller cards are shown at the minimum.
- **Prevention:** `test_cards_never_get_smaller_than_their_content` (shrinks every card as far
  as it goes, then checks for content cut off, scrollbars and clipped numbers),
  `test_saved_layout_with_tiny_cards_is_shown_in_full` (a saved layout of 150 x 40 cards and a
  long Events list), `test_graph_card_resizes`, and the no-scrollbar check in the real-window
  test. Mutation-checked: with the old `index.html`, the first two fail.
- **Lesson:** a size limit has to come from the content, not a fixed small number.

| Id | Entry |
|---|---|
| PCM-LAYOUT-002 | PR #2's drag fix missed the saved layout |
| PCM-LAYOUT-003 | Cards could be resized smaller than their content |

## 2026-11-29: PCM-PROC-002 — the real-window test opened its window on the person's desktop
- **Family:** `process`
- **Discovered:** 2026-11-29, CodeRabbit review of PR #4
  ([r4733793439](https://github.com/newellnarco/PC_Monitor/pull/4#discussion_r4733793439)).
- **Symptom:** `tests/system/test_app_window.py` saved the test window at (40, 40), so a local
  run put a PC Monitor window on the person's screen.
- **Fix:** the test window is saved at x = -4000 (off every screen).
- **Prevention:** best_practices `process` rule; reviewed in code. Not testable in CI.
- **Lesson:** the PCM-PROC-001 rule applies to every new test that opens a window.

## 2026-11-29: PCM-ISO-002 — real-window test could test another install, and leaked its server
- **Family:** `test-isolation`
- **Discovered:** 2026-11-29, CodeRabbit review of PR #4
  ([r4733793447](https://github.com/newellnarco/PC_Monitor/pull/4#discussion_r4733793447),
  [r4733793454](https://github.com/newellnarco/PC_Monitor/pull/4#discussion_r4733793454)).
- **Symptom:** if port 8796 already had a PC Monitor server, `app.py` would reuse it and the
  test would check that install's data. If the window failed to open, the server the app had
  started was left running.
- **Fix:** the fixture fails (CI) or skips (locally) when the app or DevTools port is in use,
  and stops every process from its temp folder in a `finally`, on success or failure. On a
  failed start it now prints the app's output and its debug.log.
- **Prevention:** the same fixture pattern as `tests/system/test_dashboard.py::server`.
- **Lesson:** a fixture that starts processes cleans them up in `finally`, not after `yield`.

## 2026-11-29: PCM-ISO-003 — fixed sleeps in new system tests
- **Family:** `test-isolation`
- **Discovered:** 2026-11-29, CodeRabbit review of PR #4
  ([r4733793460](https://github.com/newellnarco/PC_Monitor/pull/4#discussion_r4733793460)).
- **Symptom:** three new tests waited a fixed 0.3 to 2.5 s before asserting, which is slow and
  can be too short on a busy runner.
- **Fix:** each waits for the condition it then checks, with a deadline. The real-window
  fixture waits until the board's size stops changing instead of 1.5 s.
- **Lesson:** the `test-isolation` rule already said this; check new tests against it.

## 2026-11-29: PCM-PAGE-008 — the escaped-newline slip again (PCM-PAGE-005), this time in a test
- **Family:** `page-startup` (same mistake as PCM-PAGE-005)
- **Symptom:** a generated edit to `tests/system/test_app_window.py` turned `"\n"` into a real
  line break inside a Python string. ruff caught it before commit.
- **Lesson:** PCM-PAGE-005's lesson holds: use the Edit tool, not generated edits, for any
  string containing escapes. Recorded so the repeat is visible.

## 2026-11-29: CodeRabbit findings index for PR #4
| CodeRabbit finding (PR #4) | Valid? | Ledger entry | Family |
|---|---|---|---|
| [Open the test window off screen](https://github.com/newellnarco/PC_Monitor/pull/4#discussion_r4733793439) | Yes, fixed | PCM-PROC-002 | `process` |
| [Reject occupied test ports](https://github.com/newellnarco/PC_Monitor/pull/4#discussion_r4733793447) | Yes, fixed | PCM-ISO-002 | `test-isolation` |
| [Clean up the server when startup fails](https://github.com/newellnarco/PC_Monitor/pull/4#discussion_r4733793454) | Yes, fixed | PCM-ISO-002 | `test-isolation` |
| [Replace fixed sleeps with condition waits](https://github.com/newellnarco/PC_Monitor/pull/4#discussion_r4733793460) | Yes, fixed | PCM-ISO-003 | `test-isolation` |

## 2026-11-29: PCM-ISO-004 — real-window test couldn't reach the window's DevTools port in CI
- **Family:** `test-isolation`
- **Discovered:** 2026-11-29, CI on PR #4 (twice; the second run printed the app's debug.log).
- **Symptom:** on GitHub's Windows runner the app window opened and the page started
  ("page started (app window)" in debug.log), but no DevTools target appeared, so the
  real-window tests errored. Locally they passed.
- **Root cause:** the test asked for the DevTools port with the `WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS`
  environment variable, but pywebview sets WebView2's browser arguments itself, which replaces
  that variable. It happened to work on this PC's WebView2 version, not on the runner's.
- **Fix:** `app.py` sets pywebview's own `REMOTE_DEBUGGING_PORT` setting from
  `PC_MONITOR_DEBUG_PORT` (unset in normal use), and the test uses that.
- **Prevention:** the real-window tests themselves, now in CI.
- **Lesson:** hook into the tool's own setting, not an environment variable it may override.

## 2026-11-30: PCM-LAYOUT-004 — a dragged card snapped back, or wouldn't move at all (third miss in this family)
- **Family:** `layout-interaction` (after PCM-LAYOUT-001, -002 and -003)
- **Discovered:** 2026-11-30, the person after PR #4: "moving cards let me start to move it or
  not let me at all and then it snaps back".
- **Symptom:** a card could be picked up, but after release (or on the next 1-second update)
  it slid back up and left. Some drags didn't move the card at all.
- **Root cause:** two rules from the original manual-layout design, which earlier fixes kept:
  (1) after every move and on every update, every card except the one being dragged slid up
  and left until it met a neighbour or the edge, so once released, the dropped card slid back
  into the gap it came from; (2) a move that made the cards wider than the screen, or taller
  while they still fit, was undone outright instead of being limited. PR #2 and PR #4 fixed
  what made the guard fire, not the guard and the sliding themselves.
- **Fix:** cards stay where they are dropped (10 px grid). Only overlap moves another card,
  straight down below the one it would overlap. Moves and resizes are clamped to the screen's
  width instead of refused, and the dropped card keeps priority while the layout settles.
- **Prevention:** real window `test_real_window_dropped_card_stays_put`; stand-in
  `test_card_dropped_in_open_space_stays_put` and `test_card_dragged_past_the_edge_stops_at_it`.
  Each waits through two 1-second updates. Mutation-checked: with main's `index.html` all three
  fail.
- **Lesson:** for interaction bugs, test the whole gesture to its end state (drop, then the
  next update), not just that the drag started. Three fixes in this family each checked a
  narrower thing than the person was doing.

## 2026-11-30: PCM-LAYOUT-005 — fan names cut off by a source suffix
- **Family:** `layout-interaction`
- **Discovered:** 2026-11-30, the person (screenshot): "doesnt need motherboard ... the left
  name says what they are".
- **Symptom:** Fans rows read "Pump Fan · motherbo…": the "· motherboard" / "· video card"
  suffix pushed the name past the column and cut it off.
- **Fix:** rows show the fan's name only.
- **Prevention:** `test_fan_rows_show_the_name_only` (names exact, none cut off).
  Mutation-checked: fails with main's `index.html`.

| Id | Entry |
|---|---|
| PCM-LAYOUT-004 | A dragged card snapped back, or wouldn't move at all |
| PCM-LAYOUT-005 | Fan names cut off by a source suffix |

## 2026-11-30: PCM-LAYOUT-006 — Video card showed VRAM twice and fan speed in three places
- **Family:** `layout-interaction`
- **Discovered:** 2026-11-30, the person (screenshot): "move VRAM GB left and show
  nn.n/24.0 ... it doesnt need the duplicate line below", and "allow enough room for ...
  24.0/24.0".
- **Symptom:** the Video card repeated VRAM in a footer line with fan duty, which duplicated
  the VRAM tile and the fan speed shown in the Fan tile and on the Fans card.
- **Fix:** VRAM is the first tile of the second row as used/total, in a wider column so the
  widest value fits; the footer line is gone; the bar stays.
- **Prevention:** `test_video_card_vram_tile`, with the widest values (24.0/24.0 GB, 212 °F,
  3500 RPM): VRAM first, text "24.0/24.0", no value cut off, no footer. Mutation-checked:
  fails with main's `index.html`.

| Id | Entry |
|---|---|
| PCM-LAYOUT-006 | Video card showed VRAM twice and fan speed in three places |

## 2026-11-30: PCM-PROC-003 — two non-draft PRs open at once
- **Family:** `process`
- **Discovered:** 2026-11-30, opening PR #6 while the motherboard PR #5 was already open and
  non-draft (CLAUDE.md rule 8 allows one).
- **Root cause:** I didn't list open PRs right before `gh pr create`; a parallel thread had
  opened #5 meanwhile. Converting #6 to a draft afterwards was blocked by a permission check.
- **Fix:** agreed with the coordinator: whichever of #5 and #6 goes green first merges, the
  other rebases.
- **Prevention:** process: run `gh pr list --state open` immediately before opening a PR, and
  open it as a draft if another non-draft PR is open.
- **Lesson:** with several threads in one repo, "check before acting" means right before.

## 2026-11-30: PCM-LAYOUT-007 — widening a card at the screen edge moved it left
- **Family:** `layout-interaction`
- **Discovered:** 2026-11-30, CodeRabbit review of PR #6
  ([r4733911333](https://github.com/newellnarco/PC_Monitor/pull/6#discussion_r4733911333)).
- **Symptom:** resizing a card past the right edge of the screen moved the card left so the
  wider card still fitted, instead of stopping the resize at the edge.
- **Fix:** a resize caps the width at the space to the card's right; only a move clamps the
  card's position.
- **Prevention:** `test_card_resized_past_the_edge_keeps_its_place`. Mutation-checked: fails
  with the PR's first `index.html`.

## 2026-11-30: PCM-ISO-005 — drag tests waited on a timer, not on the page's updates
- **Family:** `test-isolation`
- **Discovered:** 2026-11-30, CodeRabbit review of PR #6
  ([r4733911336](https://github.com/newellnarco/PC_Monitor/pull/6#discussion_r4733911336),
  [r4733911341](https://github.com/newellnarco/PC_Monitor/pull/6#discussion_r4733911341)).
- **Symptom:** the "dropped card stays put" tests waited 2.5 s; if updates were slow, the check
  could pass without any layout pass having run after the drop.
- **Fix:** the tests count completed updates (each rewrites the status line) and wait for two
  after the drop, with a deadline.
- **Lesson:** wait for the event that matters, not for the time it usually takes.

## 2026-11-30: CodeRabbit findings index for PR #6
| CodeRabbit finding (PR #6) | Valid? | Ledger entry | Family |
|---|---|---|---|
| [Clamp resize width without moving the card](https://github.com/newellnarco/PC_Monitor/pull/6#discussion_r4733911333) | Yes, fixed | PCM-LAYOUT-007 | `layout-interaction` |
| [Wait for two updates, not a timer (real window)](https://github.com/newellnarco/PC_Monitor/pull/6#discussion_r4733911336) | Yes, fixed | PCM-ISO-005 | `test-isolation` |
| [Wait for completed updates, not a timer (stand-in)](https://github.com/newellnarco/PC_Monitor/pull/6#discussion_r4733911341) | Yes, fixed | PCM-ISO-005 | `test-isolation` |

| Id | Entry |
|---|---|
| PCM-PROC-003 | Two non-draft PRs open at once |
| PCM-LAYOUT-007 | Widening a card at the screen edge moved it left |
| PCM-ISO-005 | Drag tests waited on a timer, not on the page's updates |
## 2026-11-30: PCM-PROC-004 — two sessions edited the same checkout at once
- **Family:** `process`
- **Discovered:** 2026-11-30, while building the Motherboard card (F17) in `C:\Github\PC_Monitor`.
- **Symptom:** `git diff` showed changes I hadn't made (the PCM-LAYOUT-004 "dropped card snaps
  back" fix in `index.html`, `test_app_window.py` and `test_dashboard.py`), in a checkout that
  was on my branch `feat/motherboard-card`. Staging whole files would have put another
  session's half-finished fix into this PR.
- **Root cause:** a second session started work in the same folder instead of its own worktree.
- **Fix:** flagged it; the other session moved to its own worktree
  (`C:\Github\PC_Monitor-wt\layout`) and took its changes with it. This PR's files were checked
  hunk by hunk before staging.
- **Prevention:** process rule (`best_practices.md` `process`): before committing in a shared
  folder, read `git diff` for hunks you didn't write; parallel work goes in its own worktree.
- **Lesson:** "stage by name" (PCM-GIT-001) is not enough when someone else edits the same file.

## 2026-11-30: PCM-CICHECK-005 — new failure tests passed before the code existed
- **Family:** `ci-check-accuracy` (a check that lets bad code through)
- **Discovered:** 2026-11-30, writing F17's tests first: 5 of `test_read_board_failures_raise_without_the_output`
  passed with no `read_board` at all, because `pytest.raises(Exception)` also caught the
  `AttributeError` of the missing function.
- **Fix:** `read_board` raises its own `BoardQueryError`, and the tests expect exactly that type.
  After the change every new test failed before the code was written, as test-first requires.
- **Prevention:** `tests/unit/test_board.py` (now fails without the code); `best_practices.md`
  rule below: never `pytest.raises(Exception)`.
- **Lesson:** when writing tests first, check they all fail for the right reason.

## 2026-11-30: PCM-ISO-006 — sampler integration test is timing-sensitive (open)
- **Family:** `test-isolation`
- **Discovered:** 2026-11-30, local run while building F17: `test_sampler_snapshot_and_issues`
  failed once in three runs with no `net_offline` issue; the next two runs passed. Not caused by
  F17 (the board read isn't started in that test).
- **Root cause (suspected, not confirmed):** the test samples for a fixed 7.5 s and expects an
  issue that needs 5 s of hold time, so a slow first sampler pass leaves too little margin.
- **Status:** open, recorded so a repeat in CI is recognised. The fix is to wait for the
  condition with a deadline instead of a fixed run time (the `test-isolation` rule).

## 2026-11-30: Ids for PR #5 (renumbered at rebase)
PR #5 was written alongside PR #6, which merged first and used PCM-PROC-003 and PCM-ISO-005.
PR #5's own entries above were renumbered when it was rebased: its "two sessions edited the
same checkout" entry is **PCM-PROC-004** and its sampler-timing entry is **PCM-ISO-006**.
Lesson (`process`): pick ledger ids from the latest `main` right before merging, not when
the branch is cut.

## 2026-11-30: PCM-READ-001 — a failed WMI class was published as a clean "ok"
- **Family:** `read-status` (new: a read that failed, or only partly worked, is reported as a
  clean answer)
- **Discovered:** 2026-11-30, CodeRabbit review of PR #5
  ([r4733915977](https://github.com/newellnarco/PC_Monitor/pull/5#discussion_r4733915977)).
- **Symptom:** with errors silenced in the PowerShell script, a `Get-CimInstance` that failed
  left its fields empty, the script still exited 0, and `read_board` returned `status: "ok"`.
  `board_loop` stopped retrying and the card showed fewer details (or "no details") until the
  server restarted.
- **Root cause:** "could not read" collapsed into "nothing there", the same class as
  PCM-CICHECK-004 (fleet F-STATUS-001).
- **Fix:** each class is read in its own `try/catch` and failures are listed in `failed`;
  `read_board` returns `status: "partial"` with what was read. A partial result is shown at
  once, retried, and kept if the last try is no better; a later failed try never replaces it.
  Found while fixing: a missing `Win32_SystemEnclosure` read as chassis code 0 (`[int]$null`),
  now ignored (codes must be above 2).
- **Prevention:** `tests/unit/test_board.py`: `test_one_failed_wmi_class_gives_a_partial_result_keeping_the_rest`,
  `test_failed_list_is_cleaned`, `test_the_script_reports_each_class_that_fails`,
  `test_partial_result_is_shown_at_once_and_retried`, `test_still_partial_after_the_last_try_stays_partial`,
  `test_a_later_failure_keeps_the_earlier_partial_result`, and `[0]` in `test_chassis_codes`;
  system `test_board_card_partial_result_shows_what_was_read`. Checked against real
  PowerShell with a bogus class name: `failed` lists it and the other fields are kept.
- **Lesson:** a query of several sources reports which ones failed; "succeeded with nothing"
  and "failed" are different answers.

## 2026-11-30: PCM-LAYOUT-008 — Show/Hide dropped keyboard focus
- **Family:** `layout-interaction`
- **Discovered:** 2026-11-30, CodeRabbit review of PR #5
  ([r4733915972](https://github.com/newellnarco/PC_Monitor/pull/5#discussion_r4733915972)).
- **Symptom:** pressing Enter on Show replaced the button, so focus was lost and Enter could not
  hide the serial again.
- **Fix:** when the card's HTML changes and the serial button had focus, the new button gets it.
- **Prevention:** keyboard steps in `test_board_card_masks_serial_until_shown`. Mutation-checked:
  without the refocus line both variants fail.
- **Lesson:** a control re-rendered by its own action must keep focus.

## 2026-11-30: PCM-CICHECK-006 — the "starts masked after reload" check reloaded while masked
- **Family:** `ci-check-accuracy`
- **Discovered:** 2026-11-30, CodeRabbit review of PR #5
  ([r4733915990](https://github.com/newellnarco/PC_Monitor/pull/5#discussion_r4733915990)).
- **Symptom:** the test hid the serial before reloading, so a page that saved the reveal choice
  would still pass.
- **Fix:** the test reveals the serial, then reloads, then checks it is masked.
- **Lesson:** a "resets on reload" test must leave the state changed before reloading.

## 2026-11-30: PCM-ISO-007 — real WMI probe in the CI suite; real-window fixture race
- **Family:** `test-isolation`
- **Discovered:** 2026-11-30, CodeRabbit review of PR #5
  ([r4733915982](https://github.com/newellnarco/PC_Monitor/pull/5#discussion_r4733915982)),
  and CI on PR #5 and on `main` after PR #4.
- **Symptom:** (1) `test_board_wmi.py` read the runner's own firmware, so the suite depended on
  the host. (2) `test_real_window_cards_fit_the_screen` errored with `StopIteration` in CI
  (also on `main`): the DevTools target was listed, but Playwright's connection did not yet
  show it as a page.
- **Fix:** (1) the WMI probe runs only with `PC_MONITOR_WMI_TEST=1` (run locally on this PC:
  passes); parsing and retries are covered with canned output in `tests/unit/test_board.py`.
  (2) the `page` fixture looks for its page again, with a 20 s deadline, and fails with the
  page list if it never appears.
- **Prevention:** the real-window tests themselves. Not mutation-checkable (a race on the CI
  runner); recorded so a repeat is recognised.
- **Lesson:** wait for the condition, not for the first look (the `test-isolation` rule again).

## 2026-11-30: CodeRabbit findings index for PR #5
| CodeRabbit finding (PR #5) | Valid? | Ledger entry | Family |
|---|---|---|---|
| [Report failed WMI queries, not "ok"](https://github.com/newellnarco/PC_Monitor/pull/5#discussion_r4733915977) | Yes, fixed | PCM-READ-001 | `read-status` |
| [Keep focus on the serial button](https://github.com/newellnarco/PC_Monitor/pull/5#discussion_r4733915972) | Yes, fixed | PCM-LAYOUT-008 | `layout-interaction` |
| [Reveal before the reload in the disclosure test](https://github.com/newellnarco/PC_Monitor/pull/5#discussion_r4733915990) | Yes, fixed | PCM-CICHECK-006 | `ci-check-accuracy` |
| [Keep the real WMI probe out of the standard suite](https://github.com/newellnarco/PC_Monitor/pull/5#discussion_r4733915982) | Yes, fixed (opt-in) | PCM-ISO-007 | `test-isolation` |

| Family (added 2026-11-30) | What it covers | Family-level guard |
|---|---|---|
| `read-status` | A read that failed or only partly worked is reported as a clean answer (empty, "ok"). | `tests/unit/test_board.py` partial-result tests; `test_title_check_fails_closed_without_coderabbit_config` (PCM-CICHECK-004). |

## 2026-11-30: PCM-LAYOUT-009 — temperature card's reading row squeezed under its chart
- **Family:** `layout-interaction`
- **Discovered:** 2026-11-30, while building the three temperature cards (DESIGN.md F17), in
  the real app window (screenshot), before the PR was opened. The browser tests passed.
- **Symptom:** at the smallest card size (300 x 240 px) the row with the current reading and
  the "read every" selector was cut off: the selector sat under the chart and could not be
  used, and its text showed through behind the band label.
- **Root cause:** `.card > div { min-height:0 }` lets every block in a card shrink. In a
  fixed-height graph card the chart has a 320 px flex basis and a 160 px minimum, so when the
  card was short the browser took the missing height from the reading row instead. With
  WebView2's font metrics at 117 % scaling the row also wrapped. Headless Chrome at 100 % laid
  it out on one line with room to spare, so the browser tests could not see it.
- **Fix:** the reading row never shrinks (`.card.graph .legend { flex:none }`), it is
  compacted to fit one line at 300 px ("every" instead of "read every", smaller gaps), and the
  chart's minimum height is 140 px so the card's 240 px minimum still holds everything.
- **Prevention:** `test_temperature_card_controls_fit_at_the_smallest_size` (browser: every
  control inside the card, the row on one line and not squeezed, the chart below it) and the
  same check in the real window, `test_real_window_shows_three_temperature_cards`.
  Mutation-checked: with the old CSS both fail ("reading row squeezed", "selector cut off").
- **Lesson:** a flex child with `min-height:0` will be the one that gives up height. Check
  fixed-height cards at their minimum size in the real window, not only in headless Chrome.

| Id | Entry |
|---|---|
| PCM-LAYOUT-009 | Temperature card's reading row squeezed under its chart |

## 2026-11-30: PCM-LAYOUT-010 — "near the limit" measured from the padded scale, not the reading
- **Family:** `layout-interaction`
- **Discovered:** 2026-11-30, CodeRabbit review of PR #7
  ([r4734042763](https://github.com/newellnarco/PC_Monitor/pull/7#discussion_r4734042763)).
- **Symptom:** a sensor peaking at 164 °F (12 °F under the limit) got the true-height band and
  a scale stretched to 180 °F, when the design says only readings within 10 °F do.
- **Root cause:** `tempScale` tested `hi >= LIMIT - 10` after `hi` had been padded by 2 °F and
  rounded up to 5 °F, so it fired up to 7 °F early.
- **Fix:** the test uses the highest reading itself; the padded value is only used for layout.
- **Prevention:** `test_each_temperature_card_has_its_own_scale` checks 164 °F (off-scale strip)
  and 166 °F (true-height band). Failed before the fix.
- **Lesson:** compare thresholds against the data, not against values rounded for display.

## 2026-11-30: PCM-LAYOUT-011 — red band could paint below the plot
- **Family:** `layout-interaction`
- **Discovered:** 2026-11-30, CodeRabbit review of PR #7
  ([r4734042765](https://github.com/newellnarco/PC_Monitor/pull/7#discussion_r4734042765)).
- **Symptom:** with every reading above the limit (190 to 200 °F) the 176 °F line falls below
  the bottom of the scale, so the band and its dashed line were drawn over the time labels.
- **Root cause:** the band's bottom edge was `Y(LIMIT)` with no clamp to the plot.
- **Fix:** it is clamped between the top and bottom of the plot, so the whole plot is shaded.
- **Prevention:** `test_red_band_stays_inside_the_plot_above_the_limit` (feeds 190 to 200 °F and
  checks the band's edge is inside the plot). Failed before the fix (428 px against a 298 px
  plot bottom).
- **Lesson:** anything drawn from a value mapped through a fitted scale gets clamped to the plot.

## 2026-11-30: PCM-PAGE-009 — the new chart fixture didn't fail on console errors
- **Family:** `page-startup`
- **Discovered:** 2026-11-30, CodeRabbit review of PR #7
  ([r4734042768](https://github.com/newellnarco/PC_Monitor/pull/7#discussion_r4734042768)).
- **Symptom:** `fake_temps_page` listened for uncaught page errors only. An error `tick()`
  catches and reports with `console.error` would not fail the chart tests.
- **Root cause:** the fixture built its own browser context (for a large screen) and copied
  only part of `open_page`'s error handling.
- **Fix:** it also records `console.error` messages, the same way `open_page` does, and fails
  on them at teardown.
- **Prevention:** checked by hand: a test that logs `console.error` through this fixture now
  errors at teardown. The family guard is unchanged: every page fixture must fail on both
  page errors and `console.error`.
- **Lesson:** a fixture that opens its own page copies all of `open_page`'s error checks.

| CodeRabbit finding (PR #7) | Valid? | Ledger entry | Family |
|---|---|---|---|
| [Use the unpadded maximum for the 10 °F condition](https://github.com/newellnarco/PC_Monitor/pull/7#discussion_r4734042763) | Yes, fixed | PCM-LAYOUT-010 | `layout-interaction` |
| [Clamp the threshold band to the plot bounds](https://github.com/newellnarco/PC_Monitor/pull/7#discussion_r4734042765) | Yes, fixed | PCM-LAYOUT-011 | `layout-interaction` |
| [Capture console.error in the new chart fixture](https://github.com/newellnarco/PC_Monitor/pull/7#discussion_r4734042768) | Yes, fixed | PCM-PAGE-009 | `page-startup` |

| Id | Entry |
|---|---|
| PCM-LAYOUT-010 | "Near the limit" measured from the padded scale, not the reading |
| PCM-LAYOUT-011 | Red band could paint below the plot |
| PCM-PAGE-009 | The new chart fixture didn't fail on console errors |

## 2026-11-30: PCM-INST-003 — GPU readers kept running after the server stopped
- **Family:** `instance-control`
- **Discovered:** 2026-11-30, while checking the GPU tools on the Office PC for the GPU
  controls request: ten `nvidia-smi --query-gpu=... -l 1` processes were running, eight with
  no parent.
- **Symptom:** every server restart left one more `nvidia-smi` streaming GPU readings once a
  second, forever (until reboot).
- **Root cause:** Windows does not end a program's children when the program is killed, and
  the server is stopped with a kill (restart procedure, `app.py` relaunch). `gpu_loop`'s
  `nvidia-smi -l 1` never exits on its own.
- **Fix:** `server.py` puts itself in a job object with kill-on-close at start
  (`tie_children_to_server()`), so every child ends with it; at start it also stops orphaned
  readers running our exact query (`instances.stop_orphan_gpu_readers`), leaving readers of a
  live server alone. Design F19.
- **Prevention:** integration `tests/integration/test_child_processes.py` (guards the whole
  class: any child of the server, not only `nvidia-smi`, with a control run proving children
  survive without the job); unit `is_orphan_gpu_reader` tests in `tests/unit/test_instances.py`.
- **Lesson:** a long-running child needs an owner that Windows enforces; clean-up code in the
  parent never runs when the parent is killed.

## 2026-11-30: PCM-INST-004 — orphan clean-up matched readers it didn't start
- **Family:** `instance-control`
- **Discovered:** 2026-11-30, CodeRabbit review of PR #8
  ([r4739856249](https://github.com/newellnarco/PC_Monitor/pull/8#discussion_r4739856249)).
- **Symptom:** an orphaned `nvidia-smi` with our fields but `-l 60` (or another format, or extra
  arguments) would have been stopped, though PC Monitor never starts one like that.
- **Root cause:** the check looked for two arguments anywhere in the command line instead of the
  exact command the server runs, and the two lists were written separately.
- **Fix:** `instances.gpu_reader_args()` is the one definition of the reader's arguments;
  `gpu_loop` starts `nvidia-smi` with it and the clean-up requires an exact match.
- **Prevention:** `test_other_programs_and_queries_are_never_touched` (slower interval, other
  format, extra arguments) and `test_the_servers_own_reader_matches_what_the_cleanup_looks_for`.
  Mutation-checked: with the old "contains" check, the first test fails.
- **Lesson:** a clean-up that kills processes matches one shared definition of the exact command.

## 2026-11-30: PCM-ISO-008 — test copies of the app listed files by hand
- **Family:** `test-isolation`
- **Discovered:** 2026-11-30, CodeRabbit review of PR #8
  ([r4739856264](https://github.com/newellnarco/PC_Monitor/pull/8#discussion_r4739856264)), and
  while building the GPU controls: `server.py` gained an import of another module, and the
  system and integration fixtures that copy "server.py and index.html" would have started a
  server that cannot import it.
- **Symptom:** (1) `test_child_processes.py` imported `server` from the checkout, so the
  developer's own `settings.json` and logs reached the test (a `null` settings file stops it).
  (2) A new module breaks every test that runs the app from a hand-listed copy.
- **Root cause:** each test made its own list of the app's files, and the subprocess test
  skipped the copy altogether.
- **Fix:** every test that runs the app from a folder copies `APP_FILES` (every root `.py` and
  `.ps1`, plus `index.html`); the child-process test runs from such a copy with factory
  settings written into it.
- **Prevention:** `test_the_subprocess_uses_the_copy_not_the_checkout` (the subprocess's
  `SETTINGS_FILE` is in the temp copy; with `ROOT` instead it fails). The other copies are
  checked by the suites that use them, now that `server.py` imports `instances.py` at the top.
- **Lesson:** a test copy of the app is built from what is in the folder, not from a list.

## 2026-11-30: CodeRabbit findings index for PR #8
| CodeRabbit finding (PR #8) | Valid? | Ledger entry | Family |
|---|---|---|---|
| [Match the production polling arguments before killing a reader](https://github.com/newellnarco/PC_Monitor/pull/8#discussion_r4739856249) | Yes, fixed | PCM-INST-004 | `instance-control` |
| [Run the parent from an isolated server copy](https://github.com/newellnarco/PC_Monitor/pull/8#discussion_r4739856264) | Yes, fixed (and the same gap in the other app copies) | PCM-ISO-008 | `test-isolation` |
## 2026-11-30: PCM-GIT-002 — a scripted edit turned two CRLF files into LF (caught before commit)
- **Family:** `commit-hygiene`
- **Discovered:** 2026-11-30, while building F21 (fan speed colors), from `git diff --stat`.
- **Symptom:** a three-line change to `index.html` and `server.py` showed as about 2,000
  changed lines in each file.
- **Root cause:** the edit was made with Python's `open().read()` / `write()` in text mode,
  which reads CRLF as LF and writes LF back. `index.html` and `server.py` use CRLF; the docs
  and tests use LF.
- **Fix:** restored CRLF on both files before committing; the diff went back to the real change.
- **Prevention:** process: check `git diff --stat` before staging (CLAUDE.md rule 15) and edit
  with `open(p, newline='')` or the Edit tool. Not a code test: the files never reached a
  commit, and both endings are valid.
- **Lesson:** a diff much larger than the change is a line-ending or encoding rewrite.

## 2026-11-30: PCM-SENSE-001 — pump and CPU fan on each other's header went unnoticed
- **Family:** `sensor-sanity` (new)
- **Discovered:** 2026-11-30, by the owner. Owner: "can you add a red, yellow, green for the
  expected ranges for CPU and PUMP fan numbers. That would have told me right away."
- **Symptom:** the Fans card showed "Pump Fan" about 1,620 RPM and "CPU Fan" about 3,180 RPM as
  plain numbers: a fan's speed on the pump header and the pump's on the CPU fan header. The
  pump also read 0 RPM at times. Nothing on the page said a reading was out of range.
- **Root cause:** the page and server only checked "spinning or stopped". A reading that is a
  plausible number but wrong for what the sensor measures had no check.
- **Fix:** F21 (fan ranges, swap note on the Fans card, `fans_swapped` Events warning) and
  F22 (target and limit per temperature sensor) in PR #9.
- **Prevention:** `test_fan_colors` (swapped, fixed, stalled, slow, stopped cases),
  `test_fans_look_swapped`, `test_swapped_issue_raised_only_when_swapped`,
  `test_temperature_colors_follow_targets`, and the `fan_ranges` / `temp_targets` validation
  tests. Mutation-checked: with main's `index.html` the new system tests fail; with main's
  `server.py` the new unit and integration tests fail.
- **Lesson:** a sensor reading needs an expected range, not only a dead/alive check.

| Family (added 2026-11-30) | What it covers | Family-level guard |
|---|---|---|
| `sensor-sanity` | A sensor reading is shown as a plain number although it is outside what that sensor normally reads, so a wiring or hardware fault looks normal. | `test_fan_level_helper` and `test_temp_level_helper` (every boundary), `test_fans_look_swapped`, and the settings validation tests for `fan_ranges` and `temp_targets`. |

## 2026-11-30: PCM-ISO-009 — five system tests fail on a Linux machine, pass on Windows CI
- **Family:** `test-isolation`
- **Discovered:** 2026-11-30, running the full suite in the cloud (Linux, Playwright's
  Chromium) while building PR #9. The same tests fail on `main` there without PR #9's change.
- **Symptom:** `test_video_card_vram_tile` ("values cut off: ['2100']") always fails;
  `test_cards_never_get_smaller_than_their_content`,
  `test_saved_layout_with_tiny_cards_is_shown_in_full` and both
  `test_board_card_masks_serial_until_shown` cases fail only in a full run, with
  `net: number clipped "1282"`.
- **Root cause:** the page's font is "Segoe UI", which Linux doesn't have; there it falls back
  to Inter, which is wider, so a four-digit number no longer fits its tile. "1282" is the
  Network card's Max down after the server's own speed test finishes on that machine
  (1,282 Mb/s), which happens partway through a full run, so those tests depend on the
  machine's real network speed. On Windows (the only platform the app runs on), CI on `main`
  is green: the same tests pass there with Segoe UI, including "2100" in the VRAM row.
- **Fix:** none to the app; confirmed Linux-only. Not mutation-checkable.
- **Prevention:** Windows CI is the authority for layout tests; local Linux runs should
  expect these five. Possible follow-up: give the system-test server a canned speed result,
  so no test depends on the machine's real network speed.
- **Lesson:** a layout test measures fonts and live data too; say which platform it holds on.

## 2026-11-30: PCM-LAYOUT-012 — a grid row covered the target line
- **Family:** `layout-interaction`
- **Discovered:** 2026-11-30, CodeRabbit review of PR #9
  ([r4740145268](https://github.com/newellnarco/PC_Monitor/pull/9#discussion_r4740145268)).
- **Symptom:** with the CPU at 154 °F the scale is 150 to 160 °F with a grid row at 158 °F,
  the CPU target. The grid was drawn after the dashed green target line and hid it.
- **Fix:** the target line is drawn after the grid and time lines, before the data line.
- **Prevention:** `test_target_line_stays_visible_on_a_grid_row` reads the canvas pixel on the
  line. Mutation-checked: fails with the old drawing order.
- **Lesson:** a marker drawn on a chart goes on top of the grid, not under it.

## 2026-11-30: PCM-ISO-010 — the sampler test kept the developer's saved temperature limits
- **Family:** `test-isolation`
- **Discovered:** 2026-11-30, CodeRabbit review of PR #9 (outside-diff finding on
  `tests/integration/test_sampler.py`).
- **Symptom:** the sampler child reset only six settings by name, so a saved `temp_targets`
  (or `fan_ranges`) in the developer's `settings.json` stayed. With a saved CPU limit of
  194 °F the 85 °C test reading raised no `cpu_temp` issue and the test failed (reproduced).
- **Fix:** the child replaces all settings with the tests' `FACTORY_SETTINGS`. `server.py` now
  names its defaults `DEFAULT_SETTINGS`.
- **Prevention:** family guard `test_factory_settings_match_the_server_defaults`: the tests'
  factory settings must equal the server's defaults, so a new setting can't be left out
  (mutation-checked by dropping `temp_targets` from `FACTORY_SETTINGS`). Reproduced the
  original failure with a saved CPU limit and saw it pass after the fix.
- **Lesson:** reset settings by replacing the whole dict, never by listing keys (PCM-ISO-001
  again).

## 2026-11-30: PCM-ISO-011 — POST tests hard-coded port 8765 in the Origin header
- **Family:** `test-isolation`
- **Discovered:** 2026-11-30, CodeRabbit review of PR #9
  ([r4740145279](https://github.com/newellnarco/PC_Monitor/pull/9#discussion_r4740145279)).
- **Symptom:** with `PC_MONITOR_PORT` set to another port, four tests in
  `tests/integration/test_http_api.py` got 403 (reproduced with `PC_MONITOR_PORT=9999`).
- **Fix:** the Origin headers are built from `server.HOST` and `server.PORT`.
- **Prevention:** the same tests, which now pass with `PC_MONITOR_PORT=9999`.
- **Lesson:** a test talks to the configured port, never a copied literal.

## 2026-11-30: CodeRabbit findings index for PR #9
| CodeRabbit finding (PR #9) | Valid? | Ledger entry | Family |
|---|---|---|---|
| [Draw the target line after the grid lines](https://github.com/newellnarco/PC_Monitor/pull/9#discussion_r4740145268) | Yes, fixed | PCM-LAYOUT-012 | `layout-interaction` |
| [Build the test Origin headers from the configured host and port](https://github.com/newellnarco/PC_Monitor/pull/9#discussion_r4740145279) | Yes, fixed (all four tests) | PCM-ISO-011 | `test-isolation` |
| Start the sampler child from `FACTORY_SETTINGS` (outside diff, review body) | Yes, reproduced and fixed | PCM-ISO-010 | `test-isolation` |

## 2026-11-30: PCM-LAYOUT-013 — GPU controls card grew over the card below it
- **Family:** `layout-interaction`
- **Discovered:** 2026-11-30, Windows CI on PR #11
  (`test_old_temps_layout_shows_three_cards_without_overlap`: `['gpuctl/mobo']`). It passed in
  the Linux sandbox, where the timing happened to differ.
- **Symptom:** with a saved (manual) layout, the GPU controls card could cover the top of the
  Motherboard card below it for up to a second after its controls appeared.
- **Root cause:** the layout re-runs after each 1 s update, but the GPU controls load on their
  own 5 s timer. When they arrived between updates the card grew taller in place and nothing
  pushed the next card down until the following update.
- **Fix:** `loadGpu()` re-runs `layout()` and `fit()` after rendering, and editing a control
  re-runs `layout()` (the fan row shows and hides).
- **Prevention:** `test_a_card_that_grows_between_updates_never_overlaps_the_next` loads the
  GPU controls and checks for overlap in the same step, before any update could hide it.
  Mutation-checked: without the fix it fails with `['gpuctl/mobo']`, the CI failure exactly.
- **Lesson:** any card whose content arrives outside the 1 s update must lay out again itself.

| Id | Entry |
|---|---|
| PCM-LAYOUT-013 | GPU controls card grew over the card below it |

---
| Family (added 2026-11-30) | What it covers | Family-level guard |
|---|---|---|
| `gpu-controls` | Changing the video card's power, clocks or fans: what may be applied, by whom, when, and what is left behind when something fails. | `tests/integration/test_gpu_api.py` (server and helper refuse conflicts, failed starts roll back, saves are serialized, broken requests are recorded) and the setup-script checks in `tests/unit/test_gpu_control.py`. |

## 2026-11-30: PCM-GPU-001 — the helper applied settings at logon while GPU Tweak II was set up
- **Family:** `gpu-controls`
- **Discovered:** 2026-11-30, CodeRabbit review of PR #11 ([r4740135260](https://github.com/newellnarco/PC_Monitor/pull/11#discussion_r4740135260)).
- **Symptom:** a saved choice is applied again at every logon by the elevated helper, without
  the server. If GPU Tweak II had been turned back on since, both programs would set the card.
- **Root cause:** only the server checked for GPU Tweak II, and only when a change was asked for.
- **Fix:** `gpu_helper.gputweak_check()` checks running programs (`tasklist`, since the helper
  runs isolated without psutil) and the GPU Tweak II logon task before the first write, and
  records a refusal instead of applying.
- **Prevention:** `test_the_helper_itself_refuses_while_gputweak_runs_or_starts_at_logon`.
  Mutation-checked: without the call it fails.
- **Lesson:** every path that writes to the card checks the conflicts itself; a check in a
  caller covers only that caller.

## 2026-11-30: PCM-GPU-002 — a change that could not start was still applied at the next logon
- **Family:** `gpu-controls`
- **Discovered:** 2026-11-30, CodeRabbit review of PR #11 ([r4740135323](https://github.com/newellnarco/PC_Monitor/pull/11#discussion_r4740135323)).
- **Symptom:** with Gaming saved, asking for Performance when the helper task could not start
  returned an error, but the next logon applied Performance (450 W).
- **Root cause:** the request file was replaced before the task was started and never put back.
- **Fix:** `GpuService.apply` keeps the previous request and restores it (or removes the new one
  if there was none) when `schtasks /Run` fails or raises.
- **Prevention:** `test_a_helper_that_cannot_start_leaves_the_previous_choice` and
  `test_a_first_choice_that_cannot_start_leaves_no_request`. Mutation-checked.
- **Lesson:** a refused change leaves the saved state as it was.

## 2026-11-30: PCM-GPU-003 — a disabled helper task counted as ready
- **Family:** `gpu-controls`
- **Discovered:** 2026-11-30, CodeRabbit review of PR #11 ([r4740135298](https://github.com/newellnarco/PC_Monitor/pull/11#discussion_r4740135298)).
- **Symptom:** with the "PC Monitor GPU" task disabled in Task Scheduler, the card showed usable
  controls and changes were accepted but never applied.
- **Root cause:** readiness only checked that the task existed.
- **Fix:** `GpuService.helper_ready()` requires an enabled task; the state reports
  `helper_disabled` and the card says how to turn it back on (it is never re-enabled for the person).
- **Prevention:** `test_a_disabled_helper_task_is_not_ready` (integration) and
  `test_gpu_card_explains_a_failed_check_and_a_disabled_task` (system). Mutation-checked.
- **Lesson:** "exists" is not "will run".

## 2026-11-30: PCM-GPU-004 — overlapping saves could start the helper on another save's request
- **Family:** `gpu-controls`
- **Discovered:** 2026-11-30, CodeRabbit review of PR #11 ([r4740135310](https://github.com/newellnarco/PC_Monitor/pull/11#discussion_r4740135310)).
- **Symptom:** two POSTs at once (threaded server) shared one staging file: one could publish the
  other's content, the other could fail with no HTTP answer.
- **Root cause:** a fixed staging file name and no lock around write, publish and task start.
- **Fix:** each save writes its own temporary file (`tempfile.mkstemp` in the same folder) and
  the write, `os.replace` and `schtasks /Run` happen under one lock.
- **Prevention:** `test_overlapping_saves_each_start_the_helper_on_their_own_request` (eight
  saves at once; each helper start sees its own request). Mutation-checked: without the lock it fails.
- **Lesson:** a file other processes read is published under a lock with a unique staging name.

## 2026-11-30: PCM-GPU-005 — the elevated helper's Python could load code from user-writable places
- **Family:** `gpu-controls`
- **Discovered:** 2026-11-30, CodeRabbit review of PR #11 ([r4740135335](https://github.com/newellnarco/PC_Monitor/pull/11#discussion_r4740135335)).
- **Symptom:** the task runs pythonw with highest privileges. Without `-I`, Python reads the
  user's site-packages (`.pth` files run code at start-up) and `PYTHON*` variables, so a program
  running as the person could get its code run elevated. A per-user Python (under AppData)
  has the same problem through its own folder.
- **Root cause:** the task trusted the interpreter's start-up and folder as given.
- **Fix:** both tasks run `pythonw -I`. `gpu_setup.ps1` refuses (before registering anything) a
  Python folder that is not owned by and writable only by SYSTEM, Administrators, CREATOR OWNER
  or TrustedInstaller. Checked on the Office PC with the script's own function:
  `C:\Python314` and its `Lib` pass; the per-user Pythons under AppData and `%TEMP%` are refused.
  The first version also refused `C:\Python314` because composite rights like Modify contain
  read bits; the check now tests write bits only.
- **Prevention:** `test_the_elevated_helper_runs_isolated_from_admin_only_python` (static check
  of the script). Mutation-checked against the old script. Not covered in CI: the ACL check
  itself (needs Windows ACLs; run by hand on the PC as above).
- **Lesson:** anything started elevated runs isolated, from files only administrators can change.

## 2026-11-30: PCM-GPU-006 — a change asked for while the helper ran waited until the next logon
- **Family:** `gpu-controls`
- **Discovered:** 2026-11-30, CodeRabbit review of PR #11 ([r4740135389](https://github.com/newellnarco/PC_Monitor/pull/11#discussion_r4740135389)).
- **Symptom:** a second change during a helper run returned 200 but was not applied.
- **Root cause:** the task used `-MultipleInstances IgnoreNew`, which drops the second start.
- **Fix:** the apply task queues (`Queue`): the second run starts after the first and reads the
  newest request. The watchdog keeps `IgnoreNew`.
- **Prevention:** `test_a_change_asked_for_while_the_helper_runs_is_queued_not_dropped`.
  Mutation-checked. Not covered in CI: Task Scheduler's queueing itself.
- **Lesson:** a task started on demand queues; one started on a timer may skip.

## 2026-11-30: PCM-GPU-007 — a slider moved while a change was being sent was wiped
- **Family:** `gpu-controls`
- **Discovered:** 2026-11-30, CodeRabbit review of PR #11 ([r4740135424](https://github.com/newellnarco/PC_Monitor/pull/11#discussion_r4740135424)).
- **Symptom:** the next refresh put the server's values back and Apply went grey.
- **Root cause:** the answer to any POST cleared the "edited" flag, including edits made after it was sent.
- **Fix:** an edit counter; the answer clears the flag only if nothing was edited since sending.
- **Prevention:** `test_an_edit_made_while_a_change_is_sent_is_kept` (the POST answer is held
  back while the slider moves). Mutation-checked.
- **Lesson:** an answer only settles the state it was sent from.

## 2026-11-30: PCM-INPUT-002 — a preset that is a list or object crashed validation
- **Family:** `input-validation`
- **Discovered:** 2026-11-30, CodeRabbit review of PR #11 ([r4740135249](https://github.com/newellnarco/PC_Monitor/pull/11#discussion_r4740135249)).
- **Symptom:** `{"preset": []}` raised `TypeError` (unhashable) instead of a 400.
- **Root cause:** a dictionary membership test on an unchecked type. `fan_setting` had the same lookup.
- **Fix:** the preset must be a string, in `gpu_control.validate` and `GpuService.fan_setting`.
- **Prevention:** `test_bad_requests_are_refused_not_guessed` now includes `[]`, `{}` and `None`.
  Mutation-checked.
- **Lesson:** check the type before using a value as a key.

## 2026-11-30: PCM-INPUT-003 — a request file holding JSON null crashed the helper
- **Family:** `input-validation`
- **Discovered:** 2026-11-30, CodeRabbit review of PR #11 ([r4740135277](https://github.com/newellnarco/PC_Monitor/pull/11#discussion_r4740135277)).
- **Symptom:** `null` parsed to None, the code then read an unset variable
  (`UnboundLocalError`) and no result was written.
- **Root cause:** "parsed to None" and "could not read" shared one branch.
- **Fix:** `gpu_helper.apply_file`: whatever parses goes to `apply()`, which refuses it; only
  read or parse failures are "request unreadable". Both write a result.
- **Prevention:** `test_the_helper_records_a_null_or_broken_request` (null and broken JSON),
  `test_the_helper_with_no_request_changes_nothing`. Mutation-checked: the old `main` raises
  `UnboundLocalError` on null.
- **Lesson:** a successful parse and a failed read take different paths.

## 2026-11-30: PCM-READ-005 — a timed-out GPU Tweak II check counted as "no GPU Tweak II"
- **Family:** `read-status`
- **Discovered:** 2026-11-30, CodeRabbit review of PR #11 ([r4740135292](https://github.com/newellnarco/PC_Monitor/pull/11#discussion_r4740135292)).
- **Symptom:** if `schtasks` hung or failed to start, the logon-task check read as "absent" and
  changes were allowed.
- **Root cause:** `task_state` returned None for both "no such task" and "query failed".
- **Fix:** `QUERY_FAILED` for a failed query; the state reports `conflict.check_failed`, changes
  are refused (409) and the card says so.
- **Prevention:** `test_a_failed_gputweak_task_query_blocks_changes_and_is_reported`
  (integration) and the card test above. Mutation-checked.
- **Lesson:** same as PCM-READ-001; a safety check that cannot run blocks, it doesn't pass.

## 2026-11-30: PCM-PAGE-010 — a failed GPU controls read was silent
- **Family:** `page-startup`
- **Discovered:** 2026-11-30, CodeRabbit review of PR #11 ([r4740135413](https://github.com/newellnarco/PC_Monitor/pull/11#discussion_r4740135413)).
- **Symptom:** if `/api/gpu` failed or timed out, the card stayed on "Reading the video card…"
  and nothing reached `debug.log`.
- **Root cause:** the catch set the state to "not loaded" and nothing else; HTTP errors weren't checked.
- **Fix:** non-OK answers throw; the card shows "Could not read the GPU controls (reason); trying
  again", and each new reason goes to `console.error` (and so to `debug.log`). The 5 s retry stays.
- **Prevention:** `test_gpu_read_failure_is_shown_and_logged_then_retried`. Mutation-checked.
- **Lesson:** a poll that fails says so on screen and in the log.

## 2026-11-30: PCM-LAYOUT-014 — preset buttons lost keyboard focus every refresh
- **Family:** `layout-interaction`
- **Discovered:** 2026-11-30, CodeRabbit review of PR #11 ([r4740135401](https://github.com/newellnarco/PC_Monitor/pull/11#discussion_r4740135401)).
- **Symptom:** a focused preset button was replaced every 5 s and focus went to the page.
- **Root cause:** the buttons are rebuilt with innerHTML (the PCM-LAYOUT-008 rule, missed here).
- **Fix:** remember the focused preset and focus its replacement.
- **Prevention:** `test_preset_focus_survives_the_refresh`. Mutation-checked.
- **Lesson:** every re-rendered control keeps focus, not only the one that was fixed before.

## 2026-11-30: PCM-ISO-013 — the "no NVIDIA card" test used the machine's real card
- **Family:** `test-isolation`
- **Discovered:** 2026-11-30, CodeRabbit review of PR #11 ([r4740135437](https://github.com/newellnarco/PC_Monitor/pull/11#discussion_r4740135437)).
- **Symptom:** on a PC with an NVIDIA card (the owner's) the test would see real controls and fail.
- **Root cause:** the test relied on CI having no NVIDIA card.
- **Fix:** it serves `GPU_NONE`, as do the layout tests that need a small GPU card.
- **Prevention:** the test itself. Not mutation-checked: needs an NVIDIA machine to fail.
- **Lesson:** a test about "no hardware" fakes the absence.

## 2026-11-30: PCM-ISO-013 — GPU tests checked POSTs after a fixed 300 ms wait
- **Family:** `test-isolation`
- **Discovered:** 2026-11-30, CodeRabbit review of PR #11 ([r4740135452](https://github.com/newellnarco/PC_Monitor/pull/11#discussion_r4740135452)).
- **Symptom:** on a slow runner the check could read a missing or previous POST.
- **Root cause:** `wait_for_timeout(300)` and an always-true wait instead of waiting for the request.
- **Fix:** `_post_gpu()` waits for the POST's response.
- **Prevention:** all GPU POST checks use it.
- **Lesson:** wait on the event, never on a time (rule already in best_practices.md).

## 2026-11-30: CodeRabbit findings index for PR #11
| CodeRabbit finding (PR #11) | Valid? | Ledger entry | Family |
|---|---|---|---|
| [Validate the preset value before dictionary lookup](https://github.com/newellnarco/PC_Monitor/pull/11#discussion_r4740135249) | Yes, fixed | PCM-INPUT-002 | `input-validation` |
| [Check GPU Tweak II conflicts in the helper](https://github.com/newellnarco/PC_Monitor/pull/11#discussion_r4740135260) | Yes, fixed | PCM-GPU-001 | `gpu-controls` |
| [Handle a saved JSON null](https://github.com/newellnarco/PC_Monitor/pull/11#discussion_r4740135277) | Yes, fixed | PCM-INPUT-003 | `input-validation` |
| [Keep task-query failures separate from an absent task](https://github.com/newellnarco/PC_Monitor/pull/11#discussion_r4740135292) | Yes, fixed | PCM-READ-005 | `read-status` |
| [Do not report a disabled helper task as ready](https://github.com/newellnarco/PC_Monitor/pull/11#discussion_r4740135298) | Yes, fixed | PCM-GPU-003 | `gpu-controls` |
| [Unique staging file and serialized publication](https://github.com/newellnarco/PC_Monitor/pull/11#discussion_r4740135310) | Yes, fixed | PCM-GPU-004 | `gpu-controls` |
| [Do not keep a failed dispatch as the logon choice](https://github.com/newellnarco/PC_Monitor/pull/11#discussion_r4740135323) | Yes, fixed | PCM-GPU-002 | `gpu-controls` |
| [Start the elevated helper with -I; admin-only interpreter](https://github.com/newellnarco/PC_Monitor/pull/11#discussion_r4740135335) | Yes, fixed | PCM-GPU-005 | `gpu-controls` |
| [Requests saved while the helper runs wait for logon](https://github.com/newellnarco/PC_Monitor/pull/11#discussion_r4740135389) | Yes, fixed | PCM-GPU-006 | `gpu-controls` |
| [Preserve keyboard focus on preset buttons](https://github.com/newellnarco/PC_Monitor/pull/11#discussion_r4740135401) | Yes, fixed | PCM-LAYOUT-014 | `layout-interaction` |
| [Report GPU refresh failures](https://github.com/newellnarco/PC_Monitor/pull/11#discussion_r4740135413) | Yes, fixed | PCM-PAGE-010 | `page-startup` |
| [Keep a slider edit made during a GPU request](https://github.com/newellnarco/PC_Monitor/pull/11#discussion_r4740135424) | Yes, fixed | PCM-GPU-007 | `gpu-controls` |
| [Mock the no-NVIDIA state](https://github.com/newellnarco/PC_Monitor/pull/11#discussion_r4740135437) | Yes, fixed | PCM-ISO-013 | `test-isolation` |
| [Wait for the GPU request instead of sleeping](https://github.com/newellnarco/PC_Monitor/pull/11#discussion_r4740135452) | Yes, fixed | PCM-ISO-013 | `test-isolation` |

## 2026-11-30: PCM-ISO-014 — the new layout test assumed how much the GPU card grows
- **Family:** `test-isolation`
- **Discovered:** 2026-11-30, Windows CI on PR #11 (266a12a): `assert 36 > 50`.
- **Symptom:** `test_a_card_that_grows_between_updates_never_overlaps_the_next` failed on its
  own sanity check before reaching the overlap check.
- **Root cause:** the threshold (50 px) came from Linux headless Chrome; Windows fonts make the
  card grow about 36 px, which is still enough to cover the next card.
- **Fix:** the test only requires that the card grew; the overlap check does the real work.
- **Prevention:** the test itself on both platforms.
- **Lesson:** a size picked from one platform's rendering is not a test condition.

## 2026-11-30: PCM-READ-006 — a task listing that returned an error counted as "no such task"
- **Family:** `read-status`
- **Discovered:** 2026-11-30, CodeRabbit follow-up on PR #11 ([r4740395412](https://github.com/newellnarco/PC_Monitor/pull/11#discussion_r4740395412)).
- **Symptom:** after PCM-READ-005 a timed-out query blocked changes, but `schtasks /Query /TN`
  returning an error for any other reason still read as "GPU Tweak II has no task", so a change
  was allowed.
- **Root cause:** `/TN <name>` exits 1 both when the task is missing and when the query fails;
  the two can't be told apart from one call.
- **Fix:** one listing of every task (`schtasks /Query /FO CSV /NH`, `g.TASK_QUERY`,
  `g.task_states`). A task is absent only when a listing that worked doesn't have it; a listing
  that fails (error exit, timeout) is `QUERY_FAILED`, which blocks changes. The listing is kept
  for 10 s and taken fresh for every change. Checked on the Office PC: exit 0, about 1.1 s.
- **Prevention:** `test_a_listing_that_fails_blocks_changes` (integration) and
  `test_task_states_reads_the_full_listing` (unit). Mutation-checked: treating a failed listing
  as empty makes the integration test fail.
- **Lesson:** an exit code that means both "not there" and "couldn't ask" can't prove absence;
  ask a question whose success is unambiguous.

## 2026-11-30: PCM-GPU-008 — the helper treated a failed task query as "GPU Tweak II has no task"
- **Family:** `gpu-controls`
- **Discovered:** 2026-11-30, CodeRabbit follow-up on PR #11 ([r4740404056](https://github.com/newellnarco/PC_Monitor/pull/11#discussion_r4740404056)).
- **Symptom:** the same ambiguity as PCM-READ-006, in the elevated helper that also runs at logon.
- **Root cause:** same as PCM-READ-006.
- **Fix:** `gputweak_check` uses the full listing and refuses ("could not check whether GPU
  Tweak II starts at logon; nothing was changed") when it fails.
- **Prevention:** `test_the_helper_refuses_when_it_cannot_list_tasks`. Mutation-checked.
- **Lesson:** as PCM-GPU-001: every path that writes to the card fails closed on its own check.

## 2026-11-30: PCM-GPU-009 — a helper already running could read a choice whose start then failed
- **Family:** `gpu-controls`
- **Discovered:** 2026-11-30, CodeRabbit follow-up on PR #11 ([r4740416556](https://github.com/newellnarco/PC_Monitor/pull/11#discussion_r4740416556)).
- **Symptom:** the PCM-GPU-002 rollback restored Gaming after a failed start, but a helper that
  was already running (queued, or the logon run) could read Performance in between and apply it.
- **Root cause:** the server's lock was a thread lock inside the server; the helper is another
  process and read the request without it.
- **Fix:** `g.file_lock` (a lock on `gpu_request.lock` next to the request: `msvcrt.locking` on
  Windows, `flock` elsewhere). The server holds it while it publishes, starts the task and, if
  the start fails, restores the previous request; the helper reads the request only while
  holding it.
- **Prevention:** `test_a_running_helper_never_reads_a_choice_whose_start_failed` (a helper
  reads while the start is failing; it gets Gaming) and `test_the_request_lock_is_exclusive_and_times_out`.
  Mutation-checked: without the file lock the helper reads Performance.
- **Lesson:** a lock that guards a file read by another process has to be one that process can see.

## 2026-11-30: PCM-GPU-010 — the request lock had to be writable by the server
- **Family:** `gpu-controls`
- **Discovered:** 2026-11-30, own review while building PCM-GPU-009 (before it was pushed).
- **Symptom:** none shipped. The first version opened the lock file read-write; if the elevated
  helper created it first (at logon, before any change was saved), the server, which isn't
  elevated, may only read files administrators create in `ProgramData\PC Monitor`, so every
  later change would have failed.
- **Root cause:** a lock only needs a handle, but the file was opened for writing.
- **Fix:** the lock file is opened read-only (created if missing).
- **Prevention:** `test_the_request_lock_opens_a_file_it_may_only_read` (a read-only lock file).
  Mutation-checked as a non-root user: with read-write opening it fails. Not checked on the
  Office PC's real folder permissions yet.
- **Lesson:** a file shared by an elevated and a non-elevated process is opened with the least
  access that works.

## 2026-11-30: Correction to PCM-GPU-004 (overlapping saves)
- PCM-GPU-004 said "each helper start sees its own request". That is true only inside the test,
  which read the file during the start call. A queued helper reads the request when it actually
  runs, by then possibly replaced by a newer save ([r4740395975](https://github.com/newellnarco/PC_Monitor/pull/11#discussion_r4740395975)).
- Intended behaviour, now written down in DESIGN.md F20: **latest wins.** The saved request is
  "what the person wants now", not a queue of steps. With the apply task set to Queue
  (PCM-GPU-006) and the read under the request lock (PCM-GPU-009), every save is followed by a
  helper run that starts after it, so the newest saved choice is always the one applied last;
  older choices in between may be skipped, which is correct for settings.
- The test is renamed `test_overlapping_saves_are_published_and_started_one_at_a_time` and its
  docstring says what it does and does not show.

## 2026-11-30: CodeRabbit findings index for PR #11 (follow-ups)
| CodeRabbit follow-up (PR #11) | Valid? | Ledger entry | Family |
|---|---|---|---|
| [Task query: block when absence isn't confirmed (server)](https://github.com/newellnarco/PC_Monitor/pull/11#discussion_r4740395412) | Yes, fixed | PCM-READ-006 | `read-status` |
| [Task query: block when absence isn't confirmed (helper)](https://github.com/newellnarco/PC_Monitor/pull/11#discussion_r4740404056) | Yes, fixed | PCM-GPU-008 | `gpu-controls` |
| [Each helper doesn't read its own request](https://github.com/newellnarco/PC_Monitor/pull/11#discussion_r4740395975) | Partly: the claim in PCM-GPU-004 was wrong and is corrected; per-request delivery is not wanted (latest wins) | PCM-GPU-004 correction | `gpu-controls` |
| [Active helper reads during a failed dispatch](https://github.com/newellnarco/PC_Monitor/pull/11#discussion_r4740416556) | Yes, fixed | PCM-GPU-009 | `gpu-controls` |

## 2026-11-30: PCM-GPU-011 — the admin-only check looked at the Python folder, not what is in it
- **Family:** `gpu-controls`
- **Discovered:** 2026-11-30, CodeRabbit follow-up on PR #11 ([r4740440326](https://github.com/newellnarco/PC_Monitor/pull/11#discussion_r4740440326)),
  then confirmed on the Office PC: 17 `.pyc` files under `C:\Python314\Lib` (5,092 items) are
  owned by the person. An owner can always change a file's permissions, so a program running
  as the person could have replaced cached standard-library code that the elevated helper loads.
- **Symptom:** setup would have accepted `C:\Python314` because the folder itself is admin-only.
- **Root cause:** a child can carry its own ACL or owner, and `-I` doesn't stop system
  site-packages, `.pth` files or `.pyc` caches being used. Windows makes the creator of a file its
  owner, so an elevated Python run writes person-owned `.pyc` files.
- **Fix:** `gpu_acl.ps1`. `Test-AdminOnlyTree` checks every item under the folder (owner and
  write rules) and refuses links. Setup first runs `Repair-AdminOnlyOwners`, which gives items
  owned by someone else to Administrators. It changes only the owner and logs each one. Both
  tasks run `pythonw -I -B` so the helper never writes new cache files.
- **Prevention:** Windows CI `tests/system/test_gpu_windows.py`: an admin-only tree passes; a
  writable `pythonw.exe`, folder or file under it is refused (with a control showing the old
  folder-only check passes it); a person-owned `.pyc` is repaired and then passes; repair
  leaves a writable item refused; a link is refused. Unit: setup repairs before it checks, and
  both tasks use `-I -B`. Checked on the Office PC (read-only, not elevated): after the 17
  owners, nothing else fails and there are no links; the scan takes about 4 s.
- **Not covered:** another elevated Python run after setup can create new person-owned cache
  files. The helper doesn't re-check the tree at each run.
- **Lesson:** check everything the elevated process loads, not the folder that holds it; an
  owner is a writer.

## 2026-11-30: PCM-GPU-006 follow-up — queueing is now tested against Task Scheduler itself
- **Discovered:** 2026-11-30, CodeRabbit follow-up on PR #11 ([r4740431660](https://github.com/newellnarco/PC_Monitor/pull/11#discussion_r4740431660)):
  the earlier test only read the setup script's text.
- **Prevention:** `test_a_change_saved_while_the_helper_runs_is_applied_after_it` (Windows CI)
  registers a throwaway task with the settings exactly as `gpu_setup.ps1` builds them and a
  fake helper. It starts the task, saves a new request while it runs, and starts it again. The
  second run comes after the first and reads the newest request. Its control,
  `test_the_queue_test_can_tell_a_dropped_start`, uses IgnoreNew and sees only one run, which
  shows the test can tell the difference.

## 2026-11-30: CodeRabbit findings index for PR #11 (second follow-ups)
| CodeRabbit follow-up (PR #11) | Valid? | Ledger entry | Family |
|---|---|---|---|
| [Queue policy only checked as text](https://github.com/newellnarco/PC_Monitor/pull/11#discussion_r4740431660) | Yes, fixed (Windows test with a throwaway task) | PCM-GPU-006 follow-up | `gpu-controls` |
| [Children of the Python folder can have their own ACLs](https://github.com/newellnarco/PC_Monitor/pull/11#discussion_r4740440326) | Yes, fixed (confirmed on the Office PC) | PCM-GPU-011 | `gpu-controls` |

## 2026-11-30: PCM-READ-007 — an empty task listing counted as "GPU Tweak II has no task"
- **Family:** `read-status`
- **Discovered:** 2026-11-30, CodeRabbit follow-up on PR #11 ([r4740519536](https://github.com/newellnarco/PC_Monitor/pull/11#discussion_r4740519536)).
- **Symptom:** a listing that exited 0 but held no task rows (empty or unexpected output) gave
  an empty map, so GPU Tweak II looked absent and the helper could write to the card.
- **Root cause:** PCM-READ-006 trusted exit code 0 without looking at what came back.
- **Fix:** `g.task_states` returns None when the output holds no task (Windows always has
  some); the server and the helper treat that as a failed listing.
- **Prevention:** unit `test_an_empty_or_unreadable_listing_is_not_proof_of_absence`,
  integration `test_an_empty_listing_blocks_changes_in_the_server_and_the_helper` (no card
  writes). The fake listing now always includes a Windows task, as a real one does.
  Mutation-checked.
- **Lesson:** a successful exit is not a successful read; check that the answer has the shape
  a real answer always has.

## 2026-11-30: PCM-GPU-012 — the fan loop could follow a choice whose start then failed
- **Family:** `gpu-controls`
- **Discovered:** 2026-11-30, CodeRabbit follow-up on PR #11 ([r4740534465](https://github.com/newellnarco/PC_Monitor/pull/11#discussion_r4740534465)).
- **Symptom:** while the server was starting the helper for Performance, the fan loop could
  read the new request and run the Performance fan curve, even though the start then failed
  and Silent was put back.
- **Root cause:** PCM-GPU-009 put the helper's read under the request lock but not the fan
  loop's (`GpuService.fan_setting`), the other reader of the same file.
- **Fix:** `fan_setting` reads under the same lock with a 0.2 s wait; while a change is being
  started it keeps the last setting; if the lock can't be opened at all it returns driver auto.
- **Prevention:** `test_the_fans_never_follow_a_choice_whose_start_failed`. Mutation-checked.
- **Lesson:** when a file gets a lock, find every reader of it (family rule: test the family).

## 2026-11-30: CodeRabbit findings index for PR #11 (third follow-ups)
| CodeRabbit follow-up (PR #11) | Valid? | Ledger entry | Family |
|---|---|---|---|
| [Empty listing with exit code 0](https://github.com/newellnarco/PC_Monitor/pull/11#discussion_r4740519536) | Yes, fixed | PCM-READ-007 | `read-status` |
| [Fan loop reads the request without the lock](https://github.com/newellnarco/PC_Monitor/pull/11#discussion_r4740534465) | Yes, fixed | PCM-GPU-012 | `gpu-controls` |
| [Latest wins accepted; queueing to be checked on Windows](https://github.com/newellnarco/PC_Monitor/pull/11#discussion_r4740533553) | Yes, covered by the Windows queue test in 66f2ad1 | PCM-GPU-006 follow-up | `gpu-controls` |

## 2026-11-30: Correction to PCM-GPU-011 — owners are no longer "repaired"; cache files are never read
- **Discovered:** 2026-11-30, CodeRabbit follow-up on PR #11 ([r4740597106](https://github.com/newellnarco/PC_Monitor/pull/11#discussion_r4740597106)).
- **What was wrong with the first fix:** giving a person-owned file to Administrators does not
  undo a change the owner may already have made to it, and `-B` only stops Python writing cache
  files, not reading them. Other elevated Python runs can also create person-owned cache files
  after setup.
- **Fix:** `Repair-AdminOnlyOwners` is removed; setup changes nothing in the Python folder. The
  helper's Python starts with `-I -S -B -X pycache_prefix=<Program Files\PC Monitor\pycache>`:
  `pycache_prefix` makes it ignore every `__pycache__` folder next to the code (now or created
  later), and `-S` keeps site-packages and `.pth` files out. `Test-AdminOnlyTree` therefore
  skips `__pycache__` folders and `Lib\site-packages` and refuses any other item a
  non-administrator owns or can write, without changing it.
- **Prevention:** unit `test_the_helper_python_ignores_planted_cache_files` (a planted
  unchecked-hash `.pyc` runs under plain `-I -B` and is ignored under setup's flags, which the
  test reads from `gpu_setup.ps1`; mutation-checked by dropping the prefix),
  `test_the_helper_starts_with_setups_python_flags`; Windows CI
  `test_a_person_owned_file_the_helper_loads_is_refused` and
  `test_cache_folders_and_site_packages_are_not_checked`. Queue test also checks a start after
  the runs ended ([r4740593469](https://github.com/newellnarco/PC_Monitor/pull/11#discussion_r4740593469)).
- **Still not covered:** a later elevated run that changes the standard library itself
  (`Lib\*.py`, `DLLs`). Setup checks once; re-running setup checks again.
- **Lesson:** don't repair what you can't verify; stop loading it instead.

## 2026-11-30: CodeRabbit findings index for PR #11 (fourth follow-ups)
| CodeRabbit follow-up (PR #11) | Valid? | Ledger entry | Family |
|---|---|---|---|
| [Owner repair doesn't establish file integrity; later caches](https://github.com/newellnarco/PC_Monitor/pull/11#discussion_r4740597106) | Yes, fixed (cache files never read) | PCM-GPU-011 correction | `gpu-controls` |
| [Queue test: a start after the helper exits](https://github.com/newellnarco/PC_Monitor/pull/11#discussion_r4740593469) | Yes, added | PCM-GPU-006 follow-up | `gpu-controls` |

## 2026-11-30: PCM-GPU-013 — the elevated helper used the person's Python installation directly
- **Family:** `gpu-controls`
- **Discovered:** 2026-11-30, CodeRabbit follow-up on PR #11 ([r4740692832](https://github.com/newellnarco/PC_Monitor/pull/11#discussion_r4740692832)).
- **Symptom:** none seen. Two gaps: a virtual environment's `pythonw.exe` sits in `Scripts`
  while its standard library lives in the base install, which was not checked; and a check at
  setup can't keep the installation admin-only later (an elevated run can create a
  person-owned standard-library file, and its owner can then make it writable).
- **Root cause:** the task ran the installation it was handed, so its safety depended on that
  installation staying as it was at setup.
- **Fix:** setup refuses a virtual environment or a `._pth` file (`Test-PlainPython`), checks
  the installation, then copies the interpreter and standard library (no caches,
  site-packages, tests, IDLE, Tk, tools or docs; about 40 MB on the Office PC) to
  `Program Files\PC Monitor\python`, gives it to Administrators with admin-only permissions
  (`Copy-PrivatePython`), checks the copy, and registers both tasks on the copy. Changes made
  to the original afterwards don't reach the task. Checked on the Office PC (non-elevated,
  temporary folder): the copy runs with `-I -S -B` and its `sys.path` is only inside the copy.
- **Prevention:** unit `test_the_helper_runs_from_a_checked_private_copy_of_python` (order of
  checks, copy and registration); Windows CI `test_a_virtual_environment_is_refused` and
  `test_the_private_copy_is_admin_only_and_runs_the_helper` (copies the CI Python, checks it,
  loads the helper with nothing on `sys.path` outside the copy). Also, the Queue test now
  waits for the task to stop before its after-exit start ([r4740675589](https://github.com/newellnarco/PC_Monitor/pull/11#discussion_r4740675589)).
- **Lesson:** don't depend on something staying safe; give the elevated process its own copy.

## 2026-11-30: CodeRabbit findings index for PR #11 (fifth follow-ups)
| CodeRabbit follow-up (PR #11) | Valid? | Ledger entry | Family |
|---|---|---|---|
| [Queue test: third start before the task stopped](https://github.com/newellnarco/PC_Monitor/pull/11#discussion_r4740675589) | Yes, fixed | PCM-GPU-006 follow-up (in PCM-GPU-013) | `gpu-controls` |
| [Virtual environment base install; later changes to the install](https://github.com/newellnarco/PC_Monitor/pull/11#discussion_r4740692832) | Yes, fixed (private admin-only copy) | PCM-GPU-013 | `gpu-controls` |

## 2026-11-30: PCM-GPU-014 — the admin-only check translated account names, and on CI it couldn't
- **Family:** `gpu-controls`
- **Discovered:** 2026-11-30, Windows CI on PR #11 (f776d31): six `test_gpu_windows.py` tree
  tests failed with "...\py is owned by" and no owner name, even on a folder given to
  Administrators.
- **Root cause:** `Get-Acl`'s `Owner` is a name, and the check translated names back to SIDs.
  On the CI runner the owner came back with no name, the translation error didn't stop the
  check (the test shell didn't use `$ErrorActionPreference = 'Stop'`), and an empty owner read
  as untrusted. Why the runner gave no name was not found; the Office PC names owners fine.
- **Fix:** `Test-AdminOnlyItem` reads SIDs straight from the security descriptor
  (`GetAccessRules(..., [SecurityIdentifier])`, `GetOwner([SecurityIdentifier])`) and reports
  SIDs. The Windows tests run PowerShell with `$ErrorActionPreference = 'Stop'`. Rechecked on the
  Office PC (non-elevated): `C:\Python314` passes, a folder in the person's temp folder is refused.
- **Prevention:** the same Windows tree tests, now that a silent PowerShell error fails them.
- **Lesson:** compare security identities as SIDs, never as display names; a check run from a
  script must stop on its first error.

## 2026-11-30: PCM-GPU-015 — files setup wrote under Program Files could belong to the person
- **Family:** `gpu-controls`
- **Discovered:** 2026-11-30, CodeRabbit follow-up on PR #11 ([r4740770209](https://github.com/newellnarco/PC_Monitor/pull/11#discussion_r4740770209))
  about the cache folder; the same cause applies to the helper files.
- **Symptom:** none seen. Setup reused `Program Files\PC Monitor\pycache` without checking it,
  so bytecode left there could be read by the elevated helper. And on Windows client editions a
  file an elevated run creates belongs to the person who ran it (PCM-GPU-011 showed this on
  the Office PC), so the copied `gpu_helper.py`, `gpu_control.py` and `gpu_fans.py` could have
  been owned, and so rewritable, by the person.
- **Root cause:** only the Python copy was given to Administrators; the rest of what setup
  wrote kept whatever owner Windows gave it.
- **Fix:** `New-EmptyFolder` recreates the cache folder empty and refuses a link there;
  `Protect-AdminOnly` gives the whole `Program Files\PC Monitor` folder to Administrators with
  admin-only write; `Test-AdminOnlyTree` then checks all of it (and refuses a link at its root)
  before any task is registered.
- **Prevention:** Windows CI `test_setup_protects_what_it_wrote_and_empties_the_cache_folder`
  (a writable helper file and planted bytecode are fixed and cleared; a link as the cache
  folder is refused and its target left alone); unit order check in
  `test_the_helper_runs_from_a_checked_private_copy_of_python`.
- **Lesson:** after writing as an elevated process, set the owner yourself and check the result.

## 2026-11-30: CodeRabbit findings index for PR #11 (sixth follow-ups)
| CodeRabbit follow-up (PR #11) | Valid? | Ledger entry | Family |
|---|---|---|---|
| [Cache prefix folder not checked](https://github.com/newellnarco/PC_Monitor/pull/11#discussion_r4740770209) | Yes, fixed (and the helper files too) | PCM-GPU-015 | `gpu-controls` |
| [Queue test result pending](https://github.com/newellnarco/PC_Monitor/pull/11#discussion_r4740765175) | Waiting on CI, no change needed | PCM-GPU-006 follow-up | `gpu-controls` |

## 2026-11-30: Correction to PCM-GPU-014 — the real cause was Get-Acl failing to load
- The d904666 Windows run (with `$ErrorActionPreference = 'Stop'` in the tests) showed the
  actual error: "The 'Get-Acl' command was found in the module 'Microsoft.PowerShell.Security',
  but the module could not be loaded". On the runner, Windows PowerShell inherits a module path
  that loads the wrong module version. Before that change the error didn't stop the check, so
  `$acl` was empty and every item looked "owned by" nobody. The SID change in PCM-GPU-014 is
  still the better comparison but did not fix this.
- **Fix:** `Test-AdminOnlyItem` reads the security descriptor with
  `(Get-Item -LiteralPath $Path -Force).GetAccessControl()`, which needs no module. The same
  can happen when setup is started from a process that inherits such a module path, so this
  also protects setup on the Office PC.
- **Lesson:** a check that reports "not trusted" must fail loudly when it can't read at all;
  and the earlier entry guessed at a cause before the error was visible: get the error first.

## 2026-11-30: PCM-GPU-016 — the private-copy test counted the helper's own folder as outside
- **Family:** `gpu-controls`
- **Discovered:** 2026-11-30, Windows CI on 2b4b704 (PR #11), the first run where the ACL tests
  could read ACLs at all.
- **Symptom:** `test_the_private_copy_is_admin_only_and_runs_the_helper` failed with the helper
  imported fine (exit 0) but the repo folder listed as a path outside the copy.
- **Root cause:** the test put the repo at `sys.path[0]` and then skipped index 0, but
  `gpu_helper` inserts its own folder at index 0 again, pushing the test's entry to index 1.
  A test bug: the real task's extra entry is `Program Files\PC Monitor`, which setup checks.
- **Fix:** the test leaves out every entry equal to the helper's folder, by value not position.
- **Prevention:** the same test, now passing on Windows CI; it still lists any other entry.
- **Lesson:** filter lists by what an entry is, not where it was put; code under test can
  reorder it.

## 2026-11-30: Ledger ids renumbered on PR #11 before it merged
- PR #10 merged first and took PCM-READ-002, -003, -004 and PCM-ISO-012 for its own entries.
  This PR's entries with those ids, never on main, are now PCM-READ-005 (timed-out GPU Tweak II
  check), PCM-READ-006 (task listing that returned an error), PCM-READ-007 (empty task listing)
  and PCM-ISO-013 (the "no NVIDIA card" test used the real card). Review replies on PR #11
  written before this use the old ids.
- **Lesson:** two open branches pick ids from the same counter; check main's ledger for the
  next free id when merging, not only when writing the entry.

## 2026-11-30: CodeRabbit findings index for PR #11 (seventh follow-ups)
| CodeRabbit follow-up (PR #11) | Valid? | Ledger entry | Family |
|---|---|---|---|
| [Leftover cache folder should be hostile in the test](https://github.com/newellnarco/PC_Monitor/pull/11#discussion_r4740840723) | Yes, fixed in the test (person-owned, Users can modify) | PCM-GPU-015 | `gpu-controls` |
| [Queue test result pending](https://github.com/newellnarco/PC_Monitor/pull/11#discussion_r4740765175) | Resolved: both queue tests passed on Windows CI at a1b8469 | PCM-GPU-006 follow-up | `gpu-controls` |

## 2026-11-30: PCM-DATA-001 — readings and open issues lived only in memory, so a power cut erased them
- **Family:** `data-durability` (new: data the person needs after a crash or power cut is kept
  only in memory, or written in a way a power cut can lose)
- **Discovered:** 2026-11-30, investigating the PC's sudden power losses (9 on 2026-11-29).
- **Symptom:** after every reset the temperature charts were empty and there was no record of
  the temperatures, fan and pump speeds, GPU power or UPS readings in the minutes before it.
  A problem still in progress (a stopped pump, a high temperature) was written to the Events
  list only when it ended, so one still going when the power died was never saved.
- **Root cause:** history was a `deque` in memory; the only file, `last_sample.json`, held one
  reading, every 2 s, without `fsync`; `track_issues` wrote an issue to disk only on clearing.
- **Fix (F23):** a per-day readings log, one line a second, flushed and fsynced each time;
  history reloaded from it at start; `start` / `stop` / `gap` / `power_loss` markers; open
  issues written to `active_issues.json` (temp file, fsync, swap) the moment the set changes,
  and closed at the next start with why they ended.
- **Prevention:** `tests/unit/test_readings_log.py` (fsync on every write, torn last line,
  markers, issues on disk as they start and closed with a reason), integration
  `test_readings_survive_a_hard_kill_and_reload_into_history` (real server killed and
  restarted), system `test_saved_readings_are_on_the_chart_when_the_page_goes_live`.
  Mutation-checked: without the fsync call, without `save_active` in `track_issues`, and
  without the torn-line newline guard, the matching unit tests fail.
- **Lesson:** a monitor exists for the moment the machine fails; anything it records for that
  moment must already be on disk when it happens.

## 2026-11-30: PCM-READ-002 — "no UPS found" and "hidapi missing" were silent
- **Family:** `read-status`
- **Discovered:** 2026-11-30, shutdown investigation: PC Monitor had no UPS readings for part
  of 2026-11-29 and nothing in debug.log said why.
- **Symptom:** `ups_loop` slept 30 s on `StopIteration` (no CyberPower HID device listed)
  with no log line and no field in the snapshot, and returned silently when `hid` could not
  be imported. The page could not tell "no UPS" from "could not read the UPS".
- **Root cause:** the PCM-READ-001 class again: a failed read collapsed into an empty answer.
- **Fix:** `ups_state["err"]` holds the reason (`hidapi not installed…`, `no CyberPower UPS
  found on USB`, `read failed: …`), logged once per change, with `ups reading again` on
  recovery; `power.ups_err` in the snapshot and `ups_err` in every readings line; a stale
  reading with no error says how old it is. A failed `hid.enumerate` counts as a read failure,
  not absence.
- **Prevention:** the `test_ups_*` unit tests in `tests/unit/test_readings_log.py`; integration
  checks that every readings line has a UPS reading or a reason, never neither.
- **Lesson:** every loop that reads hardware says, somewhere the person can see, why it has
  no reading.

## 2026-11-30: PCM-DATA-002 — retention on a clock near 1970 made every write fail
- **Family:** `data-durability`
- **Discovered:** 2026-11-30, writing F23's tests first: with a test clock at t = 1120 s, the
  log's retention cutoff (`t - 7 days`) was negative, Windows' `time.localtime` raised
  `OSError [Errno 22]`, and the whole write failed.
- **Root cause:** a date helper that can't take every time was called inside the write path.
- **Fix:** `_local_day` returns a safe fallback for times Windows refuses; retention then
  deletes nothing.
- **Prevention:** `test_open_issues_are_closed_with_why_they_ended` (early-1970 clock) and
  `test_load_spans_days_filters_by_time_and_skips_bad_lines` (loads from t = 0).
- **Lesson:** housekeeping (pruning) must never be able to fail the write it rides on.

## 2026-11-30: PCM-ISO-006 closed — sampler test now waits for its condition
- **Family:** `test-isolation` (follows the open PCM-ISO-006 entry above)
- **Discovered:** 2026-11-30, it failed again (no `net_offline`) during a full local
  integration run while building F23, then passed four times alone.
- **Fix:** the sampler child polls until `net_offline` is active and history has 5 rows, with
  a 30 s deadline, instead of sleeping a fixed 7.5 s.
- **Prevention:** `test_sampler_snapshot_and_issues` itself. Not mutation-checkable (a race
  under load), recorded so a repeat is recognised.

| Family (added 2026-11-30) | What it covers | Family-level guard |
|---|---|---|
| `data-durability` | Data needed after a crash or power cut is kept only in memory, or written without a flush and fsync, or its housekeeping can fail the write. | `tests/unit/test_readings_log.py` (fsync per write, torn line, issues on disk as they start); integration `test_readings_survive_a_hard_kill_and_reload_into_history`. |

| Id | Entry |
|---|---|
| PCM-DATA-001 | Readings and open issues lived only in memory |
| PCM-READ-002 | "No UPS found" and "hidapi missing" were silent |
| PCM-DATA-002 | Retention on a clock near 1970 made every write fail |


## 2026-11-30: PCM-DATA-003 — F23's own writes could still be lost or misread (PR #10 review)
- **Family:** `data-durability`
- **Discovered:** 2026-11-30, CodeRabbit review of PR #10.
- **Symptom / root cause, one per finding:**
  1. A failed `save_active` was never retried while the set of open issues stayed the same
     ([r4740416486](https://github.com/newellnarco/PC_Monitor/pull/10#discussion_r4740416486)).
  2. The swap of `active_issues.json` used `os.replace`, which on Windows does not force the
     rename itself to disk ([r4740416468](https://github.com/newellnarco/PC_Monitor/pull/10#discussion_r4740416468)).
  3. At start the open issues were cleared from disk before their closures were written, so
     a second power cut in that window lost them
     ([r4740416516](https://github.com/newellnarco/PC_Monitor/pull/10#discussion_r4740416516)).
  4. A sampler line could land between the `stop` marker and closing the log
     ([r4740416460](https://github.com/newellnarco/PC_Monitor/pull/10#discussion_r4740416460)).
  5. `begin_run` returned a gap it had failed to write
     ([r4740416453](https://github.com/newellnarco/PC_Monitor/pull/10#discussion_r4740416453)).
  6. The shut-off check (which can write `power_loss`) started before `begin_run` read the
     last record, so the gap could start at the wrong record
     ([r4740416527](https://github.com/newellnarco/PC_Monitor/pull/10#discussion_r4740416527)).
  7. Retention subtracted 7 x 86400 s, so the spring daylight-saving change moved the cutoff
     a calendar day ([r4740416437](https://github.com/newellnarco/PC_Monitor/pull/10#discussion_r4740416437)).
- **Fix:** (1) `save_active` returns success and `track_issues` retries until it is saved;
  (2) `_durable_replace` uses `MoveFileExW(MOVEFILE_REPLACE_EXISTING | MOVEFILE_WRITE_THROUGH)`
  on Windows and fsyncs the folder elsewhere; (3) the previous run's issues move to
  `active_issues.json.pending`, which `read_active` also reads, and is removed only after
  every closure is written; (4) `end_run` writes `stop` and closes under one lock
  (`write(..., close_after=True)`); (5) an unwritten gap is logged and not returned;
  (6) `start_persistence` runs `begin_run` before the shut-off check; (7) the cutoff is today's
  local date minus 7 calendar days.
- **Prevention:** `test_active_save_is_retried_until_it_succeeds`,
  `test_open_issues_stay_on_disk_until_closed`, `test_stop_is_written_and_the_log_closed_in_one_step`,
  `test_unwritten_gap_is_not_reported_as_saved`,
  `test_gap_is_anchored_to_the_last_record_before_recovery_writes`,
  `test_retention_counts_calendar_days_not_24_hour_blocks`. All failed before the fix. The
  retention test can only fail in a time zone with daylight saving (it fails on this PC,
  Pacific; CI runs in UTC). The write-through rename has no test that could fail: a power
  cut can't be simulated, so it is checked only for replacing the file.
- **Lesson:** a durability feature has to be durable at every step, including its own
  startup and shutdown, and its retries.

## 2026-11-30: PCM-READ-003 — a failed Kernel-Power query read as "no power loss" (PR #10 review)
- **Family:** `read-status`
- **Discovered:** 2026-11-30, CodeRabbit review of PR #10
  ([r4740416507](https://github.com/newellnarco/PC_Monitor/pull/10#discussion_r4740416507)).
- **Symptom:** `-ErrorAction SilentlyContinue` hid any `Get-WinEvent` failure, so a failed
  query printed 0 and was taken as "Windows restarted normally".
- **Fix:** the query uses `-ErrorAction Stop`; "no matching events" prints 0, any other error
  prints `ERR:` and exits 1; Python accepts only a digits-only answer with exit 0, otherwise
  `None` ("cause unknown"). Checked against the real event log on this PC: True for the last
  hour (6:23 AM event), False for a future start time.
- **Prevention:** `test_kernel_power_query_failure_is_not_zero_matches` (5 cases).
- **Lesson:** the PCM-READ-001 class again, in PowerShell: never silence errors around a
  query whose answer is used.

## 2026-11-30: PCM-READ-004 — UPS reading and its reason came from two reads (PR #10 review)
- **Family:** `read-status`
- **Discovered:** 2026-11-30, CodeRabbit review of PR #10
  ([r4740416500](https://github.com/newellnarco/PC_Monitor/pull/10#discussion_r4740416500)).
- **Symptom:** the sampler copied `ups_state` once for the reading and read it again for the
  reason, so a UPS thread update in between could give a reading and a reason together, or
  neither.
- **Fix:** `ups_reading(now)` takes one copy and derives both from it.
- **Prevention:** `test_ups_reading_and_reason_come_from_one_snapshot`; integration check that
  every readings line has exactly one of `ups` and `ups_err`.

## 2026-11-30: PCM-ISO-012 — test checks that could pass without the behaviour (PR #10 review)
- **Family:** `test-isolation`
- **Discovered:** 2026-11-30, CodeRabbit review of PR #10
  ([r4740416588](https://github.com/newellnarco/PC_Monitor/pull/10#discussion_r4740416588),
  [r4740416559](https://github.com/newellnarco/PC_Monitor/pull/10#discussion_r4740416559),
  [r4740416578](https://github.com/newellnarco/PC_Monitor/pull/10#discussion_r4740416578)).
- **Fix:** the fsync spy reads the file at the moment of fsync (the row must already be
  flushed); the sampler child also waits for five rows on disk before exiting; the history
  system test waits for every chart to have drawn over 100 saved points, not only for the
  array to hold them.

## 2026-11-30: CodeRabbit findings index for PR #10
| CodeRabbit finding (PR #10) | Valid? | Ledger entry | Family |
|---|---|---|---|
| [Retention in calendar days](https://github.com/newellnarco/PC_Monitor/pull/10#discussion_r4740416437) | Yes, fixed | PCM-DATA-003 | `data-durability` |
| [Don't report an unwritten gap](https://github.com/newellnarco/PC_Monitor/pull/10#discussion_r4740416453) | Yes, fixed | PCM-DATA-003 | `data-durability` |
| [`stop` must be the last record](https://github.com/newellnarco/PC_Monitor/pull/10#discussion_r4740416460) | Yes, fixed | PCM-DATA-003 | `data-durability` |
| [Durable swap of the active-issues file](https://github.com/newellnarco/PC_Monitor/pull/10#discussion_r4740416468) | Yes, fixed | PCM-DATA-003 | `data-durability` |
| [Use the recovery end time for power events](https://github.com/newellnarco/PC_Monitor/pull/10#discussion_r4740416477) | Not changed: every power-log entry is stamped with when the problem started and says how long it lasted (F4, `track_issues`); interrupted ones follow the same rule and the message says why it ended | — | — |
| [Retry failed active-issue saves](https://github.com/newellnarco/PC_Monitor/pull/10#discussion_r4740416486) | Yes, fixed | PCM-DATA-003 | `data-durability` |
| [UPS reading and reason from one state](https://github.com/newellnarco/PC_Monitor/pull/10#discussion_r4740416500) | Yes, fixed | PCM-READ-004 | `read-status` |
| [Failed Windows query is not zero matches](https://github.com/newellnarco/PC_Monitor/pull/10#discussion_r4740416507) | Yes, fixed | PCM-READ-003 | `read-status` |
| [Keep previous-run issues until closed](https://github.com/newellnarco/PC_Monitor/pull/10#discussion_r4740416516) | Yes, fixed (a closure written just before a second power cut can be written again next time; a duplicate Events line is the accepted cost) | PCM-DATA-003 | `data-durability` |
| [Anchor the gap before recovery writes](https://github.com/newellnarco/PC_Monitor/pull/10#discussion_r4740416527) | Yes, fixed | PCM-DATA-003 | `data-durability` |
| [Restart test without live host probes](https://github.com/newellnarco/PC_Monitor/pull/10#discussion_r4740416539) | Not changed: the test checks what the real `server.py` writes and reloads, which needs its real startup; the probes don't affect any assertion, as in the other real-server tests (`test_single_server_and_log.py`) | — | — |
| [Sampler test: import from the temp copy](https://github.com/newellnarco/PC_Monitor/pull/10#discussion_r4740416552) | Not changed here: that setup is the existing test's (PR #9); data files are already redirected to the temp folder | — | — |
| [Sampler test: wait for five rows on disk](https://github.com/newellnarco/PC_Monitor/pull/10#discussion_r4740416559) | Yes, fixed | PCM-ISO-012 | `test-isolation` |
| [History test without live host probes](https://github.com/newellnarco/PC_Monitor/pull/10#discussion_r4740416572) | Not changed: same reason as the restart test | — | — |
| [History test: chart draws the saved points](https://github.com/newellnarco/PC_Monitor/pull/10#discussion_r4740416578) | Yes, fixed | PCM-ISO-012 | `test-isolation` |
| [Row flushed before fsync](https://github.com/newellnarco/PC_Monitor/pull/10#discussion_r4740416588) | Yes, fixed | PCM-ISO-012 | `test-isolation` |

| Id | Entry |
|---|---|
| PCM-DATA-003 | F23's own writes could still be lost or misread |
| PCM-READ-003 | A failed Kernel-Power query read as "no power loss" |
| PCM-READ-004 | UPS reading and its reason came from two reads |
| PCM-ISO-012 | Test checks that could pass without the behaviour |

## 2026-12-01: PCM-GPU-017 — the power slider showed the card's default, not its current limit
- **Family:** `gpu-controls`
- **Discovered:** 2026-11-30, the person's screenshot of the new GPU card on the Office PC.
- **Symptom:** the card said "Power limit now 300 W" while the Power limit slider sat at 450 W.
- **Root cause:** with no saved choice the page filled the slider with `limits.power_default`
  (450 W) instead of what the card reported (`now.power_limit`).
- **Fix:** no saved choice: the slider shows the current limit; a saved "default" still means
  the default.
- **Prevention:** system test `test_power_slider_starts_at_the_cards_current_limit`
  (mutation-checked: fails on the old page).
- **Lesson:** a control's starting value is what the hardware does now, not what it would do.

## 2026-12-01: PCM-GPU-018 — the server wrote "fans on auto" without the rights to, then showed a cut-off error
- **Family:** `gpu-controls`
- **Discovered:** 2026-11-30, the same screenshot: "Fan control: NVAPI fan control write failed (status …".
- **Symptom:** with nothing chosen, the card showed a fan error, cut off by an ellipsis. The
  full text was "NVAPI fan control write failed (status -137)".
- **Root cause:** -137 is `NVAPI_INVALID_USER_PRIVILEGE`: fan writes need administrator rights,
  reads don't. The fan loop started assuming the fans might be manual and wrote "auto" on its
  first pass from the non-elevated server, every second, failing each time. The fan line used
  the `.sub` style, which never wraps. The integration fake accepted every write, so the
  missing rights never showed in tests; F20 listed "NVAPI fan writes without admin" as not yet
  verified on the PC, and it turned out false.
- **Fix:** the loop reads the coolers first and writes "auto" only if one is manual; -137 reads
  "needs administrator rights"; the fan line wraps.
- **Prevention:** integration `test_fans_already_on_auto_are_left_alone` (a fake that refuses
  every write, as NVAPI does for a non-admin process), `test_fans_left_manual_are_put_back_on_auto`;
  unit `test_a_privilege_failure_says_administrator`; system `test_the_fan_line_shows_the_whole_message`.
  All mutation-checked.
- **Still open:** manual fan settings need the fan loop inside the elevated helper (DESIGN.md F20,
  2026-12-01 note).
- **Lesson:** a fake that accepts every write hides permission failures; fakes for privileged
  calls should be able to refuse.

## 2026-12-01: PCM-GPU-019 — the shut-off warning kept counting shut-offs from the old power supply
- **Family:** `gpu-controls`
- **Discovered:** 2026-11-30; the person replaced the power supply (now an MSI 850 W ATX 3.x unit)
  that morning, and the card still warned about shut-offs from before.
- **Root cause:** the warning counted every hard shut-off in 30 days, with no way to say the
  hardware behind them was gone.
- **Fix:** an "I replaced the power supply" button saves `psu_replaced_at`; shut-offs that ended
  before it no longer count. A new shut-off brings the warning back.
- **Prevention:** unit `test_performance_warning_ignores_shut_offs_before_the_power_supply_change`,
  `test_settings_accept_only_a_past_power_supply_change`; system
  `test_the_power_supply_button_saves_the_change`. All mutation-checked.
- **Lesson:** a warning based on history needs a way to mark that the cause was fixed.

## 2026-12-01: PCM-PROC-005 — a deploy restart stopped another app on the PC
- **Family:** `process`
- **Discovered:** 2026-11-30, deploying PR #11 to the Office PC.
- **Symptom:** the restart step also stopped the person's MRC Publisher
  (`C:\Dev\MRC\Publisher\app.py`); it was started again within a minute.
- **Root cause:** the restart matched every `pythonw.exe` whose command line contained
  `app.py`, not only PC Monitor's.
- **Fix:** restarts match only command lines that name `C:\Users\jason\pc-monitor` or run
  `C:\Python314\pythonw.exe` with that folder as the working directory, and list what they will
  stop before stopping it.
- **Prevention:** none automated (the restart runs by hand on the PC); recorded here and in the
  project notes.
- **Lesson:** on a shared PC, match processes by full path, never by a bare script name.

## 2026-11-30: PCM-POWER-001 — short switches to battery and UPS warnings left no trace
- **Family:** `power-visibility`
- **Discovered:** 2026-11-30, shutdown investigation (project thread "Find cause of PC
  shutdown and restart"); owner: "anyway to monitor the apc for surges or other anomolies?"
- **Symptom:** the PC lost power 10 times in two days. PC Monitor read the UPS only every 2 s
  and only mains volts, load, runtime and on-battery, so a switch to battery under 2 s, AVR
  boosting, an overload flag, a weak battery or a failed self-test would not show anywhere.
- **Root cause:** F9 read the reports NUT names and stopped there; nobody had read this unit's
  own HID report descriptor to see what else it reports.
- **Fix:** F21. Read the descriptor (battery voltage, status flags, Boost / Overload, Test,
  VA); watch the status report every 0.25 s between full readings and log each switch to
  battery in the permanent power log; `ups_issues` raises sag / surge, boost, overload, weak
  battery and self-test issues.
- **Prevention:** `tests/unit/test_ups_alerts.py` (this unit's real report bytes, every issue
  edge, the transfer watcher), `tests/integration/test_ups_alerts_loop.py` (a 0.5 s drop between
  full readings is caught), `test_power_card_shows_ups_battery_and_self_test`. Mutation-checked:
  every new unit and integration test failed before the server code; the system test fails
  with the previous `index.html`.
- **Lesson:** read a device's own descriptor for everything it can report, and sample
  events faster than the readings you display.

| Family (added 2026-11-30) | What it covers | Family-level guard |
|---|---|---|
| `power-visibility` | A power event (sag, surge, switch to battery, overload, failing battery) that the hardware reports, or that happens between samples, leaves no trace in PC Monitor. | `tests/unit/test_ups_alerts.py::test_ids_are_power_issues_so_they_are_kept_on_disk` and the transfer-watcher tests. |

## 2026-11-30: PCM-CI-001 — CI paused on GitHub; checks run locally (owner rule)
- **Family:** `process`
- **Discovered:** 2026-11-30, owner: "keep releasing but no longer use github action minutes
  for CI. just do your own checks and then release. Muther will be setting you up with a local
  runner for CI."
- **Symptom:** every push and PR update spent GitHub Actions minutes.
- **Fix:** `ci.yml` runs only on `workflow_dispatch`; the old triggers are parked in a comment.
  Merges follow a local run of the full suite, lint and page script check.
- **Prevention:** `test_ci_never_starts_by_itself` fails if an automatic trigger comes back
  before the local runner does. Mutation-checked: with the previous `ci.yml` it fails.
- **Lesson:** with no CI on GitHub, the PR must say which checks ran locally and their result.

## 2026-11-30: PCM-READ-008 — temperature cards started at different times, Motherboard line stepped
- **Family:** `read-status`
- **Discovered:** 2026-11-30, the person: "not all card buffers are staying the same", with a
  screenshot taken a few minutes after the app restarted.
- **Symptom:** the GPU line started first; the CPU line about 13 s later; the Motherboard line
  started at about 82 °F and jumped to about 100 °F. (First filed as PCM-READ-003; renumbered on rebase
  because PR #10 took that id.)
- **Root cause:** the server added history rows from its first second. The GPU reading
  (nvidia-smi) is there at once, but the CPU and board readings come from
  LibreHardwareMonitor, which answers a few seconds later. Until then the CPU was empty and
  the Motherboard series was filled from the ACPI thermal zone, a different sensor, so one
  series showed two sensors with a step between them. The cards' buffers are the same; the
  readings in them were not.
- **Fix:** history rows start once LibreHardwareMonitor has answered (or after 30 s), so all
  three series start in the same row. Once the board's own sensor has been seen, a missing
  board reading is a gap, never the ACPI zone. The over-limit alert still uses any reading.
- **Prevention:** unit `test_motherboard_reading_never_mixes_sensors`,
  `test_history_waits_for_librehardwaremonitor`; integration
  `test_history_rows_start_with_every_sensor` (LibreHardwareMonitor answers 3 s late, then
  drops out). Mutation-checked: making `pick_board_temp` fall back to ACPI, or
  `history_ready` always true, fails them.
- **Lesson:** one series must come from one sensor; when a source substitutes for another,
  say so (a gap) instead of splicing them.

| Id | Entry |
|---|---|
| PCM-READ-008 | Temperature cards started at different times, Motherboard line stepped |

## 2026-11-30: PCM-READ-009 — a history row could mix two views of LibreHardwareMonitor
- **Family:** `read-status`
- **Discovered:** 2026-11-30, CodeRabbit review of PR #12
  ([r4743378509](https://github.com/newellnarco/PC_Monitor/pull/12#discussion_r4743378509)).
- **Symptom:** possible, not seen: if LibreHardwareMonitor answered after the sampler had read
  the CPU and board values but before the history gate read its timestamp, the first row
  would have no CPU and the ACPI zone as the board, which is what PCM-READ-008 set out to
  prevent.
- **Root cause:** the sampler read the shared `lhm_state` several times in one pass while the
  LibreHardwareMonitor thread could update it in between.
- **Fix:** the sampler copies `lhm_state` once per pass and uses only that copy.
- **Prevention:** integration `test_history_row_uses_one_view_of_librehardwaremonitor`
  simulates the in-between state (the "ok" read is stale while "at" is new). Before the fix
  it wrote `[45.0, None, 27.0]` rows; after, every row has all three.
- **Lesson:** a loop that reads state another thread writes takes one snapshot per pass.

## 2026-11-30: PCM-ISO-015 — the new sampler test used the checkout, kept saved limits, and slept
- **Family:** `test-isolation`
- **Discovered:** 2026-11-30, CodeRabbit review of PR #12
  ([r4743378527](https://github.com/newellnarco/PC_Monitor/pull/12#discussion_r4743378527),
  [r4743378536](https://github.com/newellnarco/PC_Monitor/pull/12#discussion_r4743378536),
  [r4743378549](https://github.com/newellnarco/PC_Monitor/pull/12#discussion_r4743378549)).
- **Symptom:** `test_history_rows_start_with_every_sensor` imported `server` from the checkout
  (so `ACTIVE_FILE` and the readings folder pointed there), kept the developer's saved
  `temp_targets` and `fan_ranges`, waited with fixed sleeps, and could pass without seeing
  the dropout (a run of 38.0 rows met its check), or without telling a gap from the ACPI
  fallback on a PC with no thermal zone.
- **Root cause:** written before PR #9 and #10 added those settings and files, and copied an
  older child-process pattern.
- **Fix:** the child runs from its own copy of the app (and checks it imported that copy),
  points every runtime file there, loads `FACTORY_SETTINGS`, fakes one ACPI zone at 27.0 °C so
  a fallback is visible, and waits for each phase with a deadline: two passes before
  LibreHardwareMonitor answers, three rows after, then a row with a gap.
- **Prevention:** the rewritten test, mutation-checked: with `pick_board_temp` falling back
  to ACPI it fails ("timed out waiting for a row after the dropout").
- **Lesson:** new child-process tests start from the newest fixture (`CHILD`), not an old copy.

| CodeRabbit finding (PR #12) | Valid? | Ledger entry | Family |
|---|---|---|---|
| [Read LibreHardwareMonitor state once per pass](https://github.com/newellnarco/PC_Monitor/pull/12#discussion_r4743378509) | Yes, fixed | PCM-READ-009 | `read-status` |
| [Import the child server from an isolated app copy](https://github.com/newellnarco/PC_Monitor/pull/12#discussion_r4743378527) | Yes, fixed | PCM-ISO-015 | `test-isolation` |
| [Reset all child settings from FACTORY_SETTINGS](https://github.com/newellnarco/PC_Monitor/pull/12#discussion_r4743378536) | Yes, fixed | PCM-ISO-015 | `test-isolation` |
| [Wait for sampler outcomes instead of fixed delays](https://github.com/newellnarco/PC_Monitor/pull/12#discussion_r4743378549) | Yes, fixed | PCM-ISO-015 | `test-isolation` |

| Id | Entry |
|---|---|
| PCM-READ-009 | A history row could mix two views of LibreHardwareMonitor |
| PCM-ISO-015 | The new sampler test used the checkout, kept saved limits, and slept |

## 2026-11-30: PCM-POWER-002 — Power card didn't colour a weak charged battery
- **Family:** `power-visibility`
- **Discovered:** 2026-11-30, CodeRabbit review of PR #16 ([r4743857528](https://github.com/newellnarco/PC_Monitor/pull/16#discussion_r4743857528)).
- **Symptom:** a charged battery at 25.8 V raised `power_battery_v` in Events, but the card's
  battery voltage stayed plain; its colour followed only the self-test.
- **Fix:** the card applies the same rule (charged, on mains, below 1.08 × nominal) and colours
  the voltage yellow.
- **Prevention:** `test_power_card_colours_a_weak_charged_battery` (25.8 V warn, 25.9 V ok).
  Mutation-checked against the previous `index.html`: both cases fail.
- **Lesson:** the page and the Events rule must apply the same thresholds.

## 2026-11-30: PCM-POWER-003 — a lost USB read was counted as time on battery
- **Family:** `power-visibility`
- **Discovered:** CodeRabbit review of PR #16 ([r4743857541](https://github.com/newellnarco/PC_Monitor/pull/16#discussion_r4743857541)).
- **Symptom:** a switch to battery left open when a status read failed was closed by the next
  good reading 10 s later, logging the communication gap as battery time.
- **Fix:** `UpsTransferWatch.reset()` drops an open switch whenever a status or full read fails.
- **Prevention:** `test_transfer_watch_reset_drops_an_open_switch`,
  `test_a_failed_status_read_drops_an_open_switch`. Mutation-checked: both fail without it.
- **Lesson:** "can't read" is not "on battery" (`read-status` again).

## 2026-11-30: PCM-POWER-004 — full readings didn't reach the transfer watcher
- **Family:** `power-visibility`
- **Discovered:** CodeRabbit review of PR #16 ([r4743857552](https://github.com/newellnarco/PC_Monitor/pull/16#discussion_r4743857552)).
- **Symptom:** a switch to battery seen only by the 2 s full reading was never logged.
- **Fix:** `ups_read` feeds its status to the watcher (`_ups_note_status`).
- **Prevention:** `test_a_switch_seen_by_the_full_reading_is_closed_by_the_status_poll`.
  Mutation-checked.
- **Lesson:** every path that observes the status must feed the same watcher.

## 2026-11-30: PCM-POWER-005 — stale 0 V judged as mains after power came back
- **Family:** `power-visibility`
- **Discovered:** CodeRabbit review of PR #16 ([r4743857565](https://github.com/newellnarco/PC_Monitor/pull/16#discussion_r4743857565)).
- **Symptom:** a full reading taken on battery holds `input_v` 0; when the status poll saw mains
  return, `ups_issues` could report "Mains voltage out of range: 0 V" until the next reading.
- **Fix:** `ups_read` records `input_v_on_mains`; when mains returns after a reading taken on
  battery, `input_v` is cleared until the next full reading.
- **Prevention:** `test_mains_back_after_a_battery_full_reading_has_no_stale_voltage`.
  Mutation-checked.
- **Lesson:** a value read in one state must not be judged in another.

## 2026-11-30: PCM-ISO-016 — transfer duration depended on host speed
- **Family:** `test-isolation`
- **Discovered:** CodeRabbit review of PR #16 ([r4743857578](https://github.com/newellnarco/PC_Monitor/pull/16#discussion_r4743857578)).
- **Symptom:** the loop test used real sleeps, so a busy host could stretch the measured switch
  past the asserted limit.
- **Fix:** the transfer clock is `server._now`; the test's fake sleep advances a fake clock and
  asserts exact times (start 1000.25, 0.5 s).
- **Prevention:** `tests/integration/test_ups_alerts_loop.py`.
- **Lesson:** time-measuring code takes an injectable clock.

## 2026-11-30: PCM-CICHECK-007 — trigger test stopped at an unindented comment
- **Family:** `ci-check-accuracy`
- **Discovered:** CodeRabbit review of PR #16 ([r4743857589](https://github.com/newellnarco/PC_Monitor/pull/16#discussion_r4743857589)).
- **Symptom:** `test_ci_never_starts_by_itself` read the `on:` block only up to the first
  unindented comment, so a `push:` after one would have passed.
- **Fix:** `ci_triggers` skips comments and blank lines and stops only at the next top-level key.
- **Prevention:** `test_trigger_reader_sees_past_comments` (three layouts, including the one
  from the review).
- **Lesson:** a YAML comment never ends a block; parse to the next key.

## 2026-11-30: CodeRabbit findings index for PR #16
| CodeRabbit finding (PR #16) | Valid? | Ledger entry | Family |
|---|---|---|---|
| [Colour the battery voltage like the Events rule](https://github.com/newellnarco/PC_Monitor/pull/16#discussion_r4743857528) | Yes, fixed | PCM-POWER-002 | `power-visibility` |
| [Drop an open switch when a status read fails](https://github.com/newellnarco/PC_Monitor/pull/16#discussion_r4743857541) | Yes, fixed | PCM-POWER-003 | `power-visibility` |
| [Feed full readings to the transfer watcher](https://github.com/newellnarco/PC_Monitor/pull/16#discussion_r4743857552) | Yes, fixed | PCM-POWER-004 | `power-visibility` |
| [Don't judge battery-time voltage as mains](https://github.com/newellnarco/PC_Monitor/pull/16#discussion_r4743857565) | Yes, fixed | PCM-POWER-005 | `power-visibility` |
| [Deterministic clock in the loop test](https://github.com/newellnarco/PC_Monitor/pull/16#discussion_r4743857578) | Yes, fixed | PCM-ISO-016 | `test-isolation` |
| [Trigger test must read past comments](https://github.com/newellnarco/PC_Monitor/pull/16#discussion_r4743857589) | Yes, fixed | PCM-CICHECK-007 | `ci-check-accuracy` |

## 2026-12-01: PCM-GPU-020 — a failed recovery marked unknown fans as "auto"
- **Family:** `gpu-controls`
- **Discovered:** CodeRabbit on PR #14 ([r4744299871](https://github.com/newellnarco/PC_Monitor/pull/14#discussion_r4744299871)).
- **Symptom:** none seen. Fans left manual by an earlier server, then three failed reads: `restore_auto` wrote nothing (state unknown) but still set the state to auto, so the first read that worked no longer put the fans back on auto.
- **Root cause:** `manual = False` ran whether or not the auto write happened.
- **Fix:** the state becomes auto only after the write; unknown stays unknown.
- **Prevention:** integration `test_fans_left_manual_are_restored_after_reads_recover` (bounded, mutation-checked).
- **Lesson:** record a state change only when the change was made.

## 2026-12-01: PCM-PAGE-011 — the shut-off warning read card limits that can be missing
- **Family:** `page-startup`
- **Discovered:** CodeRabbit on PR #14 ([r4744299889](https://github.com/newellnarco/PC_Monitor/pull/14#discussion_r4744299889)).
- **Symptom:** none seen. With the card unreadable (`limits` null) and a recent shut-off, the GPU card's render threw before showing anything.
- **Fix:** the warning says "Full GPU power" when the limits are unknown and keeps its button.
- **Prevention:** system `test_the_power_supply_warning_without_card_limits` (mutation-checked).
- **Lesson:** every field a degraded answer can null needs a guard where it is read.

## 2026-12-01: PCM-LAYOUT-015 — the power supply button lost keyboard focus on each refresh
- **Family:** `layout-interaction` (same as PCM-LAYOUT-014)
- **Discovered:** CodeRabbit on PR #14 ([r4744299889](https://github.com/newellnarco/PC_Monitor/pull/14#discussion_r4744299889), second part).
- **Fix:** the GPU card puts focus back on `#gPsu` after rebuilding its messages.
- **Prevention:** system `test_the_power_supply_button_keeps_focus_and_reports_a_failed_save` (mutation-checked).
- **Lesson:** a new control in a refreshed area needs the same focus rule as its neighbours.

## 2026-12-01: PCM-GPU-021 — the power supply button confirmed a save the server refused
- **Family:** `gpu-controls`
- **Discovered:** CodeRabbit on PR #14 ([r4744299904](https://github.com/newellnarco/PC_Monitor/pull/14#discussion_r4744299904)).
- **Fix:** the toast checks the response; a refused or failed save says the warning stays.
- **Prevention:** the same system test as PCM-LAYOUT-015 (a 400 answer shows "Could not save").
- **Lesson:** check `response.ok` before telling the person something was saved.

## 2026-12-01: CodeRabbit findings index for PR #14
| CodeRabbit finding (PR #14) | Valid? | Ledger entry | Family |
|---|---|---|---|
| [Keep the fan state unknown when recovery performs no reset](https://github.com/newellnarco/PC_Monitor/pull/14#discussion_r4744299871) | Yes, fixed | PCM-GPU-020 | `gpu-controls` |
| [Handle warnings when GPU limits are unavailable](https://github.com/newellnarco/PC_Monitor/pull/14#discussion_r4744299889) | Yes, fixed | PCM-PAGE-011 | `page-startup` |
| [Preserve focus on the replacement button](https://github.com/newellnarco/PC_Monitor/pull/14#discussion_r4744299889) | Yes, fixed | PCM-LAYOUT-015 | `layout-interaction` |
| [Check the save response before confirming success](https://github.com/newellnarco/PC_Monitor/pull/14#discussion_r4744299904) | Yes, fixed | PCM-GPU-021 | `gpu-controls` |
| [Add the required crowded-layout case](https://github.com/newellnarco/PC_Monitor/pull/14#discussion_r4744299926) | Yes, test added (`test_the_fan_message_fits_a_crowded_layout`); no failure, so no entry | PCM-GPU-018 follow-up | `layout-interaction` |

## 2026-12-01: PCM-INPUT-004 — a settings save that failed to write still changed the running settings
- **Family:** `input-validation`
- **Discovered:** CodeRabbit on PR #14 ([r4744414207](https://github.com/newellnarco/PC_Monitor/pull/14#discussion_r4744414207)).
- **Symptom:** none seen. When `settings.json` could not be written, POST /api/settings answered 400 but the new values were already applied in memory, so the page's "the warning stays" message after a failed power supply save could be untrue until the next restart.
- **Root cause:** `apply_settings` changed the live dictionary before the file write, and nothing put it back when the write raised.
- **Fix:** the handler copies the settings first and restores them if the write fails.
- **Prevention:** integration `test_a_settings_save_that_fails_changes_nothing` (mutation-checked).
- **Lesson:** a save that reports failure must leave every copy of the state as it was.

## 2026-12-01: PCM-INPUT-005 — a power supply time slightly in the future was stored as is
- **Family:** `input-validation`
- **Discovered:** CodeRabbit on PR #14 (review body, [server.py:196](https://github.com/newellnarco/PC_Monitor/pull/14#pullrequestreview-6118993585)).
- **Symptom:** none seen. A time up to 60 s ahead of the server clock was saved, so a hard shut-off ending in that window would not bring the warning back.
- **Fix:** the stored time is capped at the server's current time.
- **Prevention:** integration `test_a_power_supply_time_is_never_stored_in_the_future` (mutation-checked).
- **Lesson:** clamp a client clock to the server clock before using it as a cut-off.

## 2026-12-01: CodeRabbit findings index for PR #14 (follow-ups)
| CodeRabbit finding (PR #14) | Valid? | Ledger entry | Family |
|---|---|---|---|
| [A failed settings save still changes memory](https://github.com/newellnarco/PC_Monitor/pull/14#discussion_r4744414207) | Yes, fixed | PCM-INPUT-004 | `input-validation` (CodeRabbit suggested `test-isolation`; the defect is in the handler, not the tests) |
| [Cap the stored replacement time at now (server.py:196)](https://github.com/newellnarco/PC_Monitor/pull/14#pullrequestreview-6118993585) | Yes, fixed | PCM-INPUT-005 | `input-validation` |

## 2026-12-01: PCM-DATA-004 — a settings write that failed partway could leave a half file
- **Family:** `data-durability` (same as PCM-DATA-003)
- **Discovered:** CodeRabbit on PR #14 ([r4744499300](https://github.com/newellnarco/PC_Monitor/pull/14#discussion_r4744499300)).
- **Symptom:** none seen. `settings.json` was opened in write mode, so a full disk or power cut mid-write left it truncated, and the next start ignored it and used defaults (every saved preference lost).
- **Root cause:** the settings save never moved to the temp-file-and-swap pattern PCM-DATA-003 gave the other state files.
- **Fix:** write `settings.json.tmp`, fsync, then the written-through `_durable_replace`.
- **Prevention:** integration `test_a_settings_write_that_fails_midway_keeps_the_old_file` (mutation-checked).
- **Lesson:** every file the app writes in place needs the same swap, not only the newest one.

## 2026-12-01: PCM-GPU-022 — a lost answer was reported as a refused power supply save
- **Family:** `gpu-controls`
- **Discovered:** CodeRabbit on PR #14 ([r4744499300](https://github.com/newellnarco/PC_Monitor/pull/14#discussion_r4744499300), first part).
- **Symptom:** none seen. If the request reached the server but the answer was lost, the page said "the warning stays" though the change might be saved.
- **Fix:** no answer says "Could not confirm the power supply change; the card shows what was saved"; only a refusal says the warning stays.
- **Prevention:** system `test_the_power_supply_button_says_so_when_the_answer_is_lost` (mutation-checked).
- **Lesson:** a network failure is "unknown", not "failed".

## 2026-12-01: CodeRabbit findings index for PR #14 (second follow-ups)
| CodeRabbit finding (PR #14) | Valid? | Ledger entry | Family |
|---|---|---|---|
| [A lost answer is reported as "the warning stays"](https://github.com/newellnarco/PC_Monitor/pull/14#discussion_r4744499300) | Yes, fixed | PCM-GPU-022 | `gpu-controls` (CodeRabbit suggested `test-isolation`; the defect is in the page) |
| [Write settings with a temp file and atomic replace](https://github.com/newellnarco/PC_Monitor/pull/14#discussion_r4744499300) | Yes, fixed | PCM-DATA-004 | `data-durability` (CodeRabbit suggested `test-isolation`) |

## 2026-11-30: PCM-CI-002 — automatic CI moves to Muther's local runner (owner rule 16 amended)
- **Family:** `process`
- **Discovered:** 2026-11-30. The PCM-CI-001 pause said the triggers come back "when the local
  runner is in place"; Muther registered `muther-pc-monitor-linux` (labels `self-hosted, linux,
  mother`) at 19:04Z. She has no Windows runner for PC Monitor yet ("needs the runner broker,
  slice C2").
- **Symptom:** with CI only by hand, nothing checked a PR automatically; the owner's rule was
  still "no GitHub Actions minutes".
- **Root cause:** not a failure; the rule's condition ("until the local runner is in place")
  was met for Linux only.
- **Fix:** `pull_request` and `push` to main are back. Linux jobs use the fleet's local-first
  `runs-on` (hosted only with `vars.HOSTED_OK`, or for a fork's PR). The Windows `tests` job
  runs only by hand, with `HOSTED_OK`, or on `vars.WINDOWS_RUNNER`; otherwise it is skipped and
  "CI passed" logs "Windows tests not run automatically: run them locally before release
  (owner rule 16)". `lint` falls back to the runner's `python3` in a venv if `setup-python`
  fails, and gets Node from `setup-node` (Muther's image has none).
- **Prevention:** `test_ci_never_starts_by_itself_on_github_minutes` evaluates each job's
  `if:` and `runs-on:` for every automatic event and fails on any GitHub-hosted runner; it
  replaces `test_ci_never_starts_by_itself` (PCM-CI-001), which would now fail by design.
  `test_ci_fork_prs_never_reach_the_owners_pc`, `test_ci_passed_skips_windows_tests_only_when_they_were_off`,
  `test_ci_passed_script`. Mutation-checked: the guard fails on the hosted `ci.yml` from before
  rule 16 (b1176be), on #16's dispatch-only `ci.yml` (no automatic triggers), with `lint` on
  `ubuntu-latest`, and with the `tests` condition loosened; the fork test fails without the
  fork gate; `test_ci_passed_script` fails when any `tests` skip is accepted. These now run on
  every automatic run in `lint` (`pytest --noconftest tests/unit/test_check_docs.py`).
- **Lesson:** a rule with an "until" names its end condition; when it's met, amend the rule
  with a date instead of deleting it, and test the new limit (no hosted minutes by itself)
  rather than the old mechanism (no triggers).
## 2026-11-30: PCM-LAYOUT-016 — Lighting card content reused the resize grip's class name
- **Family:** `layout-interaction`
- **Discovered:** 2026-11-30, building F24 (Lighting card), local system tests.
- **Symptom:** `test_cards_never_get_smaller_than_their_content` failed with "strict mode
  violation: `[data-card="rgb"] .rs` resolved to 4 elements". The speed row's label, slider
  and value carried `class="rs"`, the class the layout code gives each card's resize grip.
- **Root cause:** a short class name picked for "rgb speed" was already a layout class. The
  layout code and the tests find the grip by that class, so the card would have resized from
  the wrong element too (`handle.classList.contains('rs')`).
- **Fix:** the card's own classes are `rgbc` and `rgbs`.
- **Prevention:** `test_every_card_has_exactly_one_resize_grip` (family-level: any card
  content that reuses `.rs` fails it). Mutation-checked: putting `class="rs"` back fails it.
- **Lesson:** card content gets prefixed class names; layout classes (`rs`, `card`, `graph`)
  are reserved.

## 2026-11-30: PCM-ISO-017 — fake OpenRGB checked before the last packet arrived
- **Family:** `test-isolation`
- **Discovered:** 2026-11-30, building F24, `test_saved_choice_is_applied_again_when_openrgb_comes_back`
  failed with `[1101] == [1101, 1050]`.
- **Root cause:** the SDK client doesn't wait for an answer to write packets, so the test read
  the fake server's packet list while its thread was still reading the last one.
- **Fix:** `FakeOpenRGB.writes(wait_for=n)` waits (up to 3 s) for n write packets; the
  "nothing more was sent" check waits 0.2 s first.
- **Prevention:** every write assertion in `tests/integration/test_rgb_api.py` goes through
  `writes(n)`; ran the file three times in a row without a failure.
- **Lesson:** a fake server's record is only complete once its reader has caught up; wait for
  the count you expect, as PCM-ISO-012 did for rows on disk.

| Id | Entry |
|---|---|
| PCM-LAYOUT-016 | Lighting card content reused the resize grip's class name |
| PCM-ISO-017 | Fake OpenRGB checked before the last packet arrived |

## 2026-11-30: PCM-INPUT-006 — a refused POST was answered without reading its body
- **Family:** `input-validation`
- **Discovered:** 2026-11-30, running the full suite on the Office PC for PR #15 (owner's new
  rule: run CI locally, not on GitHub Actions). `test_gpu_api.py::test_other_origins_are_forbidden`
  failed with a connection reset instead of 403.
- **Symptom:** a POST from another Origin (or to an unknown path) sometimes got a TCP reset
  on Windows rather than the 403 answer.
- **Root cause:** `do_POST` answered 403 and closed without reading the request body. Windows
  resets a connection that is closed with unread data, and the reset can arrive before the
  client reads the answer. Linux usually delivers the answer first, so Linux runs passed.
- **Fix:** `Handler._drain()` reads (and drops) a body of up to 1 MB before the 403.
- **Prevention:** `test_refused_post_reads_the_body_before_answering`, for every POST path
  plus an unknown one, checks the handler consumed every byte; it doesn't depend on the OS.
  Mutation-checked: without `_drain` all 7 cases fail.
- **Lesson:** every early answer to a request with a body reads the body first.

| Id | Entry |
|---|---|
| PCM-INPUT-006 | A refused POST was answered without reading its body |

## 2026-11-30: PCM-READ-010 — the lighting read waited 2 s or more when OpenRGB was missing
- **Family:** `read-status`
- **Discovered:** 2026-11-30, full suite on the Office PC for PR #15 after merging main:
  `test_lighting_card_says_when_openrgb_is_not_running` saw "Could not read the lighting
  (no answer)" and the page logged `Lighting read failed: no answer`.
- **Symptom:** with nothing on the OpenRGB port, `/api/rgb` took 2 s per connect on Windows,
  and a read queued behind the 30 s watcher's own attempt took 4 s or more. On a busy PC that
  passed the page's 8 s limit, so the card said the read failed instead of "OpenRGB isn't
  running". Linux refuses a closed port at once, so the sandbox run passed.
- **Root cause:** the connect used the 2 s read timeout; Windows retries a refused SYN on
  localhost for about 2 s before giving up.
- **Fix:** `CONNECT_TIMEOUT = 0.5` for the connect only (OpenRGB on this PC answers in
  milliseconds); reads keep 2 s.
- **Prevention:** `test_connect_gives_up_fast_when_openrgb_is_missing` checks the timeout the
  connect is given, so it fails on any OS. Mutation-checked: with the old connect it fails.
- **Lesson:** a probe of a local service that may be absent needs its own short connect
  timeout; Windows doesn't fail fast on a closed port.

| Id | Entry |
|---|---|
| PCM-READ-010 | The lighting read waited 2 s or more when OpenRGB was missing |

## 2026-12-01: PCM-LAYOUT-017 — a four-digit speed did not fit the network tiles
- **Family:** `layout-interaction`
- **Discovered:** 2026-11-30, PR #14 full suite in the cloud sandbox: four layout tests failed with `net: number clipped "1788"` after the live speed test measured 1.8 Gb/s.
- **Symptom:** Max down showed "1788" cut off in a 300 px network card. The person's line is slower today, but any line over 999 Mb/s (or a 2.5 Gb link's "Down now") would cut off.
- **Root cause:** four tiles at 26 px bold leave about 60 px each; four digits need more.
- **Fix:** the network row (`.stats.netrow`) uses 22 px numbers.
- **Prevention:** system `test_network_tiles_fit_four_digit_speeds` checks all four tiles with 2500/2500/2489/1788 at the default width (mutation-checked: fails at 26 px).
- **Lesson:** size a tile for the largest value the hardware can produce, not today's reading.

## 2026-12-01: PCM-ISO-018 — layout tests depended on the live internet speed test
- **Family:** `test-isolation`
- **Discovered:** same run as PCM-LAYOUT-017. The same tests passed or failed depending on whether the real speed test against Cloudflare finished during them, and on how fast the line was.
- **Root cause:** every test that started `server.py` ran the real speed test loop, so tests measured live network data.
- **Fix:** `PC_MONITOR_SPEEDTEST=0` stops the loop from starting; all four places that start `server.py` in tests set it. Tests that need speed values give them through a page route.
- **Prevention:** unit `test_the_speed_test_stays_off_when_the_tests_turn_it_off` and family-level `test_every_test_server_runs_without_the_live_speed_test` (any new test that starts `server.py` without the switch fails). Both mutation-checked.
- **Lesson:** a test server must not reach the internet on its own; outside data comes in through a fake or a route.

| Id | Entry |
|---|---|
| PCM-LAYOUT-017 | A four-digit speed did not fit the network tiles |
| PCM-ISO-018 | Layout tests depended on the live internet speed test |

## 2026-12-01: CodeRabbit findings index for PR #18
| CodeRabbit finding (PR #18) | Valid? | Ledger entry | Family |
|---|---|---|---|
| [Add the required crowded-layout case](https://github.com/newellnarco/PC_Monitor/pull/18#discussion_r4744965640) | Yes, test added (`test_network_tiles_fit_four_digit_speeds_in_a_crowded_layout`, mutation-checked: fails at 26 px); no new failure, so no entry | PCM-LAYOUT-017 follow-up | `layout-interaction` |
| [Check the environment passed to each server process](https://github.com/newellnarco/PC_Monitor/pull/18#discussion_r4744965664) | Yes, fixed: the family test now counts `"PC_MONITOR_SPEEDTEST": "0"` against the number of `server.py` launches in each file (mutation-checked: a value of "1" fails it) | PCM-ISO-018 follow-up | `test-isolation` |
| [Check each launch's real environment, not the source text](https://github.com/newellnarco/PC_Monitor/pull/18#discussion_r4745006249) (CodeRabbit follow-up on the row above) | Yes, fixed: `tests/conftest.py` wraps `subprocess.Popen` for the whole run and stops any `server.py` launch whose environment lacks `PC_MONITOR_SPEEDTEST=0`; the family test now drives that guard with `{}`, `"1"` and an inherited `"1"` (mutation-checked: removing the guard fails it) | PCM-ISO-018 follow-up | `test-isolation` (CodeRabbit suggested `ci-check-accuracy`; the check guards test isolation) |
| [The guard misses `env` passed by position](https://github.com/newellnarco/PC_Monitor/pull/18#discussion_r4745053354) (second follow-up) | Yes, fixed: the guard binds the call to `Popen`'s signature, so `env` is found by keyword or position; the family test adds a positional `"1"` with the parent at `"0"` (mutation-checked: reading only the keyword fails it) | PCM-ISO-018 follow-up | `test-isolation` |

## 2026-12-01: PCM-ISO-019 — a page route still running at teardown failed a passing test
- **Family:** `test-isolation`
- **Discovered:** 2026-11-30, Office PC full run of PR #18 at 1ea406d: 560 passed, 1 error at teardown of `test_cards_and_window_can_be_dragged_and_resized_when_cards_overflow` with `APIResponse.text: Response has been disposed`.
- **Symptom:** a test whose checks all passed was reported as an error, on some runs only.
- **Root cause:** a Playwright route handler (`_many_events`) was still fetching the real response when the test ended and the page closed, so the handler raised after the test was over.
- **Fix:** `tests/route_guard.py` wraps every handler given to `Page.route` and `BrowserContext.route` (installed once from `tests/conftest.py`). An error that only says the page, context or response is closed or disposed is dropped; any other error still raises. The wrapper keeps the handler's signature, because Playwright picks `(route)` or `(route, request)` from it.
- **Prevention:** `tests/system/test_route_handlers.py`: a cut-off handler is quiet, other handler errors still raise, and every page and context `route` is wrapped. Mutation-checked: re-raising in the guard fails 2 tests; not installing it fails the wrapped test.
- **Lesson:** a route that runs during the test can outlive it; the guard belongs on every route, not on the one that failed.

## 2026-12-01: note — history reload test failed intermittently (cause not found)
- **Family:** `test-isolation` (suspected; not confirmed)
- **What was seen:** `test_saved_readings_are_on_the_chart_when_the_page_goes_live` failed about 4 times in 37 runs of PR #18's branch on the Office PC (0 in 16 on main), with the chart holding only about 10 new points instead of the saved hour. The failures clustered while the PC was heavily loaded.
- **What was checked:** with request logging on, 14 runs in a row passed; in passing runs `/api/settings` and `/api/history` answered 200 quickly. No root cause found, and no fix is claimed.
- **Next step if it returns:** log the page's history fetch result in the failing run; a possible fix is retrying the history load when the startup fetch fails.

| Id | Entry |
|---|---|
| PCM-ISO-019 | A page route still running at teardown failed a passing test |

## 2026-12-01: PCM-PAGE-012 — the last part of a reply was lost on the Office PC
- **Family:** `page-startup`
- **Discovered:** 2026-11-30, Office PC full run of PR #18 at b1436dd: `test_index_page_served` timed out reading the body. Re-run 20 times it failed 14 times; on main it failed 3 of 10.
- **Symptom:** the client gets the headers and nearly all of the body, then waits for the last 0.1 to 1 KB until it times out. In the app this means the page or its saved history may never finish loading.
- **Root cause:** on this PC, closing the connection right after the last write sometimes loses the end of the reply in the network stack. A plain Python server with no PC Monitor code shows it (300 KB reply: 13 to 25 of 40 fetches stalled). A 0.2 s pause before closing stopped it, and so did waiting for the client to close first (0 of 40, twice); shutting down the send side and then waiting did not (19 and 22 of 40). Norton Firewall and Norton Antivirus run on this PC and filter local traffic; that they cause it is likely but not proven.
- **Fix:** `Handler.finish` waits up to `CLOSE_WAIT` (2 s) for the client to close before the server closes. Browsers and `http.client` close as soon as they have the whole body.
- **Prevention:** integration `test_the_server_waits_for_the_client_to_close_after_a_reply` (mutation-checked: without the wait it fails) and `test_a_client_that_never_closes_frees_the_server_thread`.
- **Lesson:** an intermittent short read on loopback can be the machine, not the code; reproduce it with the smallest plain program before changing the app, then make the app robust to it. This is the likely cause of the history-reload failures noted above.

| Id | Entry |
|---|---|
| PCM-PAGE-012 | The last part of a reply was lost on the Office PC |

## 2026-12-01: PCM-READ-011 — lighting changes were dropped by OpenRGB while the card said they worked
- **Family:** `read-status`
- **Discovered:** 2026-11-30 about 3:45 PM local, the person on the Office PC: "the light all
  stayed red and blue" after picking Static and green on the Lighting card. Found from both
  the Lighting thread and the GPU thread, verified live against OpenRGB 1.1.
- **Symptom:** every Static or color change was answered 200 and saved in `rgb_choice.json`,
  but reading the board back showed it still on Direct with the old colors. Direct changes
  did land.
- **Root cause:** the board reports Static as flags 0x130 (brightness, per-LED) with color
  mode 3 (random), which those flags don't allow. `plan` copied that color mode into the
  UPDATEMODE, and OpenRGB 1.1 drops such a packet without a word. Because no write packet has an
  answer, nothing noticed: the fake server in the tests applied nothing and checked nothing.
- **Fix:** `fit_color_mode` picks a color mode the flags allow; after each change the service
  reads the board back on the same connection and `check_applied` returns 502 with what didn't
  take, without saving the choice.
- **Prevention:** the fake now drops disallowed modes like OpenRGB and keeps colors, so tests
  read real results. `test_every_planned_mode_fits_its_flags_on_the_real_board` guards every
  mode the card can send; `test_a_change_the_board_does_not_take_is_an_error_and_not_saved`
  guards any dropped write (mode, colors, resize). Mutation-checked: without
  `fit_color_mode` 4 tests fail; without the read-back the 3 dropped-write cases fail.
- **Lesson:** a write to hardware through an interface that never answers is not done until
  it's read back; and a test fake that accepts anything can't catch a refused write.

| Id | Entry |
|---|---|
| PCM-READ-011 | Lighting changes were dropped by OpenRGB while the card said they worked |

## 2026-12-01: CodeRabbit findings index for PR #19
| CodeRabbit finding (PR #19) | Valid? | Ledger entry | Family |
|---|---|---|---|
| [A dropped change to the mode the board is already on passes the read-back](https://github.com/newellnarco/PC_Monitor/pull/19#discussion_r4747336175) | Yes, fixed: `check_applied` also compares the mode's brightness, speed, direction, color mode and mode colors; test `test_a_dropped_change_to_the_current_mode_is_an_error_and_not_saved` (mutation-checked: without the comparison it fails) | PCM-READ-011 follow-up | `read-status` |
| [The fake accepts a speed outside the mode's range](https://github.com/newellnarco/PC_Monitor/pull/19#discussion_r4747336180) | Yes, fixed: the fake drops an UPDATEMODE whose speed is outside its range (either way round); the fixture's default speed now sits in its range, as the real board reports Static and Direct (speed 0, range 0..0, read from OpenRGB's saved profile on the Office PC). Tests `test_fake_drops_a_mode_whose_speed_is_out_of_its_range` (mutation-checked) and `test_fixture_speeds_sit_inside_their_ranges_like_the_real_report` | PCM-READ-011 follow-up | `test-isolation` (the fake must refuse what the device refuses) |

## 2026-12-01: note — red band pixel test failed once under load on the Office PC (cause not found)
- **Family:** `test-isolation`
- **Discovered:** 2026-12-01, full suite on the Office PC for PR #19 at 3f49d19 (578 passed, 1 failed):
  `test_red_band_on_every_temperature_card` read the top of the GPU plot as (38, 45, 54), the
  card background, not red. A `ConnectionAbortedError` (WinError 10053) was logged in the same
  run, and other threads were running suites on the PC at the same time.
- **Status:** passed on rerun of that test alone (18.9 s) and in the run at 7c5a076. PR #19
  changes only the lighting code, which this test doesn't touch. Cause not found; if it fails
  again, capture the screenshot and the page's console before rerunning.

## 2026-12-01: PCM-GPU-025 — hardware control removed; PC Monitor only reads
- **Family:** `gpu-controls`
- **Discovered:** 2026-12-01, the owner, after PCM-GPU-024 and a slowed system fan: "kill settings you changed the gpu, pump or cpu or other fans. and let asus gpu tweak and the bios do it", then "stop and remove any changes you made to fans pump, cpu and lighting and just keep the fan display like it was and get rid of lighting and gpu controls."
- **Symptom:** PC Monitor's GPU fan writes and watchdog fought ASUS GPU Tweak II (fans stuck at 0 RPM while the GPU warmed), and a live board-fan test left System Fan #1 at 40 % instead of the BIOS's 60 % (LHM's `value=null` does not restore the BIOS speed on the NCT6687D).
- **Root cause:** two programs controlled the same hardware, and PC Monitor's fallbacks assumed every manual state was its own. Hardware writes were also tested live on the owner's PC.
- **Fix:** removed every write path: GPU controls (F20), the Lighting card (F24), their APIs, the elevated helper, the watchdog, setup and their tests. PR #20 (GPU fan helper) and #21 (Lighting UI) were closed unmerged, and board fan control was dropped before it was pushed. On the PC, the GPU tasks are deleted, the saved GPU request is removed, the clock cap was reset (`nvidia-smi -rgc`), and System Fan #1 is held at its BIOS speed (60 %) until a restart returns it to the BIOS.
- **Prevention:** `tests/unit/test_read_only.py` fails if any source file writes GPU limits, clocks or fans, sets an LHM control, talks to OpenRGB, registers or runs a scheduled task, or asks for elevation. Mutation-checked: restoring `rgb_control.py` or `gpu_control.py`/`gpu_setup.ps1` from main fails it. `test_the_removed_hardware_control_routes_are_gone` and `test_the_page_has_no_hardware_controls` (mutation-checked: answering `/api/gpu` again fails the route test).
- **Lesson:** a monitor should monitor. Any feature that writes to hardware another program or the BIOS already controls needs the owner's explicit choice of who owns it. Never test a hardware write live without a verified way to put it back exactly.

| Id | Entry |
|---|---|
| PCM-GPU-025 | Hardware control removed; PC Monitor only reads |

## 2026-12-01: PCM-READ-012 — the Fans card showed the first GPU fan's percent for both GPU fans
- **Family:** `read-status`
- **Discovered:** 2026-12-01, the owner on the Office PC: ASUS GPU Tweak II showed Fan 71 % and
  Fan2 58 %, while PC Monitor's Fans card showed 71 % for both GPU fans ("percentages always
  seems to stay 71%"). The owner also saw "800 as a base": that was GPU Fan 2's real RPM.
- **Symptom:** both GPU fan rows always had the same percent; the RPMs were right.
- **Root cause:** the sampler copied nvidia-smi's `fan.speed` into every GPU fan row, but
  nvidia-smi reports only the first fan's duty cycle. LibreHardwareMonitor has one control
  per GPU fan (`/gpu-nvidia/0/control/1` and `/control/2`, named like the fans), which
  `_lhm_walk` ignored.
- **Fix:** `_lhm_walk` also collects LHM's Control sensors (read only), and `gpu_fan_pcts`
  gives each GPU fan row the control with the same hardware and name. nvidia-smi's percent is
  used only when the card has one fan row and LHM has no control for it. Nothing is written.
- **Prevention:** `test_lhm_walk_reads_each_gpu_fan_control`,
  `test_each_gpu_fan_gets_its_own_percent_not_the_first_fans`,
  `test_a_second_gpu_fan_without_a_control_shows_no_percent` and
  `test_a_single_gpu_fan_falls_back_to_nvidia_smi`. Mutation-checked: copying nvidia-smi's
  percent to every row again fails 2 of them. Not covered: the sampler's call to
  `gpu_fan_pcts` itself (no sampler-level test of the Fans list yet).
- **Lesson:** a value one source reports for "the device" may belong to only one of its parts.
  Check what each reading really covers before showing it on every row.

| Id | Entry |
|---|---|
| PCM-READ-012 | The Fans card showed the first GPU fan's percent for both GPU fans |

## 2026-12-01: PCM-READ-013 — reading-accuracy review: stopped GPU fans hidden, one fan shown, frozen readings shown as live
- **Family:** `read-status`
- **Discovered:** 2026-12-01, an isolated review of every reading path, asked for by the owner
  ("have a model fable subagent review all of your code for reading accuracy from pc", "have
  it work in isolation"). The reviewer had the code only, in its own worktree.
- **Symptom (each reproduced with made-up inputs):**
  - a GPU fan at 0 RPM with no percent was dropped from the Fans card and counted as an empty
    motherboard header;
  - the video card's Fan tile showed only the fastest GPU fan, so a stopped fan looked fine;
  - nvidia-smi `[N/A]` for used VRAM raised a TypeError in the sampler on every pass, so the
    readings froze while the page still said "live";
  - VRAM `[N/A]` showed "0.0 GB", and an unknown mains voltage (just back from battery) showed a
    red "null";
  - LHM temperatures were read as °C whatever their unit, so LHM set to °F would double-convert;
  - the server matched GPU fans by "nvidia" while the page used "nvidia|geforce".
  - Also PCM-READ-012 (per-fan percent), already fixed in the same PR.
- **Root cause:** each display path assumed a reading is present and in one known form; a
  missing value or a second device took a path nobody tested.
- **Fix:** GPU fans always listed; the Fan tile turns red when one GPU fan is stopped while another spins, with each fan's RPM in its tip (showing both numbers made the GPU card wider than its tile row on the Office PC); `vram_issue`
  guards None; the status line says "readings stopped" when the snapshot is over 10 s old;
  VRAM and Mains in show "–" when unknown; °F values from LHM are converted to °C;
  `is_gpu_hw` uses the page's match. All read only.
- **Prevention:** unit tests `test_lhm_temperature_in_fahrenheit_is_kept_in_celsius`,
  `test_gpu_hardware_match_is_the_pages`, `test_vram_not_available_does_not_crash_the_sampler`;
  page tests `test_stopped_gpu_fans_are_listed_and_the_tile_shows_each_fan`,
  `test_missing_vram_and_mains_voltage_show_a_dash`,
  `test_status_says_readings_stopped_when_they_are_old`. Each fix was reverted on its own and
  its test failed (8 mutations).
- **Not fixed (plausible, need the PC to check):** per-process memory uses full working set
  (`rss`), not private; network totals can double-count virtual adapters; speed-test upload
  counts bytes still in socket buffers; UPS battery voltage may need NUT's CyberPower 2/3
  correction; board "System" sensor isn't limited to the motherboard; the readings log keys
  fans by name only.
- **Lesson:** for every reading, test the missing value and the second device, not just one
  device with a good value.

| Id | Entry |
|---|---|
| PCM-READ-013 | Reading-accuracy review: stopped GPU fans hidden, one fan shown, frozen readings shown as live |

## 2026-12-01: CodeRabbit findings index for PR #23
| CodeRabbit finding (PR #23) | Valid? | Ledger entry | Family |
|---|---|---|---|
| [Make space for every fan speed](https://github.com/newellnarco/PC_Monitor/pull/23#discussion_r4747927921) | Yes, and the Office PC's real-window test caught it too (`test_real_window_resizes_and_cards_move`: the GPU card overflowed, which also pushed the board card off its grip). Fixed: the tile shows one number (the fastest fan) and turns red, with each fan's RPM in its tip, when one GPU fan is stopped while another spins; the Fans card lists every fan. Passed in the real window on the Office PC; `test_stopped_gpu_fans_are_listed_and_the_tile_shows_each_fan` mutation-checked | PCM-READ-013 follow-up | `layout-interaction` |
| [Fan duty cycles can stay blank when LHM names a control differently from its fan](https://github.com/newellnarco/PC_Monitor/pull/23#discussion_r4747927927) | Yes (on the Office PC the names match, but LHM numbers them from different counts). Fixed: a fan with no same-named control is paired with the control whose SensorId has the same number on the same hardware. Test `test_a_control_named_apart_from_its_fan_is_matched_by_sensor_id` (mutation-checked) | PCM-READ-012 follow-up | `read-status` |

## 2026-12-01: PCM-READ-014 — isolated live review: board chart dip, app memory, CPU use, latency, link speed, GPU hot-spot colors
- **Family:** `read-status`
- **Discovered:** 2026-12-01, the second reading-accuracy review the owner asked for ("review in
  isolation from this session and knowledge of the code or its design or function"). The
  reviewer ran in its own worktree with no docs, ledger or hints, read the code, and compared
  the program's `/api/now` and `/api/history` with the Office PC's own sources (read only).
- **Symptom (seen live unless marked):**
  - The Motherboard chart had 62 points at 27.9 °C (82 °F), the frozen ACPI zone, among real
    board readings of 41.5–48.5 °C. They were written after every start, before LHM answered.
  - Per-program memory was the full working set summed per exe. For example, claude.exe × 16
    showed 3050 MB, where Task Manager (private working set) shows 1781 MB.
  - CPU usage was psutil's % Processor Time (21.7 %), where Task Manager shows % Processor
    Utility (31.8 %).
  - Internet latency jumped between 7 and 130 ms: one connect, timed inside the busy process.
  - A 10 Gb adapter showed "4.3 Gb link", because psutil's speed is 32 bits.
  - The GPU hot-spot and memory-junction tiles turned red at 176 °F, while their event starts
    at 212 °F (from the code).
- **Root cause:** each value came from a source that only approximates what the owner compares
  it with (Task Manager, GPU Tweak, the board sensor). Nothing checked the program against
  the PC's own figures.
- **Fix:**
  - `pick_board_temp` never charts the ACPI zone, which is still used for the alert.
    `load_history` drops `board_t` from rows with no CPU reading (written before LHM answered).
  - `mem_loop` sums `\Process(*)\Working Set - Private` (`private_by_name`/`proc_bytes`), with
    the working set as the fallback.
  - `cpu_usage` uses `% Processor Utility`, capped at 100. The per-core bars stay
    % Processor Time.
  - `steady_latency` takes the median of 3 connects.
  - `link_mbps` gives None for 4294, shown as "up, over 4 Gb".
  - `gpuHotColor` turns red over 212 °F.
- **Prevention:** unit tests `test_motherboard_reading_never_mixes_sensors` (changed),
  `test_history_reload_drops_acpi_rows_written_before_lhm_answered`,
  `test_cpu_usage_is_processor_utility_like_task_manager`,
  `test_latency_is_the_median_of_a_few_connects`,
  `test_per_program_memory_is_the_private_working_set` and
  `test_a_link_over_4_gb_is_not_shown_as_4_3_gb`. The integration test
  `test_history_rows_start_with_every_sensor` was changed. The page test
  `test_gpu_hot_spot_and_memory_turn_red_where_the_event_starts` was added. Each fix was
  reverted on its own and its test failed (9 mutations).
- **Not fixed (plausible):**
  - Network totals can double-count vEthernet traffic.
  - Speed-test upload counts buffered bytes, and the speed test was failing with 429 when checked.
  - With two NVIDIA cards, only the last one is shown.
  - The CPU fallback `max()` can include "Distance to TjMax" values.
- **Found while checking the fix live on the Office PC (the unit tests passed both times):**
  - `Pdh.array` read nothing, because ctypes returns PDH_MORE_DATA as a signed int. It is now
    compared as unsigned.
  - PDH then listed one entry per process under the same name ("claude" 18 times), and a dict
    kept only the last one (194 MB of 1945). The entries are now a list that gets added up.
  - After both fixes, claude.exe read 1936 MB against Windows' 1935 MB, and node.exe 728
    against 728. CPU use was 63.4 % against Processor Utility 53.8 to 56.4 % read a moment
    later; it moves second by second.
- **Lesson:** compare each reading with what the owner compares it with, on the real PC, not
  just with the source the code happens to read. A ctypes call needs a live check, because a
  unit test can't reach it.

| Id | Entry |
|---|---|
| PCM-READ-014 | Isolated live review: board chart dip, app memory, CPU use, latency, link speed, GPU hot-spot colors |

## 2026-12-01: note — `test_real_window_resizes_and_cards_move` fails in full runs on the Office PC (pre-existing)
- **Family:** `test-isolation`
- **Discovered:** 2026-12-01, full suite on the Office PC: it failed at be9fe55 (PR #23) and on
  main d4725ec ("temp_board resize did nothing", height 240 before and after). Run on its own,
  `tests/system/test_app_window.py` passes 4/4 on both.
- **Status:** cause not found. It depends on an earlier test in the same run, because it only
  fails in a full run. Next time: print the window size and the board card's box before the
  drag in a full run.

## 2026-12-01: CodeRabbit findings index for PR #24
| CodeRabbit finding (PR #24) | Valid? | Ledger entry | Family |
|---|---|---|---|
| [Use shared temperature ranges for the GPU sensors](https://github.com/newellnarco/PC_Monitor/pull/24#discussion_r4748198214) | Not done here. The fix only moves the red point of the two tiles to where their existing event starts (212 °F). Adding new owner-editable ranges and a yellow level is a new feature the owner hasn't asked for. The tiles and the event now agree, and that was the defect. | PCM-READ-014 | `sensor-sanity` |
| [Report failed private-working-set queries](https://github.com/newellnarco/PC_Monitor/pull/24#discussion_r4748198220) | Yes, fixed: `Pdh.array` returns None on failure; `mem_loop` logs it once through `log_failure` and publishes `procs_source` ("private" or "working_set"). | PCM-READ-014 follow-up | `read-status` |
| [Identify motherboard readings by provenance, not CPU availability](https://github.com/newellnarco/PC_Monitor/pull/24#discussion_r4748198229) | Yes, fixed: readings rows now carry `"v": 2`; for v2 rows `board_t` is always the board's own sensor and is kept even with no CPU reading; only older rows use the no-CPU rule. Test `test_history_reload_drops_acpi_rows_written_before_lhm_answered` extended (mutation-checked: the old rule drops the v2 board reading). | PCM-READ-014 follow-up | `read-status` |

## 2026-12-01: PCM-ISO-020 — window-resize test missed the card's corner in full runs (follows the note above)
- **Family:** `test-isolation`
- **Discovered:** 2026-12-01, the pre-existing full-run failure of
  `test_real_window_resizes_and_cards_move` ("temp_board resize did nothing"). A diagnostic
  full run on the Office PC printed the window and the drag.
- **Symptom:** in a full run the app window was 944 × 616 CSS px. After
  `scroll_into_view_if_needed()` the Motherboard card's resize corner sat at the window's bottom
  edge (handle y 600–616 of 616). `document.elementFromPoint` at the handle's center was a
  window resize `grip`, and the handle got no pointer events at all. The GPU and CPU cards,
  higher up, resized normally.
- **Root cause:** the test scrolled only as far as needed, so the handle ended up on the window
  edge, under the window's own fixed resize grips (z-index above cards). Run alone, the
  handle wasn't on the edge. Scrolled all the way down, the corner sits clear of the grips, so a
  person can still resize the card; this was the test, not the page.
- **Fix:** `_handle()` scrolls each handle to the middle of the window and fails with the name
  of whatever covers it before dragging, so a covered handle can't read as "resize did nothing".
- **Prevention:** `_handle()` in every resize drag of `test_real_window_resizes_and_cards_move`;
  new family guard `test_real_window_resize_corners_are_reachable_at_the_bottom` (scrolled to the
  bottom in Edit mode, no visible card's resize corner is under a grip). Checked with a full
  Office PC run.
- **Lesson:** when a drag "does nothing", check what is under the pointer before blaming the
  handler. Fixed overlays (window grips, menu bar) sit on the window edges, so test drags start
  from the middle of the window.

## 2026-12-01: PCM-READ-015 — VM and WSL traffic counted twice in Down now / Up now
- **Family:** `read-status`
- **Discovered:** 2026-12-01, follow-up to the PCM-READ-014 review. Live on the Office PC:
  psutil sees `Ethernet` (Realtek 2.5GbE) and `vEthernet (Default Switch)` up. Both Hyper-V
  switches (Default Switch, FSE Switch) are Internal, so a VM's or WSL's traffic crosses the
  vEthernet adapter and then Ethernet (NAT) to reach the internet.
- **Symptom:** "Down now" / "Up now" added every adapter that was up, so a VM/WSL download was
  counted on vEthernet and again on Ethernet, about twice its real rate.
- **Root cause:** the totals didn't know which adapters are virtual.
- **Fix:** `net_rates()` adds only adapters that are up and not virtual. `virtual_nics()` asks
  Windows (`Get-NetAdapter -IncludeHidden | Where-Object Virtual`, read only) at start and every
  5 minutes; names starting "vEthernet" or "vSwitch" count as virtual even if Windows can't be
  asked. Each adapter row gets `virtual`, and the Network card shows "· virtual" with a tooltip
  saying it isn't added to the totals.
- **Prevention:** `test_vm_traffic_is_not_counted_twice` (mutation-checked: counting virtual
  adapters again fails it), `test_down_adapters_are_not_counted_and_sort_last`,
  `test_virtual_adapters_come_from_windows_and_failures_say_none`,
  `test_virtual_adapter_is_labelled_on_the_network_card`.
- **Lesson:** a total over several sources must ask whether the sources overlap.

## 2026-12-01: CodeRabbit findings index for PR #25
| CodeRabbit finding (PR #25) | Valid? | Ledger entry | Family |
|---|---|---|---|
| [Non-ASCII virtual adapter names can escape the virtual check](https://github.com/newellnarco/PC_Monitor/pull/25#discussion_r4748943247) | Yes, fixed: PowerShell writes UTF-8 and Python reads UTF-8 (`errors="replace"`, so a bad byte can't end the loop). Test checks both and an accented name (mutation-checked). | PCM-READ-015 follow-up | `read-status` |
| [Record discovery failures and recovery](https://github.com/newellnarco/PC_Monitor/pull/25#discussion_r4748943253) | Yes, fixed: `virtual_nics` returns the reason; `refresh_virtual_nics` keeps the last good list, logs the failure once through `log_failure` and the recovery once. `test_virtual_adapter_refresh_keeps_the_last_list_and_logs_changes_once` (mutation-checked). | PCM-READ-015 follow-up | `read-status` |
| [Start the discovery worker outside the sampler retry scope](https://github.com/newellnarco/PC_Monitor/pull/25#discussion_r4748943258) | Yes, fixed: `virtual_nics_loop` starts once with the other loops; `test_virtual_adapter_loop_is_not_started_by_the_sampler`. | PCM-READ-015 follow-up | `read-status` |
| [The bottom resize-handle guard can fail on a handle that nothing covers](https://github.com/newellnarco/PC_Monitor/pull/25#discussion_r4748943265) | Yes, fixed: the guard keeps handles that overlap the window on both axes and tests the center of their visible part. | PCM-ISO-020 follow-up | `test-isolation` |

## 2026-12-01: PCM-LAYOUT-018 — cards jumped around, gaps were uneven, resized cards couldn't match
- **Family:** `layout-interaction`
- **Discovered:** 2026-12-01, the owner: "everything jumps around, buffers between cards is
  inconsistent, resizing doesn't always allow the same size as other tiles that should be."
- **Symptom:** in the automatic layout, cards hopped between columns every few seconds; gaps
  between neighbours were 8 to 18 px; two cards dragged to "the same" size ended a few px apart.
- **Root cause:** `layout()` ran every second and the automatic layout re-packed every card into
  whichever column was shortest at that moment, using heights that follow live content (an
  event, a process name, the speed test line), so a few px of growth moved every later card.
  Places and sizes snapped to 10 px from where the drag started, with an 8 px gap, so edges and
  sizes rarely lined up.
- **Fix:** F26 (docs/design/grid-layout-themes.md): one grid (columns 96 px + 6 px gap, rows
  13 px + 6 px gap); every place and size is whole units, so every gap is 6 px; the automatic
  layout keeps a fixed column plan until the layout really changes; card heights only grow
  during a session. Old saved layouts are snapped to the grid when loaded.
- **Prevention:** system `tests/system/test_layout_grid.py`: every card on the grid, neighbours
  exactly one gap apart, cards stay put while lists grow and shrink every second, resizes land on
  the same sizes, moves land on the grid, old pixel layouts snap. Mutation-checked: with heights
  allowed to shrink again `test_cards_stay_put_while_content_changes` fails; with the column
  stacking off by one row `test_neighbouring_cards_are_one_gap_apart` fails; every new layout
  test fails on the old page.
- **Family-level guard:** the grid tests check every visible card, in browser and app-window
  mode, at the smallest and largest font size, so any later card or layout change is checked
  for the whole family (grid, gaps, overlap, clipping) and not one card.
- **Lesson:** a layout that runs every second must be stable under its own input: decide
  placement once and let live content only add room, never reshuffle.

## 2026-12-01: note — `test_video_card_vram_tile` fails in the Linux sandbox only (pre-existing)
- **Family:** `test-isolation`
- **Discovered:** 2026-12-01, full suite in the cloud sandbox on main 447104b before any change:
  `values cut off: ['2100']` (the GPU Clock tile). The sandbox has no Segoe UI and its fallback
  font is wider. Not seen on the Office PC.
- **Status:** left as is here (same result before and after F26). Next time: pick a test font
  the sandbox has with Segoe UI's widths, or size the check against the real font only on Windows.

| Id | Entry |
|---|---|
| PCM-LAYOUT-018 | Cards jumped around, gaps were uneven, resized cards couldn't match |

## 2026-12-01: CodeRabbit findings index for PR #26
| CodeRabbit finding (PR #26) | Valid? | Ledger entry | Family |
|---|---|---|---|
| [Use the shared `open_page` fixture in the old-layout test](https://github.com/newellnarco/PC_Monitor/pull/26#discussion_r4749164460) | Yes, fixed: `test_old_pixel_layout_is_snapped_to_the_grid` now uses `open_page(app=True)`, so a `console.error` the page logs while snapping an old layout fails it. No product failure, so no new entry. | PCM-LAYOUT-018 follow-up | `ci-check-accuracy` |
