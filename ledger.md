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
