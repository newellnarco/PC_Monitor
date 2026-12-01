# PC Monitor design

This is the design record for PC Monitor. Every feature is described here **before** it is
built, together with the tests that check it. Code is then built and tested against this
design.

**This file is append-only.** Don't delete or rewrite earlier text. When a design changes,
add a dated entry under the feature's *Changes* list (or under [Change log](#change-log))
saying what changed and why. Failures and their fixes go in [`../ledger.md`](../ledger.md).

Test levels:
- **Unit**: `tests/unit/`, pure functions with no network or browser.
- **Integration**: `tests/integration/`, real sockets and threads inside the Python code
  (HTTP handler, sampler loop with fake sensor feeds).
- **System**: `tests/system/`, the real `server.py` plus the dashboard in Chrome, as a web
  page and as the app window (with a stand-in for pywebview's window API).
- **Static**: CI lint job (`py_compile`, `ruff --select E9,F`, `node --check` of the page script).

Run everything: `pip install pytest psutil pillow playwright` then `python -m pytest tests`.

---

## F1. Sensor server and HTTP API (`server.py`)
Runs in the background on `127.0.0.1:8765`, separate from the window, so closing the window
keeps the hour of history.
- `GET /` and `/index.html` serve `index.html`, read fresh on every request.
- `GET /api/now` returns the latest snapshot (see F3). It is `{}` until the first sample.
- `GET /api/history` returns `{t, gpu, cpu, zone}` for the last hour only.
- `GET /api/settings` returns the settings plus `intervals` and `list_max`.
- `POST /api/settings` and `POST /api/speedtest` are accepted only with no `Origin` or one
  from `127.0.0.1:8765` or `localhost:8765`. Anything else gets a 403. Bad JSON gets a 400.
- Unknown paths get a 404.

Tests: integration `test_http_api.py` (all of the points above). System `test_server_api_is_up`.

## F2. Settings store
One store, `settings.json`, shared by the browser page and the app window.
- `interval` must be one of 1, 2, 5, 10, 30 or 60 s.
- `top_procs` and `events_shown` must be ints from 1 to 20 (bools are rejected).
- `hidden` is filtered to known card ids and kept in card order.
- `layout` is per card `{x, y, w, h|None}`, with values turned into ints and bad entries
  dropped. `None`, or nothing valid, means automatic layout.
- `window` needs int `x`, `y`, `width` and `height`.
- Bad values are ignored and the previous value stays.

Tests: unit `test_server_logic.py::test_interval_*`, `test_list_lengths_*`, `test_hidden_*`,
`test_layout_*`, `test_window_*`, `test_unrelated_*`. Integration `test_settings_post_*`.
System `test_dropdowns_save_settings`, `test_hide_card_save_and_show_again`.

## F3. Sampler snapshot
Every second it publishes CPU, GPU (nvidia-smi), memory with the top processes grouped by
name, fans, temperatures, network, power/UPS and issues. Temperatures are re-read on the
user's interval and everything else stays at 1 s. The board's "System" sensor from LHM takes
priority over the ACPI zone. A GPU fan with no LHM row gets a "GPU fan" row from nvidia-smi.
The last readings go to `last_sample.json` every 2 s as a black box.

Tests: integration `test_sampler.py::test_sampler_snapshot_and_issues` (snapshot shape,
temperature priority, GPU fan row, battery, black-box file). System
`test_page_goes_live_and_renders_every_card`.
Not yet covered: the temperature interval other than 1 s, per-process grouping and network rates.

## F4. Issue detection and tracking
A condition becomes an active issue once it has held for its hold time. A condition that
flickers off restarts its hold. Errors sort before warnings, then by start time. When an issue
clears, it moves to the recent list and `event_log.jsonl`. Power issues (`power_*`) go to the
permanent `power_log.jsonl` with how long they lasted. Thresholds: 80 °C (176 °F) for CPU,
GPU and board temperature warnings, an error above 95 °C for the CPU and 90 °C for the GPU,
a battery warning under 30 % and an error under 15 %, and more as listed in `sampler()`.

Tests: unit `test_issue_*`, `test_errors_sort_*`, `test_cleared_*`. Integration
`test_sampler.py` (battery, low battery, GPU temp error, CPU temp warn, offline after 5 s, no
LHM warning when LHM is fresh).
Not yet covered: UPS voltage and load, throttling, a stopped pump or fan, VRAM.

## F5. LibreHardwareMonitor parsing
Walks LHM's `data.json` tree for Temperature and Fan sensors, handles comma decimals, records
the hardware name and whether a sensor sits under a CPU node, and skips non-numeric values.
The CPU temperature is the first of package, tctl, core max and core average, otherwise the
highest CPU sensor. It uses one keep-alive connection, because LHM truncates on Connection: close.

Tests: unit `test_lhm_walk_extracts_temps_and_fans`.
Not yet covered: the CPU-temp pick order in `lhm_loop`.

## F6. Windows event log (hardware faults)
System-log errors and warnings from the last 14 days, from WHEA, nvlddmkm, Display,
Kernel-Power and similar sources, are sorted into Video card, CPU, Motherboard, Power and System.

Tests: unit `test_event_categories`. The PowerShell query itself has no test yet.

## F7. Hard shut-off detection
The machine was hard shut off if `last_sample.json` is older than the boot time **and** a
Kernel-Power 41 event is logged since. In that case the last readings are written to the power log.
Tests: none yet (needs a Windows event-log fixture).

## F8. Internet speed test
Runs against speed.cloudflare.com with 25 MB requests, 6 connections down and 4 up, 6 s each
way. It runs at startup, every 2 h and on demand, and retries 20 min after a failure.
Tests: integration `test_speedtest_post_triggers_a_run` (the on-demand trigger only).
The measurement has no test, because CI shouldn't depend on internet speed.

## F9. UPS over USB HID
Reads a CyberPower unit (0x0764) using NUT cps-hid report IDs: input and output voltage, load,
watts, runtime and on-mains status.
Tests: none yet (needs a fake `hid` module).

## F10. Dashboard page (`index.html`)
- On load it fetches settings and history, then polls `/api/now` every second. The status
  shows "live · updated …". If the server doesn't answer for 3 s, it shows "monitor server not
  responding" in red, and it recovers by itself.
- Every card renders (Events, Power, Network, CPU, Video card, Memory, Fans, Temperature graph).
  The CPU, Memory and Network cards show numbers.
- The Interval, top-N and events-shown drop-downs save at once and survive a reload.
- Helpers: `n`, `F`, `tempColor` (dim, normal, warn at 158 °F or more, bad above 176 °F),
  `mbps`, `rate`, `dur` and `esc`.

Tests: static `node --check`. System `test_page_goes_live_and_renders_every_card[browser]`,
`test_status_turns_red_when_server_stops_answering`, `test_dropdowns_save_settings`,
`test_page_helpers`.

## F11. App window and Edit mode (`?app=1`)
The window is frameless, with its own menu bar (Edit, Save, minimize, maximize, close) and
resize grips that call the pywebview API. In Edit mode cards can be hidden and shown again,
dragged and resized. Save stores the hidden cards, layout, list lengths and window geometry.
The window grows only when a card would be cut off. Cards are packed into 300 px columns until
the user drags one.

Tests: system `test_page_goes_live_and_renders_every_card[app-window]`,
`test_hide_card_save_and_show_again`, `test_app_menu_buttons_call_the_window`.
Not yet covered: dragging and resizing cards, Reset layout, fit-to-cards window sizing.

## F12. Desktop launcher (`app.py`)
It starts `server.py` if port 8765 is closed and opens the window at the saved geometry, or at
the default if the saved one is missing or bad. The icon comes from `icon.png` (cropped to a
square, 256 px, written to `.ico`), with a drawn fallback. Window size is clamped to between
`MIN_SIZE` and the monitor's work area. Maximize and restore toggle. Minimize goes to the tray,
and Exit stops the tray.

Tests: unit `test_app_logic.py` (geometry, icon, port check, clamping, maximize/restore,
minimize/restore/close).
Not yet covered: the real pywebview and Win32 calls (they need a desktop session).

## F13. Temperature graph
One hour of CPU, GPU and board temperatures in °F, with a hover tooltip and series toggles.
It also draws a stochastic oscillator of CPU temperature, computed on 15 s high/low/close bars
with 14-3-3 settings.
Tests: system `test_page_goes_live_and_renders_every_card` (samples accumulate with no errors).
Not yet covered: the stochastic values.

## F14. Development process (CI)
Every change goes through a PR. CI (`.github/workflows/ci.yml`) runs the lint job on Ubuntu and
the full pytest suite (unit, integration and system) on Windows with Python 3.14 and Chrome.

---

## Change log
- 2026-11-29: Wrote this document covering the features that already existed (F1 to F13) and
  added F14. Tests were added for the parts marked as covered. The "Not yet covered" notes list
  the known gaps.
- 2026-11-29: F10 and F14 now include ESLint on the page script (`no-undef` and related
  rules) in the lint job, because `tick()` catches its own errors and the browser tests can't
  see them (see ledger.md). The system tests also refuse to run against a server that is
  already using port 8765 in CI.

## F15. CI paths and PR rules (added 2026-11-29)
- A `changes` job compares the change with its base (the PR base, or the previous commit on a
  push) using `ci/check_docs.py classify`. If every file is a document, `docs_only=true`.
- `Docs check` always runs and checks the changed documents: UTF-8 with no NUL bytes, or the
  right signature for binary docs, no merge-conflict markers, no active content outside code
  spans, size limits, required docs still present, and no removed lines in `ledger.md` or
  `docs/DESIGN.md`.
- `Lint and syntax` and the Windows test job are skipped only when `docs_only=true`. A manual
  run always runs everything.
- `CI passed` fails if any job failed or was cancelled, or if lint or tests were skipped for a
  change that isn't docs-only.
- PR rules: one non-draft PR at a time, fold non-conflicting drafts in, delete the branch when
  the PR closes.

Tests: unit `tests/unit/test_check_docs.py` (classification, including that any single code file
forces the full suite; clean docs pass; scripts, javascript: links, conflict markers, bad UTF-8,
NUL bytes, bad image signature, edits to append-only files and deleting a required doc all fail).
Not yet covered: the workflow wiring itself (checked by running it on this PR).

## Change log (continued)
- 2026-11-29: Added F15, a fast docs-only CI path plus a summary "CI passed" check, and the
  one-open-PR and delete-branch rules, at the person's request, to cut CI time on docs changes.
- 2026-11-29: Review note: F7 (hard shut-off detection) and F9 (UPS over USB HID) have no tests
  yet. Read their "Tests: none yet" lines as **Not yet covered** (F7 needs a Windows event-log
  fixture, F9 a fake `hid` module). The earlier lines are kept because this file is append-only.
- 2026-11-29: Test fixtures now use explicit factory settings and isolated data files
  (ledger: `test-isolation`).
- 2026-11-29: F10: the page must report errors it catches itself (for example in `tick()`)
  through `console.error`. The system tests fail on any page `console.error`. The `index.html`
  change is part of the "connecting…" fix PR.
- 2026-11-29 (F15): CodeRabbit's guideline file is now the repo-root `best_practices.md`,
  matching the owner's other repos, instead of `ledger.md`/DESIGN.md/CLAUDE.md/AGENTS.md.
  It holds one rule per ledger family and is a required, append-only doc in the docs check.
  `.coderabbit.yaml` follows the fleet standard (chill profile, drafts reviewed, one
  review per push round, docs excluded from line review). Tests:
  `tests/unit/test_check_docs.py::test_every_ledger_family_has_a_best_practices_rule`,
  `test_reviewer_guidelines_file_is_required_and_append_only`,
  `test_rewriting_append_only_doc_fails`, `test_deleting_required_doc_fails[best_practices.md]`.
- 2026-11-29 (F15): CodeRabbit reviews a PR once, on its first non-draft run. `drafts: false`
  and `auto_incremental_review: false` in `.coderabbit.yaml` (CLAUDE.md rule 14), replacing
  the earlier `drafts: true`. Test: `tests/unit/test_check_docs.py::test_coderabbit_reviews_once_not_on_drafts`.
- 2026-11-29: **F11/F12 change: clean relaunch, one server per port, debug.log, page watchdog.**
  Why: after the Memory card shipped, a relaunched app window sat on "connecting..." (see
  ledger.md, family `page-startup`). Design, written before the code:
  - F12: on start `app.py` stops every Python process running `app.py` or `server.py` from its
    own folder (matched by resolved script path in `instances.py`, so other Python apps are left
    alone), waits for the port to be free, then starts a fresh server and window.
  - F1: `server.py` binds with `SO_EXCLUSIVEADDRUSE` and without `SO_REUSEADDR`. A second copy on
    the same port logs "already in use" and exits with code 1. Before, Windows let two servers
    share the port and answer requests at random.
  - F1/F10: `debug.log` in the app folder (git-ignored). Server and app log with Python
    `logging`; the page sends its errors, unhandled rejections and console output to
    same-origin-only `POST /api/log`. Background-loop errors are logged once per distinct error.
    Page loads and requests slower than 0.5 s are logged. `app.py` rolls it to `debug.log.1`
    past 2 MB. `PC_MONITOR_PORT` overrides port 8765 (tests use it to run beside a live copy).
  - F10: a script in `<head>` reloads the page if the main script has not started within 6 s,
    and logs "main script had not started" with the document's `readyState`.
  - F11: the page treats the pywebview bridge as missing until its methods exist (the real
    pywebview creates `window.pywebview.api` first and attaches methods later).
  Tests: unit `tests/unit/test_instances.py`; integration
  `tests/integration/test_single_server_and_log.py`; system `test_dashboard.py`:
  `test_page_recovers_when_its_main_script_never_arrives` (browser, app window, late bridge),
  `test_page_goes_live_when_a_reading_is_missing`, `test_startup_script_error_is_written_to_debug_log`,
  and a third mode `app-window-late-bridge` for `test_page_goes_live_and_renders_every_card`.
- 2026-11-29: **F11 change: card and window dragging/resizing when the cards do not fit.**
  Why: with the Memory card the automatic layout could need more columns than fit on the
  screen (it added columns until the cards fitted the screen height, with no limit on width).
  The board was then wider than the screen, and the drag guard ("undo a move that makes the
  cards outgrow the screen") rejected every card move and resize, because the layout was
  already over the limit before the move. The window's minimum width also became the full
  screen width, so the window could not be resized either. Design:
  - The automatic layout never uses more columns than fit the screen's width. If the cards are
    still taller than the screen, the graph shrinks first (as before), and as a last resort the
    app window scrolls vertically (the "never scrolls" rule gives way to "never cut a card off").
  - The drag guard undoes a move that makes the cards wider than the screen, or taller than the
    screen while they still fit it. Once the cards are taller than the screen (and the window
    scrolls), height is no longer a limit. A layout that is already too wide can still be
    rearranged, as long as the move makes it no wider.
  - F10: `tick()` reports a failed update with `console.error` (once per distinct error), which
    also reaches debug.log, instead of failing silently.
  Tests: system `test_cards_and_window_can_be_dragged_and_resized_when_cards_overflow`
  (app window on a small screen with a tall Events list) and
  `test_automatic_layout_is_never_wider_than_the_screen`.
- 2026-11-29: **Review fixes in PR #2** (CodeRabbit). F12: `rotate_log()` runs after earlier
  copies are stopped and closes this process's own handler before renaming `debug.log`.
  `instances.script_of()` matches only the script Python runs (options skipped, `-c`/`-m`
  excluded, later arguments ignored). F1: `/api/log` and `/api/settings` answer 400 to a
  `Content-Length` outside 0..cap before reading. F10: the startup requests for settings and
  history time out after 5 s, so updates always start. Tests: unit `test_instances.py`,
  `test_log_rotation.py`; integration `test_negative_content_length_is_refused`; system
  `test_page_goes_live_when_startup_requests_never_answer`.


## F16. Fleet alignment (added 2026-11-29)

The owner asked for PC Monitor to follow the best practices and rules of their other repos:
Muther (AlienInterface), Reef (netsniff), max4 and MAX3. Where one of those rules conflicts
with a rule the owner set for PC Monitor, the PC Monitor rule wins and the conflict is listed
in CLAUDE.md rule 15.

What is adopted:
- **Shared core.** The fleet's reviewer-agnostic best practices are copied unchanged into
  `best_practices.md`, which CodeRabbit reads (F15).
- **Process rules** in CLAUDE.md/AGENTS.md rule 15: stage files by name (never `git add -A`),
  mutation-check every regression test, never guess, never ask the owner to run anything,
  write new owner rules into the docs in the same session, check CI started after every
  push, never push during a running review, conventional-commit titles, small PRs.
- **Ledger IDs.** New ledger entries get a stable id `PCM-<FAMILY>-NNN` and the fleet's
  Discovered / Symptom / Root cause / Prevention fields, on top of the existing fields.
- **CI.** Every action pinned to a commit SHA with checkouts not keeping the token (the same
  pins the fleet uses). "Agent files in sync": CLAUDE.md and AGENTS.md must match apart from
  their title line. "Review bypass": a PR titled `docs:`, `docs(...)` or `chore(docs)` skips
  CodeRabbit, so CI fails it if the change has any code file.

Tests (`tests/unit/test_check_docs.py`): `test_docs_title_on_code_change_fails`,
`test_title_ok_when_it_matches_the_change`, `test_agent_files_must_match_apart_from_title`,
`test_repo_agent_files_match`, `test_ci_actions_pinned_and_no_persisted_token`, and
`test_every_ledger_family_has_a_best_practices_rule` (covers the new `commit-hygiene` family).
Each new test was mutation-checked: the guard was reverted and the test failed.

Not yet covered: staging files by name is a local habit CI can't see; the shared-core copy
isn't checked against the fleet's copy automatically (CI here can't read the other repos).
- 2026-11-29 (F16, review fixes): the title check now reads `ignore_title_keywords` from
  `.coderabbit.yaml` and matches them anywhere in the title, case-insensitively, as
  CodeRabbit does; CI also re-runs on `edited` and `ready_for_review`. Tests:
  `test_title_with_configured_skip_keyword_on_code_change_fails`,
  `test_skip_keyword_title_ok_on_docs_only_change`,
  `test_repo_title_check_reads_the_real_coderabbit_keywords`,
  `test_ci_reruns_on_title_edit_and_ready_for_review`.
- 2026-11-29 (F16, review follow-up): the title check fails if `.coderabbit.yaml` can't be
  read, instead of treating it as "no keywords". Test:
  `test_title_check_fails_closed_without_coderabbit_config`.
- 2026-11-29: **F11 change: a saved card layout wider than the screen.** Why: after PR #2 the
  person still could not move or resize cards or resize the window. Reproduced in the real
  pywebview window (WebView2, reached over its DevTools port), not only in a browser: their
  saved manual layout is 1840 px wide (saved earlier, before the automatic layout was capped),
  but their screen is 1641 CSS px (1920 px at 117 %). PR #2 capped only the *automatic* layout,
  so this saved layout was still wider than the screen. Then the window's minimum width was
  the whole screen (`minW()` = board width, capped at the screen), its minimum height the whole
  screen, the right-hand cards were cut off, and card moves were refused or slid back. Design:
  - When a saved layout is wider than the screen in the app window, it is not used: the page
    switches to the automatic layout (which fits), logs it to debug.log, shows a toast, and
    shows Save so the person can keep the new layout.
  - New system test level: `tests/system/test_app_window.py` starts the real `app.py`
    (pywebview + WebView2) from a temp copy with a DevTools port and drives it over CDP, so
    the real window bridge, real screen size and real resizing are tested, not a stand-in.
  Tests: `test_saved_layout_wider_than_the_screen_is_replaced` (browser stand-in, crowded
  screen) and, in the real window, `test_real_window_resizes_and_cards_move`.
- 2026-11-29: **F11 change: cards never smaller than their content.** Why: the person could
  shrink cards until their content scrolled or overlapped (see ledger PCM-LAYOUT-003). Design:
  cards are at least `CARD_W` (300 px) wide; a height chosen by resizing is a minimum, so a card
  grows when its content grows and the layout makes room; only the graph card has a fixed
  height, at least `TEMP_MIN_H` (240 px). Saved layouts with smaller cards are shown at these
  minimums. The Events card's past-events list keeps its own scroll (max 230 px) because the log
  can be long. Tests: `test_cards_never_get_smaller_than_their_content`,
  `test_saved_layout_with_tiny_cards_is_shown_in_full`, `test_graph_card_resizes`, and the
  real-window `test_real_window_resizes_and_cards_move`.
- 2026-11-29: F12: `PC_MONITOR_DEBUG_PORT` (environment, unset normally) turns on WebView2's
  DevTools port through pywebview's `REMOTE_DEBUGGING_PORT` setting, for the real-window tests
  (ledger PCM-ISO-004).
- 2026-11-30: **F11 change: a moved card stays where it is dropped.** Why: after PR #4 the
  person reported that dragging a card "starts to move it or not let me at all and then it
  snaps back" (ledger PCM-LAYOUT-004). Two rules caused it: after every move, and on every
  1-second update, each card slid up and left until it met a neighbour, so a card dropped in
  open space slid back; and a move that would make the cards wider than the screen, or taller
  while they still fit, was undone outright. New design for the manual layout:
  - Cards stay exactly where they are put (snapped to 10 px). The only thing that moves other
    cards is overlap: a card that would overlap another is pushed straight down below it,
    keeping the gap. Nothing slides up or left by itself.
  - A move or resize is never refused. It is clamped instead: a card can't go past the left
    or top edge or past the right edge of the screen, and a card can't be made wider than the
    space to the screen's right edge. Moving lower is allowed; if the cards get taller than
    the screen, the window scrolls.
  Tests (real window and browser stand-in): `test_real_window_dropped_card_stays_put`,
  `test_card_dropped_in_open_space_stays_put`, `test_card_dragged_past_the_edge_stops_at_it`.
- 2026-11-30: F10 Fans card: each row shows the fan's name only (the "· motherboard" /
  "· video card" suffix is gone; the name says what the fan is). Test:
  `test_fan_rows_show_the_name_only` (ledger PCM-LAYOUT-005).
- 2026-11-30: F10 Video card: the VRAM tile moves to the first slot of the second row and
  shows used/total, e.g. "5.0/24.0" (the total in smaller, dimmer type). That row's columns are
  1.5 : 1 : 1 : 1 so the widest value, "24.0/24.0", fits without being cut off or running
  into Hot spot. The footer line "VRAM x of y GB · fan duty n%" is removed: VRAM is in the
  tile and fan speed is in the Fan tile and on the Fans card. The VRAM bar stays. Test:
  `test_video_card_vram_tile` with the widest values (24.0/24.0 GB, 212 °F, 3500 RPM).

## F17. Motherboard card (added 2026-11-30)

The person asked for a card with the motherboard's details. Design, written before the code:

**What it shows.** Board maker, model and version (revision); the board serial number;
BIOS vendor, version and release date; system maker and model; and the case type. On this PC
Windows reports, for example, an MSI "MPG B560I GAMING EDGE WIFI (MS-7D19)" board, version 1.0,
American Megatrends BIOS 1.90 from 2024-07-06, and a "Desktop" case.

**Where it comes from.** One PowerShell `Get-CimInstance` query (about 25 ms) of
`Win32_BaseBoard` (Manufacturer, Product, Version, SerialNumber), `Win32_BIOS` (Manufacturer,
SMBIOSBIOSVersion, ReleaseDate as a UTC `yyyy-MM-dd` date), `Win32_ComputerSystem`
(Manufacturer, Model) and `Win32_SystemEnclosure` (ChassisTypes), returned as one JSON object.
The board's form factor (ATX, Micro-ATX, Mini-ITX) is **not reported by Windows**: SMBIOS has
no such field that Windows exposes, so the card shows the case type from `ChassisTypes`
(SMBIOS chassis codes, for example 3 = Desktop, 7 = Tower, 10 = Notebook) and does not guess
a form factor from the model name.

**Read once.** This data does not change while Windows runs, so `server.py` reads it once,
in its own thread (`board_loop`) at server start, never in the 1 s sampler. If the query fails
(non-zero exit, timeout after 30 s, not JSON) it tries again 30 s later, at most 3 times in
all, then stays in the error state until the server restarts. Each failure goes to debug.log
through `log_failure` with a generic message that never contains the query's output (which
holds the serial number).

**Cleaning (`parse_board`).** Every field must be a string (explicit type check, so a number,
bool, list or null becomes "not reported"). Strings are trimmed and capped at 100 characters.
Vendor placeholder strings are treated as not reported, case-insensitively: "Default string",
"To be filled by O.E.M.", "System Serial Number", "Base Board Serial Number", "System Product
Name", "System Manufacturer", "System Version", "Not Applicable", "Not Specified", "None",
"N/A", "O.E.M.", "Chassis Serial Number", "Serial Number", "123456789", "0", "Invalid" and
"x.x". The BIOS date must look like `yyyy-mm-dd`. The case type is the name of the first known
SMBIOS chassis code in the list (ints only, bools rejected); an unknown code shows as
"type N"; codes 1 and 2 (Other, Unknown) and an empty list mean not reported.

**API.** `/api/now` gains `mobo`: `{"status": "loading"}` until the read finishes, then
`{"status": "ok", "board_maker", "board_model", "board_version", "serial", "bios_vendor",
"bios_version", "bios_date", "system_maker", "system_model", "chassis"}` (each a string or
null), or `{"status": "error"}` after the last try failed. The object is swapped in whole, so
a snapshot never holds half a result. The card id is `mobo` (`#board` is already the cards'
container), added to `CARD_IDS` so it can be hidden, moved, resized and saved like the others.

**Card.** Title "Motherboard". A two-column list of label
and value; long values wrap instead of being cut off, so the card stays at least `CARD_W` wide,
grows to fit, and follows the F11 rules (Hide button in Edit mode, move, resize, a chosen height
is a minimum). Rows whose value is not reported are left out. States, each with its own text:
- no `mobo` in the snapshot (an older server) or `loading`: "Reading motherboard details…"
- `error`: "Windows did not return motherboard details (the WMI query failed)."
- `ok` with nothing reported: "Windows reports no motherboard details for this PC."

**Serial number privacy.** The serial identifies this one PC, and the dashboard is easy to
screenshot and share, so it is **masked by default**: eight dots then its last four
characters (all dots if it is four characters or fewer), with a "Show" button that reveals it
and turns into "Hide". The choice is not saved: every page load starts masked. The page only
re-renders the card when its content changes, so the button is not replaced while it is being
clicked. The server is already bound to 127.0.0.1, and the serial is never written to
debug.log, `last_sample.json` or `settings.json`.

Tests:
- Unit `tests/unit/test_board.py`: placeholders, non-strings, trimming and length cap, BIOS
  date format, chassis codes (known, unknown, bool, empty, Other/Unknown, not a list),
  `read_board` with a fake runner (good JSON, non-zero exit, not JSON, not an object, timeout),
  `board_loop` (stops after the first success, error after 3 failures with 2 waits, never logs
  the query output), and `mobo` accepted as a card id in hidden and layout settings.
- Integration `test_sampler.py`: the snapshot carries `mobo` (`loading` while no read ran).
  `tests/integration/test_board_wmi.py`: the real PowerShell query on Windows returns an `ok`
  result whose fields are strings or null, within its deadline.
- System `test_dashboard.py`: the card renders in every mode (`CARDS`); it appears in the
  card-shrinking and tiny-saved-layout tests; `test_board_card_masks_serial_until_shown`
  (masked, Show reveals, Hide masks, stays masked across updates, long values wrap without
  overflow); `test_board_card_states` (missing, loading, error, nothing reported); and `mobo`
  in `test_page_goes_live_when_a_reading_is_missing`.
Not yet covered: the retry timing against a real failing WMI service.
- 2026-11-30 (F17, PR #5 review): **partial reads.** Each WMI class is queried on its own and a
  class that fails is named in `failed`; `read_board` then returns `status: "partial"` with
  everything that was read. `board_loop` shows a partial result at once, retries it (3 tries,
  30 s apart), keeps it if the last try is no better, and never replaces it with a later
  failure; only nothing at all after 3 tries is `error`. The card shows a partial result's rows
  plus "Some details could not be read from Windows (class names)". A missing enclosure no
  longer reads as chassis code 0. Show/Hide keeps keyboard focus on the serial button. The real
  WMI test is opt-in (`PC_MONITOR_WMI_TEST=1`), so CI's suite doesn't depend on the runner's
  firmware; in CI it is **Not yet covered**. Tests: the partial-result unit tests in
  `tests/unit/test_board.py`, `test_board_card_partial_result_shows_what_was_read`, and the
  keyboard and reveal-then-reload steps in `test_board_card_masks_serial_until_shown` (ledger
  PCM-READ-001, PCM-LAYOUT-008, PCM-CICHECK-006, PCM-ISO-007).
## F18. Three temperature cards (added 2026-11-30)

**Why.** The person: the "Temperature — last hour" card put GPU, CPU package and motherboard
on one shared °F axis, so a cool sensor was a flat line squashed under a scale set by the
hottest one (and by the 176 °F limit, which the old scale always kept in view). They asked
for three separate cards, GPU, CPU and Motherboard temperature, each with its own chart and
its own scale fitted to that sensor, "and same red band of bad" on each. This replaces the
single graph card of F13 (F13 stays as the record of what it was).

**Design.**
- Three cards, `temp_gpu`, `temp_cpu` and `temp_board` (titles "GPU temperature",
  "CPU temperature", "Motherboard temperature"), each drawing one series (`gpu`, `cpu`,
  `zone`) over the last hour. They share the one history the page already keeps, so nothing
  changes on the server's sampling side or in `/api/history`.
- **Own scale.** `tempScale(values)` fits the axis to that card's readings: 2 °F of room
  above and below, rounded out to 5 °F, at least 10 °F tall, grid step 2, 5, 10 or 20 °F
  depending on the span. No sensor's scale depends on another's.
- **Same red band on every card.** Each card shades everything above the recommended limit
  (`LIMIT`, 176 °F) in the same light red with the same dashed line and label. When the
  readings come within 10 °F of the limit, the scale stretches to include it so the band
  sits at its true height. When they are far below it (a motherboard at 90 °F), the axis is
  not stretched to 176 °F, since that would flatten the line again; instead a fixed 18 px red
  strip across the top of the plot stands for "over 176 °F", labelled "off this scale".
  The threshold itself is unchanged (one limit for all three, as before).
- **Stochastic** (14-3-3 on 15 s bars, right-hand 0 to 100 scale) stays, on the CPU card
  only, computed from CPU readings only. It no longer falls back to the GPU when there is no
  CPU reading, since that would draw a GPU indicator on the CPU card.
- **Read every.** Each card's title bar has the "read every" selector and the sample count.
  They are the same setting: changing one changes all three and saves once.
- **Hover** shows the time and that sensor's reading. The big number above each chart is
  the latest reading, coloured with `tempColor`.
- **Cards like the others.** Each can be moved, resized and hidden on its own in Edit mode,
  and shows up in the hidden-cards list under its own name. They keep the graph card rules:
  fixed height once resized, never shorter than `TEMP_MIN_H` (240 px), never narrower than
  `CARD_W` (300 px).
- **Automatic layout.** The other cards are packed into columns as before; the three
  temperature cards go below them, side by side, sharing the width of the columns (with
  one column they stack). If that is taller than the screen, more columns are used first;
  as a last resort the temperature cards share the height that is left, down to
  `TEMP_MIN_H`, and past that the window scrolls.
- **Saved settings from before the split** (`server.py`, `apply_settings`): a hidden
  `temps` card becomes all three hidden; a saved `temps` position becomes three cards in the
  same place, side by side when it was at least three cards wide, otherwise stacked. The
  page's usual overlap rules then settle them. Settings that already name the new cards are
  left alone.

**Tests** (written before the build):
- Unit `tests/unit/test_server_logic.py`: `test_old_hidden_temps_card_hides_all_three`,
  `test_old_wide_temps_layout_splits_side_by_side`,
  `test_old_narrow_temps_layout_stacks`, `test_new_temperature_cards_win_over_old_temps`,
  and the existing hidden/layout tests with the new ids.
- System `tests/system/test_dashboard.py`: every card renders (now with the three new
  ids, in browser and app-window modes); `test_each_temperature_card_has_its_own_scale`
  (fed readings of about 150, 120 and 90 °F: each axis fits its own sensor, the motherboard
  axis is not stretched to the limit); `test_red_band_on_every_temperature_card` (reads the
  canvas pixels at the top of each plot); `test_stochastic_only_on_the_cpu_card`;
  `test_read_every_selector_is_shared_by_the_temperature_cards`;
  `test_each_temperature_card_hides_on_its_own`; `test_graph_card_resizes` and the
  drag/resize/overflow tests for each of the three cards;
  `test_old_temps_layout_shows_three_cards_without_overlap`.
- Real window `tests/system/test_app_window.py`: the saved layout used there is the
  person's real pre-split one (with `temps`); the three cards appear, fit the screen,
  resize and move.

Not yet covered: how the cards look (checked by eye in the real window, screenshot in the PR).
- 2026-11-30 (F18, change while building): **no stochastic on the temperature cards.** The
  person, after the design above was written: "remove stochastic from temp cards". So the
  stochastic overlay (14-3-3 on 15 s bars), its right-hand 0 to 100 scale, its 20 % and 80 %
  lines and its legend are gone from every temperature card, the CPU card included, and the
  code that computed it was removed. The plot uses the room the right-hand scale took. The
  design bullet above that keeps it on the CPU card no longer applies. Test:
  `test_no_stochastic_on_the_temperature_cards` (replaces the planned
  `test_stochastic_only_on_the_cpu_card`), and the real-window test checks the same.
- 2026-11-30 (F18, change while building): **the time shown follows the card's width.** The
  person: "change chart to show as much time as resized to for all temps gauges". Each
  temperature card no longer shows a fixed last hour. Its window is the plot width times
  `SECS_PER_PX` (6 s per pixel), so a 300 px card shows about 25 minutes, a card a third of a
  1600 px screen about 50 minutes, and a full-width card about 2.5 hours. It changes live
  while the card is resized, and the card's title says what it shows ("GPU temperature ·
  last 25 min"). The time-axis labels are spaced to the window. The sample count is no longer
  in the title bar ("read every" stays).
  - **History kept long enough for the widest card.** A card can't be wider than the screen
    in the app window, and 6 s/px across a 3840 px (4K at 100 %) screen is 6.4 hours, so the
    server now keeps 8 hours (`HISTORY_SECONDS` 3600 to 28800, one reading per second at
    most: about 29 000 rows, under 1 MB of JSON once at page load). `/api/settings` reports it
    as `history_seconds` and the page keeps the same amount, so the two can't disagree. A
    window wider than the history kept is capped at it.
  - **Drawing cost.** With up to 28 800 points per card, each line is drawn with one low and
    one high point per pixel column, which looks the same and stays cheap at one redraw a
    second.
  Tests: integration `test_history_drops_rows_older_than_the_history_kept` (was
  `..._older_than_an_hour`, which encoded the old 1 h), `test_settings_get_includes_choices`
  (now also `history_seconds`); system `test_time_shown_follows_the_card_width` (drag a card
  wider: its window grows by 6 s per extra pixel and its title changes),
  `test_history_kept_covers_the_widest_card`.
- 2026-11-30 (F18, found in the real window): at 300 px the title bar could not hold the
  card name, "last 22 min", "read every" and its selector, so the selector was cut off. The
  title bar now holds the name and the time shown ("last 22 min"); "read every" and its
  selector sit at the right of the row with the current reading. The off-scale band label is
  shortened to "Over 176°F (above this scale)" so it fits a 300 px card.
- 2026-11-30 (F18): the selector's label is "every" (not "read every") so the reading row
  fits one line at 300 px; its tooltip still says "How often temperatures are read". Ledger
  PCM-LAYOUT-009.
- 2026-11-30 (F18, CodeRabbit review of PR #7): "within 10 °F of the limit" is measured from
  the highest reading itself, not from the padded and rounded top of the scale (ledger
  PCM-LAYOUT-010). The band's lower edge is kept inside the plot, so when every reading is
  above the limit the whole plot is shaded (PCM-LAYOUT-011). Tests:
  `test_each_temperature_card_has_its_own_scale` (164 °F and 166 °F cases),
  `test_red_band_stays_inside_the_plot_above_the_limit`.


## F19. Helper processes end with the server (added 2026-11-30)
The server starts helper programs: `nvidia-smi -l 1` (streams GPU readings for as long as it
runs) and short PowerShell queries. Windows does not end a program's children when the program
is stopped, so each time the server was restarted (killed, or its window closed by `app.py`'s
relaunch) its `nvidia-smi` kept running with no parent. Ten were found running on 2026-11-30.

Design:
- **Job object.** At start, before any thread runs, `server.py` puts itself in a new Windows
  job object with `JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE` (`tie_children_to_server()`). Every
  child it starts afterwards is in the same job, and Windows ends all of them when the server
  process ends for any reason (normal exit, crash, `taskkill /F`). The handle is kept for the
  life of the process. Off Windows, or if any call fails, it logs one line and carries on: the
  monitor must still run.
- **Clean up earlier leaks.** At start the server also stops `nvidia-smi` processes that run
  PC Monitor's own query (`--query-gpu=` with the server's `GPU_FIELDS` and `-l`) and whose
  parent is gone (no process with that id, or one started after the child, so the id was
  reused). Readers whose parent server is still running (a second copy on another port) are
  left alone. The decision is the pure function `instances.is_orphan_gpu_reader()`.

Tests:
- Unit `tests/unit/test_instances.py`: `is_orphan_gpu_reader` for our query with no parent,
  a reused parent id, a live parent, another program's `nvidia-smi` query, a one-shot query
  without `-l`, a non-`nvidia-smi` program and a missing command line.
- Integration `tests/integration/test_child_processes.py` (Windows): a Python process that
  calls `tie_children_to_server()` and starts a long-running child is killed with
  `TerminateProcess`; the child must be gone within 5 s. A control run without the call shows
  the child survives, so the test can tell the two apart.
Not yet covered: the orphan clean-up against a real `nvidia-smi` (CI runners have no NVIDIA GPU).
- 2026-11-30 (F19, PR #8 review): the clean-up matches the reader's **exact** arguments, from
  one shared definition `instances.gpu_reader_args()` that `gpu_loop` also starts `nvidia-smi`
  with; another interval, format or extra argument is left alone. Tests that run the app from a
  folder copy every root module (`APP_FILES`), and the child-process test runs from such a copy
  with factory settings (ledger PCM-INST-004, PCM-ISO-008).
## F21. Pump and CPU fan speed colors (added 2026-11-30)

The person asked for red, yellow and green on the CPU fan and pump readings in the Fans card,
so that a problem shows at a glance. What happened: the AIO pump and radiator fan cables were
on each other's headers. "Pump Fan" read about 1,600 RPM (really the radiator fans) and
"CPU Fan" about 3,200 RPM (really the pump). After the cables were swapped back, the pump
reads about 3,270 RPM and the fans about 1,580 RPM. Earlier the pump also read 0 RPM. None of
this stood out on the card. Design, written before the code:

**Which rows.** A fan whose name contains "pump" is a pump; a name containing "cpu fan" is
the CPU fan (LibreHardwareMonitor names them "Pump Fan" and "CPU Fan" on this MSI board).
Other fans (system, GPU) are not colored: their normal speeds vary too much to judge.

**Ranges.** Each kind has four thresholds `[red_below, yellow_below, yellow_above, red_above]`
in RPM. A reading below `red_below` or above `red_above` is red; otherwise below
`yellow_below` or above `yellow_above` is yellow; otherwise green. Defaults:
- Pump `[2000, 2600, 4200, 6000]`: AIO pumps run about 2,600 to 4,200 RPM at full speed
  (this one about 3,270). Under 2,000 is a stalled or failing pump, or a fan on the pump
  header (the swap read 1,600). 2,000 to 2,600 is a slow pump worth checking.
- CPU fan `[1, 400, 2200, 2800]`: radiator and CPU fans run about 400 to 2,200 RPM (these
  about 1,580). 0 is a stopped fan. Above 2,800 is almost always a pump on the CPU fan
  header (the swap read 3,200). 2,200 to 2,800 is unusually fast.

**Display.** The RPM value of a colored row is shown in green, yellow or red with a colored dot
before the name, and its tooltip gives the expected range ("expected 2,600 to 4,200 RPM").
If the pump reads below its `yellow_below` while the CPU fan reads above its `yellow_above`,
a red note says the two readings look swapped and to check which cable is on the CPU_FAN and
PUMP_FAN headers.

**Configurable.** `settings.json` gains `fan_ranges: {"pump": [...], "cpu_fan": [...]}`,
returned by `GET /api/settings` and accepted by `POST /api/settings`. Each list must be four
ints (bools rejected) from 0 to 20,000 that never go down; a bad list is ignored and the
previous one stays; one kind can be changed without the other. There is no editor on the page
yet: the person (or Claude) edits `settings.json` and restarts the server, or POSTs the
setting. If the page can't load settings it uses the same defaults.

Tests:
- Unit `test_server_logic.py`: `test_fan_ranges_default`, `test_fan_ranges_accept_valid_lists`,
  `test_fan_ranges_reject_bad_lists` (wrong length, bool, float, string, negative, over
  20,000, going down, not a dict), `test_fan_ranges_one_kind_at_a_time`.
- Integration `test_http_api.py`: `test_settings_get_includes_choices` also checks
  `fan_ranges`; `test_settings_post_fan_ranges` (valid saved and returned, bad ignored).
- System `test_dashboard.py`: `test_fan_level_helper` (`fanLevel` edges), and
  `test_fan_colors` for the swapped readings (both red, swap note), the fixed readings (both
  green, no note), a stopped pump (red), a slow pump (yellow), a GPU fan left uncolored, and
  ranges taken from settings.
Not yet covered: a server-side event (Events card) for a slow pump or swapped cables; only the
pump-stopped event exists (F4).
- 2026-11-30 (F21, change while building): **swapped cables also go to Events.** Taken from a
  parallel branch (`feat/fan-ranges`, built by another thread by mistake, then deleted):
  `server.py` `fans_look_swapped` uses the same rule as the card, with the saved ranges, and
  `add_fan_issues` raises a `fans_swapped` warning (category CPU, held 5 s) so a swap is on
  record even when nobody is watching. A stopped pump (0 RPM) doesn't count as swapped, on the
  card or in Events, since it has its own "pump has stopped" error. Tests: unit
  `test_fans_look_swapped`, `test_fans_swapped_follows_saved_ranges`,
  `test_swapped_issue_raised_only_when_swapped`; system `test_fan_colors` gains the
  stopped-pump-with-fast-CPU-fan case. Still not covered: a slow-pump event.

## F22. Target temperatures for the GPU, CPU and motherboard (added 2026-11-30)

The person, right after asking for F21: "and with target temp for GPU and for motherboard."
So each temperature gets the same red, yellow and green, measured against a target and a
limit for that sensor. Design, written before the code:

**Targets.** Each sensor has `[target, limit]` in °F. At or below the target is green; above
the target up to the limit is yellow; above the limit is red. Defaults:
- GPU `[167, 176]`: 75 °C is a normal ceiling for a GPU under load; 80 °C is the limit the
  app already uses (CLAUDE.md, `LIMIT`).
- CPU `[158, 176]`: the same as before (yellow from 158 °F, red over 176 °F), now green
  below 158 °F instead of plain text.
- Motherboard `[113, 131]`: a board sensor normally reads 30 to 45 °C; over 55 °C means poor
  case airflow. The shared 176 °F line was far too high to ever warn about a board.

**Where the colors show.** The latest reading on each temperature card (F18), the CPU card's
Temp and the Video card's Temp. Each has a tooltip "target 167 °F, limit 176 °F". The GPU hot
spot and memory junction tiles keep the shared `tempColor` (they run hotter by design).

**On the charts.** The red band of each temperature card now starts at that sensor's own
limit (so the motherboard card's band sits at 131 °F; GPU and CPU stay at 176 °F), with the
same "on scale within 10 °F, otherwise a strip off the scale" rule as F18. A dashed green
line marks the target when it falls inside the card's scale (the scale is not stretched for
it), with no label, so it doesn't crowd the band's label. This changes F18's "same red band
on every card": the band looks the same on every card but sits at each sensor's limit.

**Configurable.** `settings.json` gains `temp_targets: {"gpu": [t, l], "cpu": [t, l], "zone":
[t, l]}` (`zone` is the motherboard series), returned by `GET /api/settings` and accepted by
`POST /api/settings`. Each pair must be two ints (bools rejected) from 32 to 250 °F with the
target at or below the limit; a bad pair is ignored and the previous one stays; one sensor can
change without the others. As with F21, no editor on the page yet. If the page can't load
settings it uses the defaults.

**Not changed.** The server's own Events (F4) still use 80 °C for the GPU, CPU and
motherboard "temperature high" events.

Tests:
- Unit `test_server_logic.py`: `test_temp_targets_default`, `test_temp_targets_accept_valid`,
  `test_temp_targets_reject_bad` (wrong length, bool, float, string, out of range, target
  above limit, not a dict, unknown sensor), `test_temp_targets_one_sensor_at_a_time`.
- Integration `test_http_api.py`: `temp_targets` in `GET /api/settings`;
  `test_settings_post_temp_targets`.
- System `test_dashboard.py`: `test_temp_level_helper` (edges for each sensor);
  `test_temperature_colors_follow_targets` (GPU 160 / CPU 170 / board 140 °F gives green,
  yellow and red on the temperature cards, the CPU card and the Video card, with tooltips);
  `test_band_and_target_line_follow_each_sensor` (the motherboard band at 131 °F, GPU and CPU
  at 176 °F; the target line drawn when on the scale); `test_temp_targets_from_settings`.
Not yet covered: Events at the configured limits (see "Not changed").
- 2026-11-30 (F18, changed by F22): the red band is no longer at one shared 176 °F on every
  card; each card's band is at its sensor's limit (F22). The band label names that limit.
- 2026-11-30 (F22, change while building, at the coordinator's request): **Events use the
  same limits.** `server.py` `add_temp_issues` raises the GPU, CPU and motherboard
  "temperature high" events above each sensor's `temp_targets` limit (so the motherboard warns
  over 131 °F, not 176 °F), replacing the shared `TEMP_LIMIT_C = 80`, which is removed. The
  error levels are unchanged (GPU over 90 °C, CPU over 95 °C). This replaces the "Not changed"
  paragraph and its "Not yet covered" line above. Tests: unit
  `test_temp_events_use_each_sensors_limit`, `test_temp_events_follow_saved_limits`.

## F20. GPU controls: one-click presets and manual settings (added 2026-11-30)
The person asked (2026-11-30): "There is an RTX GPU app on my pc. can you connect into that to
allow for adjustments on GPU?", then chose "Everything, including fans" and added: "if you can
give me similar ability to one-click for best config for each, and manual controls."

The app on the PC is ASUS GPU Tweak II 2.3.8. It has no API or command line, so PC Monitor
controls the GPU itself and takes over from GPU Tweak II (whose logon start is turned off only
with the person's OK). Card: NVIDIA RTX 3090 Ti reference board, driver 621.40.

What can be controlled, and how (checked on the Office PC 2026-11-30, read-only):
| Setting | Range on this card | Method | Admin? |
|---|---|---|---|
| Power limit | 100 to 450 W, default 450 | `nvidia-smi -pl <W>` | yes |
| GPU clock cap | 210 to 2100 MHz max | `nvidia-smi -lgc 210,<MHz>`, reset `-rgc` | yes |
| Fans (2 coolers) | 30 to 100 %, or driver auto | NVAPI `ClientFanCoolersSetControl` (0xA58971A5), the call LibreHardwareMonitor uses | reads: no; writes: to be checked on first use |
Not in scope: clock and memory **offsets** (overclocking, GPU Tweak's "+400 MHz memory"). They
need undocumented NVAPI P-state calls; can be added later as its own feature.

### Presets (one click)
| Preset | Power limit | Clock cap | Fans |
|---|---|---|---|
| Silent | 300 W | 1700 MHz | Quiet curve: 30 % up to 60 °C, 45 % at 70, 65 % at 80, 100 % at 85 |
| Gaming | 350 W | none | Driver auto |
| Performance | 450 W | none | Cool curve: 40 % up to 50 °C, 60 % at 60, 80 % at 70, 100 % at 78 |
| Default | 450 W (driver default) | none (`-rgc`) | Driver auto |
Gaming's 350 W is the cap suggested to stop the PSU tripping. Performance shows a warning while
`power_log.jsonl` holds a hard shut-off from the last 30 days. Presets are a table in
`gpu_control.py`; every value is checked against the card's own limits at start.

### Manual controls
Power limit slider (card min to max, 5 W steps), clock cap slider (off, or 1000 MHz to the
card's max, 5 MHz steps), fans: Auto, Fixed % (30 to 100) or Curve (4 points, temperature
40 to 90 °C and 30 to 100 %, kept rising). Changing any value turns the preset label into
"Custom". The page shows what the driver reports back, not what was asked for.

### Safety
- **Limits in two places.** The server clamps and validates every value, and the elevated
  helper validates again before running anything. Unknown keys, non-numbers and booleans are
  refused (400), never guessed.
- **Fan floor and heat override.** Manual fans never go below 30 %. At 80 °C GPU (176 °F, the
  app's `TEMP_LIMIT_C`) fans go to 100 % until the GPU is below 75 °C, whatever the setting,
  and an issue is logged.
- **Fans go back to auto** when the server stops cleanly, when the fan loop fails three times
  in a row, and by a watchdog: the helper task runs every minute and, if the server's
  heartbeat file is older than 15 s while fans are manual, sets them to driver auto.
- **Power limit and clock cap** reset to driver defaults at reboot; the helper re-applies the
  saved setting at logon. "Default" restores the driver defaults at once.
- **One tool in charge.** If GPU Tweak II is running, or its logon task is enabled, the card
  says so and Apply is disabled until it is off (button: "Turn off GPU Tweak II at startup",
  done by the helper).
- Every change goes to `debug.log` with the old and new values.

### Elevation
Power limit and clock cap need admin. A scheduled task "PC Monitor GPU" (highest privileges,
created once, which shows one Windows approval prompt) runs `gpu_helper.py`. The server writes a
request (`gpu_request.json` in the app folder: preset values only) and starts the task with
`schtasks /Run`; the helper validates it, runs `nvidia-smi` with fixed argument lists, and
writes `gpu_result.json`. The same task runs at logon (re-apply) and every minute (watchdog).

### API
- `GET /api/gpu`: `{available, helper_ready, limits:{power_min, power_max, power_default,
  clock_max}, now:{power_limit, clock_cap, fan_mode, fan_pct[]}, preset, custom,
  conflict:{gputweak_running, gputweak_autostart}, error}`.
- `POST /api/gpu`: `{preset}` or `{power_w, clock_cap, fan:{mode, pct | curve}}`; same Origin
  check as `/api/settings`. The choice is kept in the request file (`gpu_request.json` in
  `%ProgramData%\PC Monitor`), which the helper re-applies at logon; it is GPU state, not a
  page preference, so it is not in `settings.json`.
- `POST /api/gpu/setup`: starts the one-time elevated setup (`gpu_setup.ps1`), which copies
  `gpu_helper.py` and `gpu_control.py` to `%ProgramFiles%\PC Monitor` (only administrators can
  change them, so the elevated task never runs a file the user account can edit) and registers
  the task.

### Build steps (one PR each, under about 400 code lines)
1. This design, `gpu_control.py` (limits, presets, validation, fan curve maths),
   `GET/POST /api/gpu`, the helper and setup (power limit and clock cap), and the card with
   presets, power and clock sliders. Fans show "driver auto" until step 2.
2. Fans (NVAPI, curve loop, heat override, watchdog).
3. Switch-over from GPU Tweak II, with the person's OK, and the first real writes on the
   Office PC.

Tests:
- Unit `tests/unit/test_gpu_control.py`: validation refuses out-of-range, non-number, boolean
  and unknown keys; every preset is inside the card's limits (and is refused if a card's limits
  are narrower); curve interpolation, clamping and rising order; fan floor; heat override with
  its 5 °C hysteresis; exact `nvidia-smi` argument lists; request-file parsing; GPU Tweak II
  detection with fake process and task lists; the Performance warning from a fake power log.
- Integration `tests/integration/test_gpu_api.py`: `/api/gpu` GET shape, POST 403 from another
  origin, 400 for bad bodies, saved to settings; with a fake helper runner, a preset writes the
  right request and the result shows in GET. Fan loop with a fake NVAPI: heat override, auto on
  clean stop, auto after three failures.
- System `tests/system/test_dashboard.py`: the card renders in every mode; a preset click shows
  the applied values; manual change shows "Custom"; the GPU Tweak II warning disables Apply;
  no-NVIDIA state.
Not yet covered: real `nvidia-smi` and NVAPI writes (CI runners have no NVIDIA GPU); checked by
hand on the Office PC at switch-over.
- 2026-11-30 (F20, step 2 built in the same PR, since the drafts queue anyway and rule 8
  says to fold): **fans.** `gpu_fans.py` wraps the three NVAPI fan calls and runs `FanLoop`
  in the server: every second it applies `fan_target` (floor 30 %, curve, heat override at
  80 °C until below 75 °C, 100 % with no temperature) for the saved request's fan setting,
  writes `fan_heartbeat.json` while fans are manual, and puts them on driver auto when it
  stops, after three failures in a row (then retries every 30 s), when GPU Tweak II is
  running, and once at start (an earlier server may have been killed mid-curve). The setup
  also registers "PC Monitor GPU watchdog" (every minute, `gpu_helper.py watchdog`): fans
  manual and heartbeat older than 15 s, so driver auto. The card offers Driver auto, Quiet
  curve (Silent's), Cool curve (Performance's) and Fixed speed (30 to 100 %), and shows each
  fan's level and rpm and "GPU hot" during the override. A 4-point curve editor is left for
  later (the API already accepts any valid curve). Whether NVAPI fan writes work from the
  non-elevated server is checked at switch-over; if not, the card shows the NVAPI error and
  fans stay on driver auto.
  Tests: `tests/integration/test_fan_loop.py` (curve and heartbeat, auto written once then only
  when needed, floor, no temperature, auto on stop, auto after three failures, watchdog rules
  and the helper's watchdog), system `test_gpu_presets_and_manual_controls` (fan choices) and
  `test_gpu_card_shows_fan_state_and_heat_override`. Not yet covered: real NVAPI writes.

*Changes 2026-11-30 (F20, PCM-LAYOUT-013):* the GPU controls card loads every 5 s, apart from
the 1 s update, so it re-runs the card layout itself after it renders. Tested by
`test_a_card_that_grows_between_updates_never_overlaps_the_next` (system).

*Changes 2026-11-30 (F20, CodeRabbit review of PR #11):* the helper checks for GPU Tweak II
itself before writing (it also runs at logon); a change whose helper cannot start restores the
previous saved choice; saves are serialized with their own staging files; a disabled helper task
or a failed GPU Tweak II check locks the controls with a message; both tasks run `pythonw -I`,
setup refuses a Python folder that non-administrators can change, and the apply task queues a
second start instead of dropping it; a failed `/api/gpu` read is shown and logged; preset focus
survives refreshes; an edit made while a change is sent is kept. Tests: integration
`test_gpu_api.py` (helper conflict, null/broken request, failed start, disabled task, failed
check, overlapping saves), unit setup-script checks, system read failure, focus, edit kept,
check-failed and disabled-task messages. Not yet covered in CI: the ACL check (Windows only,
run by hand on the Office PC) and Task Scheduler queueing.

*Changes 2026-11-30 (F20, CodeRabbit follow-ups on PR #11):* task states come from one listing
of every task (`schtasks /Query /FO CSV /NH`); a task is absent only when a listing that worked
lacks it, and a failed listing blocks changes in both the server and the helper (PCM-READ-006,
PCM-GPU-008). The server and the helper share a file lock (`gpu_request.lock`, opened read-only
so either side can open it whoever created it): the server holds it while it publishes, starts
the task and rolls back a failed start; the helper reads the request only under it (PCM-GPU-009,
-010). Saved requests are **latest wins**: the request file is what the person wants now, and
with the apply task queued every save is followed by a run that reads it afterwards, so the
newest choice is applied last and older ones in between may be skipped (correction to
PCM-GPU-004). Tests: integration `test_a_listing_that_fails_blocks_changes`,
`test_the_helper_refuses_when_it_cannot_list_tasks`,
`test_a_running_helper_never_reads_a_choice_whose_start_failed`; unit
`test_task_states_reads_the_full_listing` and the two request-lock tests. Not yet covered: the
lock against the Office PC's real `ProgramData` permissions.

*Changes 2026-11-30 (F20, PCM-GPU-011, PCM-GPU-006 follow-up):* the admin-only check moved to
`gpu_acl.ps1`. Setup gives anything under the Python folder owned by someone else to
Administrators, changing only the owner and logging each change. It then refuses unless every
item (folder, `pythonw.exe`, standard library, DLLs, site-packages) is writable only by
administrators, and refuses links. Both tasks run `pythonw -I -B`. Tests: Windows-only
`tests/system/test_gpu_windows.py` (ACL tree cases on throwaway folders; Queue against a
throwaway scheduled task, with an IgnoreNew control). Not yet covered: person-owned cache files
created by other elevated Python runs after setup.

*Changes 2026-11-30 (F20, PCM-READ-007, PCM-GPU-012):* a task listing with no tasks in it counts
as failed. The fan loop reads the saved request under the request lock too; while a change is
being started it keeps its last setting. Tests: unit empty-listing cases; integration
`test_an_empty_listing_blocks_changes_in_the_server_and_the_helper` and
`test_the_fans_never_follow_a_choice_whose_start_failed`.

*Changes 2026-11-30 (F20, PCM-GPU-011 correction):* setup no longer changes owners in the Python
folder. The helper's Python runs `-I -S -B -X pycache_prefix=<Program Files\PC Monitor\pycache>`,
so it never reads `__pycache__` folders or site-packages; the admin-only check skips those and
refuses anything else a non-administrator owns or can write. Tests: unit planted-cache and
helper-start checks (any OS); Windows CI person-owned file refused, cache folders and
site-packages skipped, Queue test including a start after the runs ended.

*Changes 2026-11-30 (F20, PCM-GPU-013):* setup refuses a virtual environment or `._pth` file,
checks the installation, copies the interpreter and standard library to
`Program Files\PC Monitor\python` (admin-only, owned by Administrators), checks the copy and
runs both tasks from it. Tests: unit order check; Windows CI venv refusal and a real copy of
the CI Python that loads the helper with nothing outside the copy on `sys.path`.

*Changes 2026-11-30 (F20, PCM-GPU-015):* setup recreates the cache folder empty, gives the whole
`Program Files\PC Monitor` folder (helper files, Python copy, cache folder) to Administrators
with admin-only write, and checks all of it before registering the tasks. Windows CI test:
`test_setup_protects_what_it_wrote_and_empties_the_cache_folder`.

## F23. Readings kept on disk through power cuts (added 2026-11-30)

**Why.** The PC has been losing power suddenly (9 times on 2026-11-29, most likely the power
supply tripping). PC Monitor kept its readings only in memory, so every reset wiped the data
from just before it, which is the data that would show the cause. The shutdown investigation
also found that PC Monitor could not read the UPS for part of the day without saying so
anywhere, and that a problem still in progress (a stopped pump, a high temperature) was only
written to the Events list once it ended, so one that was still going when the power died was
never saved. Asked for (via the project coordinator, 2026-11-30): persist readings
continuously so they survive a hard power cut, reload recent history at start so the charts
aren't empty, mark a gap when the previous run did not end cleanly, log UPS read failures,
and save events as soon as they start.

**Readings log.** `server.py` writes one JSON line per sampler pass (every 1 s) to
`readings/readings-YYYY-MM-DD.jsonl` in the app folder (local date, so a day's file matches
the person's day). Each line is written, flushed and `os.fsync`ed before the next pass, so at
most the line being written when power drops is lost; a torn last line is skipped on read.
The file stays open between writes (one `open` per day, not per line) to keep writes cheap.
A line holds, with short keys and rounded values:
`t` (Unix time), `cpu_t` / `gpu_t` / `board_t` (live °C), `cpu_pct`, `cpu_mhz`, `gpu_pct`,
`gpu_w`, `gpu_mhz`, `fans` (`{name: rpm}`), `ups` (`{"in_v", "out_v", "load", "w",
"on_bat", "rt"}` or null) and `ups_err` (why there is no UPS reading, or null). About
300 bytes a line, roughly 25 MB a day.
- **Rotation and retention.** A new file starts when the local date changes. Files whose date
  is more than `READINGS_KEEP_DAYS` (7) days old are deleted at start and at each rotation.
  Only names matching `readings-YYYY-MM-DD.jsonl` are ever deleted.
- **Failures never stop sampling.** A failed open, write or fsync is logged once through
  `log_failure("readings log", …)` and retried on the next pass.
- **Run markers.** Lines with an `ev` field mark the run: `{"ev": "start", "t", "pid"}` when
  the server starts, `{"ev": "stop", "t"}` on a clean exit (Ctrl+C, `atexit`, SIGTERM /
  SIGBREAK). At start, if the last line in the newest file is not a `stop`, the previous run
  ended without a clean shutdown, and a `{"ev": "gap", "from": last t, "to": now,
  "rebooted": bool}` line is written. Once the F7 check confirms a Kernel-Power 41 event, a
  `{"ev": "power_loss", "t": now, "last": last t}` line follows. (Under `pythonw`, a normal
  Windows shutdown also ends the server without a `stop`, so `gap` alone means "ended
  uncleanly"; `power_loss` is the confirmed case.)

**History reload.** At start, before the sampler runs, the readings from the last
`HISTORY_SECONDS` are loaded into `history` as `(t, gpu_t, cpu_t, board_t)`, thinned to the
saved temperature interval, so `/api/history` and the charts show the time before a restart
at once. The page already breaks its lines where samples are further apart than a few
intervals, so the time the PC was off shows as a gap, not a straight line across it.

**Last readings for F7.** The hard shut-off check now takes the newer of `last_sample.json`
and the last sample line in the readings log, since the log is fsynced and the black-box
file is not.

**UPS read failures (F9).** `ups_loop` now records why it has no reading in
`ups_state["err"]` and logs it once per change to debug.log: `hidapi not installed`,
`no CyberPower UPS found on USB` (previously a silent 30 s wait), or the read error. When
readings come back it logs `ups reading again` and clears `err`. The snapshot's
`power.ups_err` and the readings line's `ups_err` carry it, and a reading more than 10 s old
with no error is reported as `no UPS reading for N s`. "No UPS" and "could not read the UPS"
stay apart (ledger family `read-status`).

**Events saved as they start (F4).** Whenever the set of active issues changes (one starts
or one clears), `server.py` rewrites `active_issues.json` (written to a temp file, fsynced,
then swapped in). At start it reads that file before the sampler runs. Each issue left in it
was still open when the previous run ended, and is closed into the Events list (power issues
into `power_log.jsonl`, the rest into `event_log.jsonl`) with its end set to the last saved
reading's time and a note on why it ended: "interrupted by power loss" when the F7 check
finds a Kernel-Power 41 event, "interrupted by a Windows restart" when the PC rebooted
without one, and "interrupted when the monitor stopped" otherwise. The file is then cleared.

Tests:
- Unit `tests/unit/test_readings_log.py`: one line per write with flush and fsync each time;
  file named by local date; rotation at midnight; retention deletes only old matching names;
  load skips a torn last line and bad lines, spans two days, filters by time; last record;
  start/stop/gap markers (no file, clean stop, unclean end, rebooted flag); a failing folder
  is logged once and never raises; the row builder carries every field; history reload
  thins to the interval and keeps the window; UPS step: hidapi missing, no device, read
  error, recovery (each logged once); active issues saved on start and on clear, and closed
  with the right reason at start (power loss, restart, monitor stopped); F7 takes the newer
  last reading.
- Integration `tests/integration/test_readings_persist.py`: the real `server.py` in a temp
  folder writes readings lines every second; killed and started again, `/api/history`
  answers with the earlier readings straight away, and the log holds a `gap` line.
- System `tests/system/test_history_reload.py`: a server started on a folder seeded with an
  hour of readings shows them on the temperature chart as soon as the page goes live.
Not yet covered: a real power cut (fsync's guarantee is the operating system's), and the
Kernel-Power 41 query itself (F7, injected in tests).
- 2026-11-30 (F23, PR #10 review): **every step durable.** A failed save of the open issues
  is retried each pass until it works. The swap is written through to disk on Windows
  (`MoveFileExW` with `MOVEFILE_WRITE_THROUGH`). At start, the previous run's open issues go to
  `active_issues.json.pending` and stay there until each closure is written, so a second
  power cut during recovery can't lose them. `stop` is written and the log closed under one
  lock. A gap that couldn't be written is logged, not reported. `begin_run` runs before the
  shut-off check (`start_persistence`), so the gap starts at the previous run's last record.
  Retention counts calendar days (today minus 7), not 7 x 24 h. The Kernel-Power query
  reports a failed query as unknown, never as "no power loss". The UPS reading and its
  reason come from one copy of the UPS state. Tests: the PR #10 review tests in
  `tests/unit/test_readings_log.py` (ledger PCM-DATA-003, PCM-READ-003/004, PCM-ISO-012).
  Not yet covered: the write-through rename under a real power cut.

*Changes 2026-12-01 (F20 follow-up, PCM-GPU-017, PCM-GPU-018, PCM-GPU-019), from the first look at
the card on the Office PC:*
- **Power slider starts at the card's current limit.** With no saved choice, the Power limit
  slider shows `now.power_limit` (what nvidia-smi reports), not the card's default. A saved
  choice still sets it. Test: `test_power_slider_starts_at_the_cards_current_limit` (system).
- **No fan write unless needed, and a plain reason when one fails.** NVAPI fan writes need
  administrator rights (status -137, `NVAPI_INVALID_USER_PRIVILEGE`); reads do not. The fan loop
  no longer writes "driver auto" on its first pass when every cooler already reads auto, so the
  non-elevated server makes no fan write until a fan setting is chosen. A -137 failure reads
  "needs administrator rights". The card's fan line wraps instead of being cut off. Tests:
  `test_fans_already_on_auto_are_left_alone`, `test_fans_left_manual_are_put_back_on_auto`
  (integration), `test_a_privilege_failure_says_administrator` (unit),
  `test_the_fan_line_shows_the_whole_message` (system).
- **Known gap, next step:** manual fan settings still fail from the non-elevated server. The
  fix is to run the fan loop inside the elevated helper; until then a preset with a fan curve
  sets power and clocks, and the card says fan changes need administrator rights.
- **"I replaced the power supply".** The shut-off warning has a button that saves
  `psu_replaced_at` (settings.json, a Unix time no later than now). Hard shut-offs that ended
  before it no longer count toward the 30-day warning. Tests:
  `test_performance_warning_ignores_shut_offs_before_the_power_supply_change` (unit),
  `test_settings_accept_only_a_past_power_supply_change` (unit),
  `test_the_power_supply_button_saves_the_change` (system).

## F21. UPS anomaly alerts (added 2026-11-30)

**Why.** The PC keeps losing power suddenly (9 times on 2026-11-29, again at 5:33 AM on
2026-11-30 with the video card capped at 180 W). The owner had just replaced the UPS
batteries and asked (2026-11-30): "anyway to monitor the apc for surges or other
anomolies?" (the UPS on USB is a CyberPower CP1500PFCLCD). PC Monitor read only mains and
output volts, load, runtime and on-battery, every 2 s, so a switch to battery shorter than
that, a battery that sags, AVR boosting or a failed self-test left no trace.

**What the UPS reports.** Read from this unit's own HID report descriptor (2026-11-30, read
only), on top of the F9 reports:

| Report | Usage | Meaning | Example |
|---|---|---|---|
| `0x09` | PowerSummary ConfigVoltage | battery nominal, 0.1 V | 240 = 24.0 V |
| `0x0a` | PowerSummary Voltage | battery voltage, 0.1 V | 273 = 27.3 V |
| `0x0b` | PresentStatus bits | 0 AC present, 1 charging, 2 discharging, 3 below capacity limit, 4 fully charged, 5 time limit expired | 17 |
| `0x14` | Output Test | self-test result: 1 passed, 2 warning, 3 error, 4 aborted, 5 running, 6 never run | 6 |
| `0x17` | Output Boost, Overload bits | bit 0 AVR boost on, bit 1 overload | 0 |
| `0x1d` | Output ApparentPower | VA | 222 |

The unit reports no Buck (trim), input frequency or "replace battery" flag, and keeps no event
history that can be read over USB (CyberPower's PowerPanel software keeps its own).
`ups_read` adds `battery_v`, `battery_nominal_v`, `charging`, `fully_charged`, `boost`,
`overload`, `test` (the code) and `va` to `ups_state`. A report that fails to parse leaves its
fields `None`; it never stops the F9 fields being read.

**Short switches to battery.** Between full readings (every 2 s), `ups_loop` reads only the
status report every 0.25 s (`UPS_STATUS_EVERY`). When "AC present" goes off, the time and the
last mains voltage are noted; when it comes back, a transfer `{start, end, secs, input_v}` is
queued in `ups_transfers`. The sampler drains the queue into the permanent power log
(`log_power`): "UPS switched to battery for 0.8 s (mains was 96 V)". A switch still open is
covered by the existing `power_battery` issue.

**Issues** (`ups_issues(found, ups)`, power issues, so they are kept in `power_log.jsonl`):

| Id | When | Severity | Message |
|---|---|---|---|
| `power_volts` | mains outside ±10 % of nominal (108–132 V at 120 V) | warn | "Mains voltage low: 104 V (normal 108–132 V)" / "high" |
| `power_volts` | within 4 V of a transfer limit (as before) | error | as before |
| `power_boost` | AVR boost on | warn | "UPS is boosting low mains voltage (AVR)" |
| `power_overload` | overload bit set | error | "UPS reports an overload" |
| `power_battery_v` | on mains, fully charged, battery below 1.08 × nominal (25.9 V at 24 V), held 60 s | warn | "UPS battery voltage low for a charged battery: 25.1 V; the battery may be failing" |
| `power_selftest` | test result 2 / 3 | warn / error | "UPS self-test finished with a warning" / "UPS self-test failed; the battery may need replacing" |

This changes F4/F9's `power_volts`: it used to warn only within 4 V of a transfer limit; that
case is now an error, and the wider ±10 % band is the warning.

**Power card (F10).** Under the UPS stats, a line shows "Battery 27.3 V · self-test: never
run" (or the result), and "AVR boost on" when it is.

Tests:
- Unit `tests/unit/test_ups_alerts.py`: `parse_ups_extras` on this unit's real report bytes
  (above) and on short or bad reports; every `ups_issues` row at its edges (107/108, 132/133,
  104/103 at 120 V nominal; boost; overload; battery 25.8/25.9 V charged, and low but charging
  gives nothing; test codes 1 to 6); the transfer watcher on a status sequence (on, off, off,
  on) gives one transfer with its length and the mains voltage before it, and a sequence with
  no drop gives none; the sampler step drains transfers into `power_log` once.
- Integration `tests/integration/test_ups_alerts_loop.py`: `ups_loop` on a fake HID device
  whose status drops for 0.5 s between full readings records the transfer, and the extra
  fields reach `ups_state`.
- System `tests/system/test_dashboard.py::test_power_card_shows_ups_battery_and_self_test`:
  with a UPS snapshot injected, the Power card shows the battery voltage, self-test result and
  "AVR boost on".
Not yet covered: a real mains sag on this UPS (can't be produced safely); whether this unit
sends status changes faster than 0.25 s polling sees them.

- 2026-11-30 (F14/F15, owner rule): **CI no longer starts by itself.** Owner: "keep releasing
  but no longer use github action minutes for CI. just do your own checks and then release.
  Muther will be setting you up with a local runner for CI." `.github/workflows/ci.yml` now has
  only `workflow_dispatch`; the `pull_request` and `push` triggers are kept in a comment above
  `on:` to restore once Muther's local runner exists. Until then, the full suite
  (`python -m pytest tests`, plus `ruff check --select E9,F`, `ci/check_page_js.py`) runs
  locally before each merge, and the PR says what ran. Tests:
  `tests/unit/test_check_docs.py::test_ci_never_starts_by_itself`; the parked trigger list is
  still checked by `test_ci_reruns_on_title_edit_and_ready_for_review`.

- 2026-11-30 (F18): **all three temperature cards start at the same moment.** The person:
  "not all card buffers are staying the same", with a screenshot taken a few minutes after the
  app restarted: the GPU line started first, the CPU line about 13 s later, and the
  Motherboard line started at about 82 °F and jumped to about 100 °F a minute later. Cause
  (ledger PCM-READ-008): the GPU reading comes from nvidia-smi straight away, but the
  CPU and the board's own "System" sensor come from LibreHardwareMonitor, which answers a few
  seconds after the server starts (longer after a reboot). Until then the CPU series was empty
  and the Motherboard series was filled from the Windows ACPI thermal zone, a different and
  often frozen sensor, so its line stepped when the real sensor arrived. Design:
  - The server doesn't add rows to the temperature history until LibreHardwareMonitor has
    answered once, or 30 s after start (`LHM_WAIT`) if it never does. So all three series
    start in the same row.
  - Once the board's own sensor has been seen, the Motherboard temperature never falls back
    to the ACPI zone: while LibreHardwareMonitor is down it shows as a gap, not as readings
    from another sensor. Before the board sensor is seen (a PC without it), ACPI is used as
    before. Issue detection still checks whichever motherboard reading there is.
  - History lost on a restart is a separate matter, handled by the readings log (PR #10).
  Tests: unit `test_motherboard_reading_never_mixes_sensors`,
  `test_history_waits_for_librehardwaremonitor`; integration
  `test_history_rows_start_with_every_sensor` (LibreHardwareMonitor answers 3 s late).
- 2026-11-30 (F18, CodeRabbit review of PR #12): the sampler takes one copy of
  LibreHardwareMonitor's state per pass, so a row can't mix readings from before and after it
  answers (PCM-READ-009). Test: `test_history_row_uses_one_view_of_librehardwaremonitor`;
  `test_history_rows_start_with_every_sensor` now runs isolated, with a fake ACPI zone and
  deadlines instead of sleeps (PCM-ISO-015).

- 2026-11-30 (F21, PR #16 review): a failed UPS read drops any open switch to battery
  (`UpsTransferWatch.reset`) instead of counting the gap as battery time; full readings feed the
  same watcher as the status poll; when mains returns after a full reading taken on battery,
  `input_v` is cleared until the next reading (`input_v_on_mains`); the transfer clock is
  `server._now` so tests run on a fake clock; the Power card colours a weak charged battery with
  the same rule as `power_battery_v`. Tests: the new cases in `tests/unit/test_ups_alerts.py`,
  `tests/integration/test_ups_alerts_loop.py` and
  `test_power_card_colours_a_weak_charged_battery` (ledger PCM-POWER-002 to 005, PCM-ISO-016,
  PCM-CICHECK-007).

*Changes 2026-12-01 (F20, CodeRabbit on PR #14):* the fan loop marks the fans "auto" only after
writing it; the shut-off warning works without card limits; the power supply button keeps
keyboard focus across refreshes and only confirms a save the server accepted; the fan message is
checked in the crowded layout too. Tests: `test_fans_left_manual_are_restored_after_reads_recover`,
`test_the_power_supply_warning_without_card_limits`,
`test_the_power_supply_button_keeps_focus_and_reports_a_failed_save`,
`test_the_fan_message_fits_a_crowded_layout`.

*Changes 2026-12-01 (settings save, CodeRabbit follow-ups on PR #14):* a settings save that
fails leaves the running settings and `settings.json` as they were: the file is written to
`settings.json.tmp`, flushed, then swapped in with the same written-through replace as the
active-issues file; the power supply time is capped at the server clock. When the power supply
button gets no answer at all, the page says it could not confirm the change instead of saying the
warning stays. Tests: `test_a_settings_save_that_fails_changes_nothing`,
`test_a_settings_write_that_fails_midway_keeps_the_old_file`,
`test_a_power_supply_time_is_never_stored_in_the_future`,
`test_the_power_supply_button_says_so_when_the_answer_is_lost`.

- 2026-11-30 (F14/F15, owner rule 16 amended): **CI runs by itself again, on Muther's runner.**
  Muther (MU-TH-UR) registered `muther-pc-monitor-linux` (labels `self-hosted, linux, mother`;
  offline until a PC Monitor job waits, then her places plan starts it). `ci.yml` gets back the
  `pull_request` (opened, synchronize, reopened, edited, ready_for_review) and `push` to main
  triggers parked by the previous note, and keeps `workflow_dispatch`. Design:
  - `changes`, `docs`, `lint` and `ci-passed` use the fleet's local-first `runs-on` (AlienInterface
    `docs/ACTIONS_RULES.md` rule 1, copied byte for byte from newellnarco/Alice): `vars.RUNNER`
    if set, else `ubuntu-latest` only with `vars.HOSTED_OK == 'true'`, else
    `["self-hosted","linux","mother"]`; a fork's PR always goes to `ubuntu-latest`, never the PC.
  - The Windows `tests` job: Muther can't give PC Monitor a Windows runner yet ("needs the runner
    broker, slice C2"). It runs when started by hand or with `HOSTED_OK` (on `windows-latest`),
    or on `vars.WINDOWS_RUNNER` (a JSON label list) once that is set, not for a fork's PR.
    Otherwise it is skipped, and `ci-passed` accepts that skip only under the same condition
    and logs "Windows tests not run automatically: run them locally before release (owner rule
    16)". A docs-only change still skips `lint` and `tests`.
  - `lint` on the self-hosted runner: the golden image is Ubuntu 24.04 with `python3`,
    `python3-venv` and `git`, but no Node. `setup-python` 3.14 goes into the runner's own tool
    cache (Muther keeps one per repo); if it fails, the job warns and uses the image's
    `python3` in a venv. `setup-node` 22 (same pin as Alice) provides npm for ESLint. `lint`
    also runs `tests/unit/test_check_docs.py` (`--noconftest`; needs only git and Python), so
    the CI guards below run on every automatic run even while the Windows job is skipped.
  Tests (`tests/unit/test_check_docs.py`): `test_ci_never_starts_by_itself_on_github_minutes`
  evaluates every job's `if:` and `runs-on:` for same-repo PRs and pushes with `RUNNER` and
  `WINDOWS_RUNNER` set or unset and fails if any job would run on a GitHub-hosted runner
  (replaces `test_ci_never_starts_by_itself`); `test_hosted_minutes_guard_fails_on_the_old_hosted_workflow`;
  `test_ci_fork_prs_never_reach_the_owners_pc`; `test_hosted_ok_or_a_manual_start_may_use_github_runners`;
  `test_ci_passed_skips_windows_tests_only_when_they_were_off` and `test_ci_passed_script` (runs
  the step's own Python). Ledger PCM-CI-002.
  Not yet covered: a run on a self-hosted Windows runner (none exists yet); `setup-python` on
  Muther's runner is checked only by this PR's own CI run.
## F24. Motherboard RGB lighting (added 2026-11-30)
The person asked (2026-11-30): "are you able to control the rgb or rainbow runner on the
motherboard?", said yes to building it, and chose "Install OpenRGB 1.1" on the decision card
(over talking to the chip directly).

What is on the PC (checked 2026-11-30):
- Board MSI MPG B560I GAMING EDGE WIFI (MS-7D19). Its Mystic Light chip is a USB HID device,
  1462:7D19. OpenRGB 1.1 (`release_1.1`, `MSIMotherboard185Controller.cpp`) lists 0x7D19 with
  zones JRGB1 (12 V, 1 LED) and JRAINBOW1 (5 V ARGB, resizable 0 to 200, starts at 0).
- OpenRGB 1.1 installed with winget (`OpenRGB.OpenRGB` 1.1.0, MSI installer). It runs as the
  Windows service "OpenRGB" (LocalSystem, automatic start) and its SDK server listens on
  127.0.0.1:6742. It also registered the RTX 3090 Ti FE logo light.
- MSI Center (Store app 2.0.76) is installed but its services are Disabled and not running.
  If it runs, it and OpenRGB fight over the lights.
- Read through the SDK (protocol 4) on the PC: 23 modes. Direct (per-LED, no brightness),
  Static and 13 others take a color; 9 (Rainbow wave, Color ring, ...) use their own colors.
  Brightness 0 to 10 and speed 0 to 2 where the mode has them.

### Design
- **`rgb_control.py`**: a small client for OpenRGB's SDK protocol (TCP, header `ORGB`, device
  index, packet id, size). It asks for protocol version 4 and parses controller data in that
  layout. `RgbService` owns it; calls are serialized by a lock and every socket call has a
  2 s timeout, so a stuck OpenRGB never holds up the server.
- **Never saves to the board.** `SAVEMODE` (1102) is not in `ALLOWED_PACKETS` and `send`
  refuses anything outside that set. Every change is temporary; a reboot or power cut returns
  the lights to the board's own setting (Rainbow wave today).
- **Page choice is kept by PC Monitor**: `rgb_choice.json` in the app folder holds the last
  applied choice. The server applies it again when OpenRGB becomes reachable after being
  unreachable (checked every 30 s), so the lights come back after a reboot.
- **API.** `GET /api/rgb`: `{available, error, name, modes:[{name,color,speed,brightness}],
  zones:[{name,leds,resizable,min,max}], mode, choice}`. `POST /api/rgb` (same Origin check
  as `/api/settings`, 20 kB body cap): `{mode, color:"#rrggbb", brightness 0-100,
  speed 0-100, zone_sizes:{zone:n}, off:bool}`, all optional. Unknown keys, wrong types and
  booleans in number fields get 400 (PCM-INPUT-002 family). OpenRGB unreachable gets 503.
- **Brightness** maps onto the mode's own brightness range when it has one; otherwise
  (Direct) the color is scaled. The card starts at 50 %. A long ARGB strip on full white is
  the biggest draw on the 5 V rail, and the PC has been losing power.
- **Off** is Direct (or Static) with every LED black.
- **Counting the ARGB LEDs.** The person has the AIO pump cover and 3 fans chained on
  JRAINBOW1 and doesn't know the LED count (2026-11-30). "Count LEDs" on the card sends
  `{test_leds: n}`: the server sizes JRAINBOW1 to its maximum and lights only the first n
  LEDs white at half brightness. The person raises n until every LED on the chain is lit and
  clicks "Use this count", which saves `zone_sizes`. `test_leds` is applied but never saved.
  Too high a count is harmless (the extra data goes nowhere); too low leaves the end dark.
- Tests point the server at another SDK port with `PC_MONITOR_OPENRGB_PORT`.
- *Change 2026-11-30:* the connect itself times out after 0.5 s (`CONNECT_TIMEOUT`); reads
  keep 2 s. Windows waits about 2 s before refusing a closed port, which made the lighting
  read slow enough to time out on a busy PC (ledger PCM-READ-010).
- **Card "Lighting"**: effect list (from what the board reports), color picker with a few
  swatches, brightness and speed sliders (shown only when the effect has them), an Off
  button, and "ARGB LEDs on JRAINBOW1" (number, 0 to 200). It shows "OpenRGB isn't running"
  instead of controls when the SDK server can't be reached. Changes apply when a control is
  released, not on every slider step.

### Tests
- Unit `tests/unit/test_rgb_control.py`: controller-data parsing (round trip through the
  packer), color helpers, validation (unknown keys, booleans, ranges, unknown modes, a fixed
  zone can't be resized), the plan for Direct/Static/Rainbow/Off, and that `send` refuses
  SAVEMODE and every id outside `ALLOWED_PACKETS`.
- Integration `tests/integration/test_rgb_api.py`: a fake OpenRGB SDK server on a free port.
  `/api/rgb` reads it; POST sends the expected packets in order and never 1102; bad input
  is 400 and sends nothing; other Origins are 403; OpenRGB down gives 200
  `available:false` on GET within the timeout and 503 on POST; the saved choice is applied
  again when the fake server comes back.
- System `tests/system/test_dashboard.py`: the Lighting card renders in both modes (the
  every-card test); with OpenRGB absent it shows the not-running message and no script error.

### Not yet covered
- The real board's response to writes. CI has no Mystic Light chip; the first live check on
  the PC is by hand and recorded here.
- The GPU logo light (OpenRGB sees it; not on the card yet).

*Changes 2026-12-01 (F8 internet speed test and the network card):* the four network tiles
(Down now, Up now, Max down, Max up) show their numbers at 22 px instead of 26 px, so four
digits ("2500", a 2.5 Gb link at full speed) fit a 300 px card; the other cards keep 26 px.
`PC_MONITOR_SPEEDTEST=0` keeps the speed test loop from starting; every test that starts
`server.py` sets it, so no test depends on how fast the internet line is or when a test
finishes. Tests: `test_network_tiles_fit_four_digit_speeds` (system, fixed values through a
route), `test_the_speed_test_stays_off_when_the_tests_turn_it_off` and
`test_every_test_server_runs_without_the_live_speed_test` (unit).

### F1 change (2026-12-01): the client closes first (PCM-PAGE-012)
On the Office PC, a filter on local traffic sometimes drops the last part of a reply when the
server closes the connection right after sending it (reproduced with plain Python, no PC
Monitor code: 13 to 25 of 40 fetches of a 300 KB reply lost their last 0.1 to 1 KB). The page or
its saved history then never finishes loading. After each reply the server now waits up to
`Handler.CLOSE_WAIT` (2 s) for the client to close the connection, then closes it as before.
Browsers and `http.client` close as soon as they have the whole body, so nothing waits in
practice; a client that never closes only holds its own request thread for 2 s.

Tests: integration `test_the_server_waits_for_the_client_to_close_after_a_reply` (the server
must not close a connection whose client is still open) and
`test_a_client_that_never_closes_frees_the_server_thread`.

### F24 change (2026-12-01): only allowed color modes, and every change is read back (PCM-READ-011)
On the Office PC the board reports Static with flags "brightness, per-LED" but color mode
"random", which those flags don't allow. OpenRGB 1.1 silently drops an UPDATEMODE whose color
mode its flags don't allow, and `plan` copied the reported color mode, so every Static change was
dropped while `/api/rgb` answered 200 and saved the choice (the person saw the lights stay as
they were). Now:
- `fit_color_mode` keeps the reported color mode when the flags allow it, otherwise takes the
  first allowed of per-LED, mode specific, random, none. `plan` and the count aid use it.
- OpenRGB answers no write packet, so after the writes the service reads the board back on the
  same connection (OpenRGB handles one client's packets in order) and `check_applied` compares
  the zone sizes, active mode and LED colors with what was sent. A mismatch is
  `NotAppliedError`: the reply is 502 with what didn't take ("OpenRGB did not switch to
  Static ...") and the choice is not saved. The page already shows the error as a toast.
- `tests/rgb_fake.py` now behaves like OpenRGB 1.1 here: it applies UPDATEMODE only for an
  allowed color mode, keeps the colors it is sent, can drop chosen write packets, and
  `board(static_color_mode=COLOR_MODE_RANDOM)` reports Static as the real board does.

Tests: unit `test_color_mode_is_one_the_modes_flags_allow`,
`test_every_planned_mode_fits_its_flags_on_the_real_board` (family guard over every mode),
`test_static_on_the_real_board_sends_its_color`, `test_check_applied_spots_a_dropped_change`;
integration `test_static_reaches_the_real_board_whose_static_reports_random` and
`test_a_change_the_board_does_not_take_is_an_error_and_not_saved` (dropped mode, colors or
resize).

*Changes 2026-12-01 (F24, PR #19 review):* the read-back also compares the mode's brightness,
speed, direction, color mode and mode colors with what was sent, so a dropped change to the
mode the board is already on is caught too. The fake drops an UPDATEMODE whose speed is outside
the mode's range, and its default speeds sit inside their ranges as on the real board. Tests:
integration `test_a_dropped_change_to_the_current_mode_is_an_error_and_not_saved`,
`test_fake_drops_a_mode_whose_speed_is_out_of_its_range`; unit
`test_fixture_speeds_sit_inside_their_ranges_like_the_real_report`.

## F25. PC Monitor only reads the hardware (added 2026-12-01)
Owner, 2026-12-01: "kill settings you changed the gpu, pump or cpu or other fans. and let asus
gpu tweak and the bios do it." Then: "stop and remove any changes you made to fans pump, cpu
and lighting and just keep the fan display like it was and get rid of lighting and gpu
controls." This replaces F20 (GPU controls) and F24 (motherboard lighting). Those sections stay
above as history (this file is append-only), but neither feature exists any more.

- **Removed:**
  - the GPU controls card and the Lighting card;
  - `GET`/`POST /api/gpu`, `POST /api/gpu/setup`, `GET`/`POST /api/rgb`, which now answer
    404 and 403;
  - the server's in-process GPU fan loop;
  - `gpu_control.py`, `gpu_fans.py`, `gpu_helper.py`, `gpu_service.py`, `gpu_setup.ps1`,
    `gpu_acl.ps1` and `rgb_control.py`, with their tests;
  - `gpuctl` from the card list. A saved layout or hidden list naming it is dropped on load.
- **Kept unchanged:**
  - the Fans card (rows, F21 colors, the note about headers reading 0 RPM);
  - the Video card;
  - GPU readings from `nvidia-smi`, which only reads;
  - LibreHardwareMonitor readings;
  - the `psu_replaced_at` setting. It is unused now, but kept so saved settings stay valid.
- **Who controls what:** ASUS GPU Tweak II controls the GPU (power, clocks, fans). The BIOS
  controls the CPU fan, the pump and the system fans. The board's own lighting settings
  control the lights.
- **On the Office PC:**
  - The scheduled tasks "PC Monitor GPU" and "PC Monitor GPU watchdog" were turned off on
    2026-12-01 and are deleted when this is deployed.
  - The admin-only helper folder `%ProgramFiles%\PC Monitor` and the files in
    `%ProgramData%\PC Monitor` are deleted too.
  - The saved choices `rgb_choice.json` and the GPU request are removed.
  - OpenRGB is uninstalled by the lighting thread.
- **Board fan control** was designed (a draft F25 on a local branch) and dropped before it was
  pushed, by the same decision.

Tests:
- unit `tests/unit/test_read_only.py`: no source file changes GPU limits, clocks or fans,
  writes an LHM control, talks to OpenRGB, registers or runs a scheduled task, or asks for
  elevation; the removed modules are gone;
- integration `test_the_removed_hardware_control_routes_are_gone`;
- system `test_the_page_has_no_hardware_controls`; `test_every_card_has_exactly_one_resize_grip`
  is kept (PCM-LAYOUT-016).

Not yet covered: PCM-LAYOUT-013 (a card that grows on its own timer must re-run the layout)
was tested only through the GPU controls card, so that test went with it. No card grows on
its own timer now; if one does again, it needs its own test.

### F5 change (2026-12-01): each GPU fan's own percent (PCM-READ-012)
- **What:** `_lhm_walk` also reads LHM's Control sensors (duty cycle, read only). Each GPU fan
  row on the Fans card takes its percent from the control with the same hardware and name
  (`GPU Fan 1`, `GPU Fan 2`). nvidia-smi's `fan.speed` is the first fan's only, so it is used
  just for a card with a single fan row and no LHM control. A second fan with no control shows
  no percent rather than the first fan's.
- **Why:** the owner saw 71 % for both GPU fans while GPU Tweak showed 71 % and 58 %.
- **Tests:** unit tests in `tests/unit/test_server_logic.py` (walk collects controls; per-fan
  percents; no copying to a second fan; single-fan fallback).
- **Not yet covered:** a sampler-level test that the Fans list uses `gpu_fan_pcts`.

### F3/F10 change (2026-12-01): missing and per-device readings (PCM-READ-013)
- **What:** GPU fans are always listed on the Fans card, even at 0 RPM; the video card's Fan
  tile turns red, with each GPU fan's RPM in its tip, when one GPU fan is stopped while another spins; unknown VRAM and mains voltage show "–"; the status line says
  "readings stopped · last <time>" (red) when the snapshot is more than 10 s old; LHM values in
  °F are converted to °C on read; the server's GPU match is the page's (`nvidia|geforce`);
  `vram_issue` ignores an `[N/A]` reading instead of crashing the sampler.
- **Why:** findings of the isolated reading-accuracy review the owner asked for.
- **Tests:** 3 unit tests in `tests/unit/test_server_logic.py`, 3 page tests in
  `tests/system/test_dashboard.py` (listed in ledger PCM-READ-013).
- **Not yet covered:** the plausible findings listed in PCM-READ-013, which need the PC.

### F3/F17/F18 change (2026-12-01): readings matched against the PC (PCM-READ-014)
- **Motherboard series:** it is only the board's own sensor, read through LibreHardwareMonitor.
  The ACPI thermal zone is never charted or logged as the board temperature, even before
  LHM answers. It is still checked for the high-temperature alert. This replaces F18's "no
  board sensor: ACPI as before". A PC without LHM shows no board line.
- **CPU usage:** `% Processor Utility` (what Task Manager shows), capped at 100, with the mean
  of psutil's cores as the fallback. The per-core bars are unchanged.
- **Per-program memory:** the private working set (Task Manager's Memory column), added up per
  exe, with the working set as the fallback.
- **Latency:** the median of 3 connects.
- **Link speed:** a link that reads 4294 Mb/s (psutil's 32-bit cap) is shown as "up, over 4 Gb".
- **GPU hot spot and memory junction tiles:** red over 212 °F, where their event starts.
- **Tests:** listed in ledger PCM-READ-014.

### F3 change (2026-12-01): network totals leave out virtual adapters (PCM-READ-015)
- "Down now" / "Up now" add only adapters that are up and not virtual. VM and WSL traffic
  crosses a Hyper-V vEthernet adapter and then the physical one, so adding both counted it twice.
- Virtual adapters come from Windows (`Get-NetAdapter -IncludeHidden | Where-Object Virtual`,
  read only), asked at start and every 5 minutes. Names starting "vEthernet" or "vSwitch" count
  as virtual if Windows can't be asked.
- Each adapter row in `/api/now` `net.ifaces` gets `virtual`. The Network card shows
  "· virtual" on those rows, with a tooltip saying they aren't in the totals.
- **Tests:** `test_vm_traffic_is_not_counted_twice`, `test_down_adapters_are_not_counted_and_sort_last`,
  `test_virtual_adapters_come_from_windows_and_failures_say_none` (unit),
  `test_virtual_adapter_is_labelled_on_the_network_card` (system).

### Real-window tests change (2026-12-01): drags start from the middle of the window (PCM-ISO-020)
- Resize drags in `tests/system/test_app_window.py` scroll the handle to the middle of the
  window and check nothing covers it first. New guard:
  `test_real_window_resize_corners_are_reachable_at_the_bottom`.

## F26. Snap grid layout, font size and light/dark themes (added 2026-12-01)
The full design is in [docs/design/grid-layout-themes.md](design/grid-layout-themes.md). In short:
cards sit on one grid (columns 96 px + 6 px gap, rows 13 px + 6 px gap), so every gap is 6 px and
sizes snap to the same values; the automatic layout keeps a fixed column plan and card heights only
grow during a session, so cards stop jumping; new settings `font_scale` (70 to 130 %, A− / A+ in the
header) and `theme` (dark or light, toggle in the header) save at once.

### F11 change (2026-12-01): grid instead of masonry (PCM-LAYOUT-018)
The 300 px column packing, 10 px snapping and 8 px gap of F11 are replaced by the F26 grid. The
smallest temperature card is 241 px (13 rows) instead of 240 px. Saved layouts keep their format
and are snapped to the grid when loaded.
