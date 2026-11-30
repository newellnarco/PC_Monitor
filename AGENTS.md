# AGENTS.md

<!-- handoff:learnings:begin -->
## Session Learnings (auto-updated by handoff)

### Implicit Rules
- Stack: Python 3.14 at C:\Python314 (pythonw for background), packages psutil, pywebview, pystray, pillow, hidapi installed with pip --user; no build step
- Server binds 127.0.0.1:8765; app loads /?app=1 to enable menu bar and grips; plain URL works in browser without them
- LHM web server on port 8085 (listens on all interfaces despite listenerIp setting); LHM and PawnIO need admin, changes to LHM process need UAC prompt
- Runtime data files in project folder: settings.json, power_log.jsonl, last_sample.json, icon.ico (regenerated from icon.png at app start)
- Restart procedure: kill pythonw processes for app.py/server.py, then Start-Process pythonw app.py with WorkingDirectory C:\Users\jason\pc-monitor; index.html served fresh per request, server.py changes need server restart
- Display scaling about 117 percent: pywebview window units = CSS px times devicePixelRatio
- User prefers proactive execution, sends many requests mid-turn; report untested parts plainly

### Key Decisions
- Decision: sensor server separate background process (Startup shortcut 'PC Monitor server' runs pythonw server.py; app.py spawns if port 8765 closed) — Reason: closing window must not lose 1 h temperature history
- Decision: LibreHardwareMonitor 0.9.6 + PawnIO via winget, elevated autostart through scheduled task 'LibreHardwareMonitor' — Reason: Windows exposes no CPU temp or board fan RPM without kernel driver
- Decision: fetch LHM data.json over one keep-alive http.client connection — Reason: LHM truncates body when client sends Connection: close
- Decision: UPS read directly over USB HID (vendor 0x0764, report IDs per NUT cps-hid) with hidapi — Reason: Windows battery driver gives only charge and runtime, not mains voltage or load
- Decision: temperatures displayed in Fahrenheit, limit 176 F (LIMIT in index.html) — Reason: user request; single common sustained-load guideline
- Decision (2026-11-30, F22): each temperature has its own target and limit in settings.json temp_targets (defaults GPU 167/176 F, CPU 158/176 F, motherboard 113/131 F); the page colors and Events both use them; TEMP_LIMIT_C removed — Reason: user asked for green/yellow/red with a target temp for GPU and motherboard
- Decision: temperature readings follow user interval (1-60 s), other stats stay 1 s, issue detection uses live values — Reason: user asked interval for temps only; safety alerts must not lag
- Decision: all prefs (interval, hidden cards, card layout, window geometry) in settings.json via Origin-checked POST /api/settings — Reason: one store shared by browser page and app window
- Decision: automatic 300 px fixed-width column packing until card dragged/resized in Edit mode, then manual absolute layout until Reset layout — Reason: user wanted fixed card sizes plus movable/resizable cards
- Decision: window auto-grows only when card cut off, never shrinks; frameless so resize via page grips calling pywebview api.resize — Reason: user rule 'no dynamic size change unless cards not showing'
- Decision: stochastic on 15 s high/low/close bars of CPU temp, 14-3-3 — Reason: per-second samples too noisy, 1 min bars too sparse for 1 h window
- Decision: speed test against speed.cloudflare.com, 25 MB requests, 6 conns down / 4 up, 6 s each, startup + every 2 h + on demand, 20 min retry after failure — Reason: no extra package; larger request sizes rejected
- Decision: hard shut-off detection = last_sample.json older than boot time AND Kernel-Power 41 logged since — Reason: process cannot tell clean OS shutdown from power loss by itself
- Decision: power issues on clearing go to permanent power_log.jsonl — Reason: user wants record surviving reboots

<!-- handoff:learnings:end -->
- Decision: every change goes through a PR on a branch, never a direct push to main; CI (.github/workflows/ci.yml: ruff + py_compile, node --check of index.html script, Windows smoke test that starts server.py and waits for the page to show 'live') must pass first — Reason: user rule; catches regressions like the page stuck on 'connecting...'

