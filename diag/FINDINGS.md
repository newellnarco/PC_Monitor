# Outage findings, Office PC, 2026-11-29 → 2026-12-01 (from the local MU-TH-UR session)

Read-only collection on 2026-12-01 18:37Z. Files in this folder: `outage_events.csv`, `boots.csv`,
`tasks_services.csv` (Task Scheduler 100/102/129/200/201 and SCM 7036/7045 in the 15 min before each
unclean stop), `updates_drivers.csv`, `system.json`, `readings_before_stops.csv` (PC Monitor 1 s readings,
120 s before each stop), `power_log.jsonl`, `last_sample.json`, `dumps.csv` (empty: no minidumps, no
LiveKernelReports). User names are replaced with `<user>`.

## Unclean stops (EventLog 6008 "previous shutdown at", converted to UTC)
26 in 3 days. Every Kernel-Power 41 has BugcheckCode 0, no power-button timestamp (except one owner press
2026-11-30 16:57Z), no sleep in progress. **No BugCheck 1001, no WHEA-Logger, no Kernel-Thermal, no TDR.**
- 11-29: 00:10, 10:59, 18:05, 18:18, 18:35, 20:54, 20:55, 23:34
- 11-30: 00:57, 13:03, 13:04, 13:32, 14:19, 14:44, 16:49, 17:11, 17:18, 17:21, 17:28 (13:03-13:04, 14:19, 14:44, 16:49-17:28 = owner cable / PSU-swap work)
- 12-01: 01:04:43, 08:14:53, 15:22:00, 15:38:27, 15:40:15, 15:45:56, 15:55:59
(Older history: 32 Kernel-Power 41 in 60 days incl. 2 on 10-04, 7 on 11-17, 3 on 11-26 — before PC Monitor, LHM/PawnIO and NVIDIA 621.40 existed.)

## What the sensors say right before
| stop (UTC) | last reading | CPU | GPU | UPS out | mains |
|---|---|---|---|---|---|
| 12-01 01:04:43 | 01:04:42 | 63 C, 34 % | 98 W | 313 W (2-min max 391) | 118 V, on battery: no |
| 12-01 08:14:53 | 08:14:57* | 65 C, 81 % | 21 W | 278 W (2-min max 727) | 119 V, no |
| 12-01 15:38:27 | 15:38:31* | 51 C, 25 % | 21 W | 181 W (2-min max 376) | 119 V, no |
| 12-01 15:40:15 | 15:39:26 | 60 C, 53 % | 93 W | 288 W | 118 V, no |
(* 6008's time comes from the RTC; PC Monitor's clock runs ~4 s ahead of it.) Other stops: PC Monitor was not running.
No heat, no load spike at 1 s resolution, mains steady, the UPS never switched to battery (it did carry one
real 9 s mains loss at 11-30 19:42Z without the PC stopping).

## Strongest single fact
**12-01 15:22:00Z: the PC lost power at the Windows login screen.** After the 08:15Z reboot nobody logged
on until 15:23:32Z (first Winlogon 7001), so MU-TH-UR, PC Monitor, Ollama, WSL runners and logon tasks were
not running. Load on the PC was near idle. That rules out the owner's projects as the trigger.

## Tasks / services (rule in or out)
- Nothing recurring fires just before the stops. Most frequent in the windows: MAX3-RunnerKeeper (every 5 min),
  Windows Flighting, Github Repo Sync, DXGIAdapterCache, GoogleUpdater, Norton updates — all ordinary.
- `\ColdRead watcher` launched at 15:22:38Z, i.e. at the boot *after* the 15:22:00 stop (boot trigger), not before it.
- `\TSF cold read` was registered 12-01 00:18Z (after 25 of the stops).
- Changes made today by the local session (times UTC): 16:54 `\TSF cold read`, `\reef-auto-update`, `\ColdRead watcher`
  deleted (by the owner's account, before the session's search); 16:59 MAX3 tasks removed (MAX3-App,
  MAX3-Backend-Session-Watchdog, MAX3-RunnerKeeper, MAX3-WSL-Keepalive), services MAX3-Backend/Deploy/Wall,
  REEFWeb and MAX3's Windows runner disabled, WSL max-scout + MAX3 runner units disabled; 17:00 REEF Tray Run
  key removed, MU-TH-UR keep-alive for Scout/MAX backend off; 18:2x TSF dashboard startup item removed.
  2026-12-01 01:14–15:35Z MU-TH-UR was held to 1 runner (low-load test); losses continued during it.
  2026-11-29: GPU power limit 300 W for part of the day (and 180 W in another session); losses continued.

## Changes in the window
- NVIDIA driver 621.40 (32.0.16.2140) installed 11-29 18:46Z; MSI app update via Store 11-29 21:20Z; no BIOS change.
- PSU replaced 11-30 ~14:44-16:48Z (Corsair RM1000x → MSI MAG A850GL PCIE5); losses continued after.

## System
MSI MPG B560I GAMING EDGE WIFI (MS-7D19), BIOS AMI 1.90 (2024-07-05); i9-11900K; RTX 3090 Ti; 2×32 GB
TeamGroup UD4-3200 running 3200 MT/s (= XMP on); power plan Balanced. HyperX RAM RGB plug-in and ASUS GPU Tweak
start at logon. Norton 360 intercepts TLS (unrelated to power, but breaks Docker builds).

## Assessment
Instant power cut with no bugcheck, no WHEA and no thermal event, at low and high load, at the login screen,
with steady mains and a new PSU → board-level power delivery or platform reset, not software.
Suggested order: (1) PC straight into a wall outlet for a day (rules the UPS output in/out); (2) BIOS optimized
defaults, XMP off, Intel default PL1/PL2/Tau, MSI "CPU Lite Load"/Enhanced Turbo off; (3) inspect/replace the
ITX board (VRM) — 11900K on B560I is at the board's limit. PC Monitor could log 0.25 s UPS output watts and
the board's VRM/SoC temperature if LHM exposes them, to catch the last second before a stop.
