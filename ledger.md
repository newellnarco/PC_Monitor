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