## Development process (standing rules, append-only)
1. **Read `ledger.md` first** before starting any change, so you don't repeat a past mistake.
2. **Design first.** Before building anything, describe it in `docs/DESIGN.md` (new feature
   section, or a dated *Changes* note on an existing one), including the tests that will check it.
3. **Tests from the design.** Write the unit (`tests/unit`), integration (`tests/integration`)
   and system (`tests/system`) tests that apply, then build against the design and test against it.
   Every present feature must have CI coverage, and gaps are listed in DESIGN.md as "Not yet covered".
4. **Every failure gets a test and a ledger entry.** When something breaks (bug, regression, CI
   failure), add a test that fails without the fix, at the right level, and append an entry to
   `ledger.md` (family, what failed, root cause, fix, guarding test, lesson).
5. **Append, don't remove.** `docs/DESIGN.md` and `ledger.md` are append-only, with dated notes
   on what changed and why.
6. **PR for every change**, never a direct push to main. CI (`.github/workflows/ci.yml`) must be
   green before it counts as done. Run locally with `python -m pytest tests`
   (needs `pytest psutil pillow playwright`, and Chrome).
7. **Test the family, not just the bug.** Every ledger entry is tagged with a failure family.
   When a failure becomes a test, read the ledger entries in the same family first and write a
   test that guards the whole family where you can, then record it in the ledger's family table.
8. **One PR open at a time.** At most one non-draft PR is open. Drafts are fine. Before
   opening or readying a PR, fold any draft that doesn't conflict into it, to cut pushes and CI
   runs. Delete the branch when its PR is merged or closed.
9. **Docs-only changes take the fast path.** If every changed file is a document (md, txt, rst,
   pdf, doc/docx, png/jpg/gif, LICENSE; see `ci/check_docs.py`), CI runs only the "Docs check".
   That check makes sure the documents are valid UTF-8 or have the right file signature, have no
   conflict markers or active content (script, iframe, javascript: links), that required docs
   still exist, and that `ledger.md` and `docs/DESIGN.md` only gained lines. One code file in the
   change, including HTML, SVG, workflow or config files, runs the full suite. "CI passed" is the
   single check that sums up all the jobs.
10. **Review bots.** After opening or updating a PR, check whether CodeRabbit or Gemini will
    review it. If a review won't start within 5 minutes, go ahead without it. If CodeRabbit is
    still running after 20 minutes and CI is green, merge, then check back on its review later
    and fix anything real in a follow-up PR.
11. **Merging.** PRs are opened under the owner's GitHub username. When the work is built, run
    your own validation, check the ledger, add any tests and doc updates, and let CI run. If CI
    ("CI passed") is green and there are no merge conflicts, merge without waiting for a human.
    Review findings that are real get fixed first (rules 4 and 7 apply).
12. **Keep the ledger and review findings in sync.** Every CodeRabbit (or Gemini) finding gets a
    ledger entry with a family, or is recorded as not valid with the reason, in that PR's
    "findings index" entry in `ledger.md`. Each ledger entry that came from a review links to the
    comment. `.coderabbit.yaml` points CodeRabbit at `ledger.md`, `docs/DESIGN.md` and these rules,
    so its reviews check changes against past failure families. Update that file when a new
    family needs its own review instruction.
13. **CodeRabbit reads `best_practices.md`** (added 2026-11-29). CodeRabbit's guideline file is
    the repo-root `best_practices.md` (same convention as the owner's other repos), not the
    ledger itself. It holds one rule per ledger family. When a ledger entry starts a new
    family, add that family's rule to `best_practices.md` in the same PR. This replaces the
    part of rule 12 that says `.coderabbit.yaml` points at `ledger.md` and `docs/DESIGN.md`.
14. **CodeRabbit reviews once per PR** (added 2026-11-29). It runs only on the PR's first
    non-draft run: never on drafts, and never again on later pushes (`.coderabbit.yaml`:
    `drafts: false`, `auto_incremental_review: false`; don't ask for a re-review with
    `@coderabbitai review`). Answer every finding on that review, fixed or explained why not,
    with tests and ledger entries per rules 4, 7 and 12. When that's done and CI is green with
    no conflicts, merge. This replaces the "check back on its review later" part of rule 10.
15. **Follow the fleet's rules** (added 2026-11-29; owner: "check with there muther
    repo=alieninterface and max4 and max3 for best practices and rules we follow"). PC Monitor
    follows the rules of Muther (AlienInterface), Reef (netsniff), max4 and MAX3. Their shared
    best practices are copied into `best_practices.md`. Adopted from them:
    - **Stage by name.** Never `git add -A`, `git add .` or `git commit -a`. Check
      `git diff --cached --stat` and `git diff --cached --diff-filter=D` before every commit.
    - **Mutation-check every regression test.** Revert the fix, watch the test fail, restore.
      Say in the PR that you did.
    - **Never guess.** Don't hand over a command, path or claim that wasn't verified; if it
      can't be checked from here, say so.
    - **Never ask the owner to run anything** unless they must see or decide something with
      their own eyes. Ship the fix so it runs by itself instead.
    - **Write new owner rules down in the same session**, with the date and the owner's words,
      in every doc they affect. Ask about a contradiction instead of resolving it silently.
    - **After every push**, check that CI started on the new commit and the PR has no
      conflicts. **Never push while a review is running**, unless the push fixes a broken
      build, a leaked secret or a wrong branch.
    - **Conventional-commit PR titles** (`feat(scope):`, `fix(scope):`, `docs(scope):`), and
      small PRs (about 400 changed code lines at most). A `docs` title must mean a docs-only
      change, because it skips CodeRabbit (CI checks this).
    - **Ledger ids**: new entries get `PCM-<FAMILY>-NNN` and the Discovered / Symptom /
      Root cause / Prevention fields (see `ledger.md`).
    - **CI**: actions pinned to a commit SHA, checkouts with `persist-credentials: false`.
    Where a fleet rule conflicts with a rule the owner set here, this repo's rule wins:
    CodeRabbit reviews once and never drafts (rule 14; the fleet reviews drafts and allows
    one requested re-review per push round); waiting on review bots follows rule 10; at most
    one non-draft PR is open, docs PRs included (rule 8; the fleet lets a docs PR run beside
    a code PR); the failure record stays `ledger.md` (rule 4; the fleet uses
    `KNOWN_FAILURE_PATTERNS.md`).
16. **No GitHub Actions minutes** (added 2026-11-30; owner: "keep releasing but no longer use
    github action minutes for CI. just do your own checks and then release. Muther will be
    setting you up with a local runner for CI."). `ci.yml` runs only when started by hand.
    Before merging, run `python -m pytest tests`, `ruff check --select E9,F app.py server.py ci
    tests` and `python ci/check_page_js.py` locally and say in the PR what ran. This replaces
    "CI must be green" in rules 6, 9 and 11 until the local runner is in place.
    **Amended 2026-11-30 (Muther's runner is in place; ledger PCM-CI-002).** Muther (MU-TH-UR)
    registered `muther-pc-monitor-linux` (labels `self-hosted, linux, mother`), so `ci.yml`
    runs by itself again on pull requests and pushes to main, on that runner. Every Linux job
    uses the fleet's local-first `runs-on` (AlienInterface `docs/ACTIONS_RULES.md` rule 1):
    GitHub-hosted only when `vars.HOSTED_OK` is `true` (set by Muther or the owner, never by a
    session) or for a fork's PR. Muther has no Windows runner for PC Monitor yet ("needs the
    runner broker, slice C2"), so the Windows tests job runs on `windows-latest` only when
    started by hand or with `HOSTED_OK`, on a self-hosted runner once `vars.WINDOWS_RUNNER`
    names one, and is otherwise skipped; "CI passed" then logs "Windows tests not run
    automatically: run them locally before release (owner rule 16)". "CI passed" green counts
    again for rules 6, 9 and 11, but while the Windows job is skipped, run
    `python -m pytest tests` locally before merging and say in the PR what ran. No job may
    start on a GitHub-hosted runner by itself (`test_ci_never_starts_by_itself_on_github_minutes`).
