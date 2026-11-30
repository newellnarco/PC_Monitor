# PC Monitor

A live, single-window hardware and health dashboard for a Windows PC. PC Monitor puts the things you normally check in five different tools (Event Viewer, your UPS software, fan control, a speed test site and a GPU overlay) on one dark-themed screen that refreshes every second.

![PC Monitor dashboard](Social.png)

## Features

The dashboard is made of panels. Each panel shows a one-line status with a colored dot (green means healthy) above the detail.

### Events
- Shows whether any critical or warning events are active right now.
- Lists the most recent critical and warning entries from the Windows event logs, with source (for example **Power**), message and time. The **show** drop-down in the card's title picks how many (1 to 20, default 5); the choice is remembered.

### Power (UPS)
- AC or battery state, with the UPS model and battery charge (for example a CyberPower CP1500PFCLCD at 100%).
- Mains input voltage, UPS output voltage, current load in watts and estimated runtime in minutes.
- Load as a percentage of the UPS capacity, and when the UPS switches to battery.
- UPS battery voltage and last self-test result, and alerts in Events for mains sags and surges, AVR boost, overload, a weak battery, a failed self-test, and every switch to battery, even one under a second (saved to the permanent power log).

### Fans
- Every fan the system reports, labelled by where it is plugged in (motherboard or video card), with RPM and duty percentage.
- Flags stopped fans, and notes motherboard headers that read 0 RPM (nothing connected, or no speed signal).

### Network
- Internet reachability with round-trip latency.
- Current download and upload rates in Mb/s, plus the maximum measured by a speed test. A **Test now** button runs one on demand, and a failed test is retried.
- Every network adapter with its link speed or status (Ethernet, virtual switches, Bluetooth and so on).

### CPU
- Processor model, total usage, current clock speed and package temperature.
- A per-core usage bar chart, with core and thread count and base clock.

### Video card
- GPU model, usage, core temperature, clock and power draw.
- Hot-spot and memory temperatures, fan RPM and fan duty.
- VRAM used out of total, with a usage bar.

### Memory
- Total RAM, with used and free in GB and a usage bar (turns amber at 75% and red at 90%).
- A live list of the processes using the most RAM, refreshed every 2 seconds. Processes with the same name are added together (for example **chrome.exe × 13**), like Task Manager's grouped view, and sized by working set.
- The **top** drop-down in the card's title picks how many to list (1 to 20, default 5); the choice is remembered.

### Motherboard
- Board maker, model and version, BIOS vendor, version and date, system maker and model, and case type (for example Desktop), read once from Windows (WMI) when the monitor starts.
- The board serial number is masked (only its last four characters show) until you press **Show**; it is masked again on every reload. Windows doesn't report the board's form factor (ATX, Micro-ATX, Mini-ITX), so the card shows the case type instead.

### Temperature history
- A rolling one-hour chart of GPU, CPU package and motherboard temperatures, with the current value of each above the chart.
- A shaded band marks temperatures above the recommended limit (over 176 °F).
- A 14-3-3 stochastic oscillator of CPU load (fast %K, slow %K and slow %D, on 15-second bars) is drawn on the right-hand 0 to 100% scale, with 80% and 20% guide lines, to show load trends at a glance.
- The sample count and history length are shown, and the sampling interval can be changed from the drop-down (default 1 s).

### Window and layout
- Runs as a frameless desktop window with its own menu bar (**Edit**, **Save**, minimize, maximize, close). Minimizing hides it to a system-tray icon; left-click the icon to bring it back.
- **Edit** mode lets you drag a card by its title to move it, drag its corner to resize it, hide cards you don't need, and change the temperature reading interval. **Reset layout** goes back to the automatic column layout. **Save** stores the layout and the window's size and position.
- The same dashboard also works in an ordinary browser at <http://127.0.0.1:8765>, without the window controls.
- Temperatures are shown in °F.
- After an unexpected power loss, reset or freeze, it records a "hard shut off" entry with the last readings taken before the PC went down.

## How it works

PC Monitor has two parts:

| File | What it does |
| --- | --- |
| `server.py` | Background sensor server. Samples every second, keeps one hour of temperature history in memory, and serves the dashboard and a small JSON API on `127.0.0.1:8765`. |
| `index.html` | The dashboard page (plain HTML, CSS and JavaScript, no build step). |
| `app.py` | The desktop window (pywebview) and tray icon. Starts `server.py` if it isn't already running. |

Because the server is a separate process, closing the window does not lose the temperature history.

Where each reading comes from:

| Reading | Source |
| --- | --- |
| CPU usage and per-core load | `psutil` |
| RAM in use and top processes by memory | `psutil` |
| CPU clock speed | Windows performance counters |
| CPU temperature, motherboard temperature, fan RPM | [LibreHardwareMonitor](https://github.com/LibreHardwareMonitor/LibreHardwareMonitor) web server on port 8085 (optional) |
| GPU temperature, usage, clock, power, fans, VRAM | `nvidia-smi` |
| UPS mains/output voltage, load, runtime | CyberPower UPS read directly over USB HID (`hidapi`), falling back to Windows battery info |
| Internet reachability and latency | TCP probe to 1.1.1.1 and 8.8.8.8 every 2 s |
| Speed test | `speed.cloudflare.com`, at startup, every 2 hours and on demand |
| Motherboard, BIOS, system and case details | WMI (`Win32_BaseBoard`, `Win32_BIOS`, `Win32_ComputerSystem`, `Win32_SystemEnclosure`) via PowerShell, once at startup |
| Events | Windows System event log (critical, error and warning, last 14 days) via PowerShell `Get-WinEvent` |

## Screenshots

| Screen | File |
| --- | --- |
| Main dashboard | [`Social.png`](Social.png) |

<!-- More screens worth capturing into docs/screenshots/:
     - edit-mode.png     (the dashboard in Edit mode, with the edit bar showing)
     - on-battery.png    (Power panel while running on UPS battery)
     - active-event.png  (Events panel with an active warning)
     - tray.png          (the tray icon and its menu) -->

## Requirements

- Windows 10 or 11.
- Python 3 (developed on Python 3.14).
- Python packages: `psutil`, `pywebview`, `pystray`, `pillow`, `hidapi`.
- For GPU readings: an NVIDIA card with its driver installed (provides `nvidia-smi`).
- For CPU temperature and fan RPM: LibreHardwareMonitor running with its web server enabled on port 8085. It needs administrator rights. Windows itself exposes neither reading.
- Optional: a CyberPower UPS connected by USB, for mains voltage and load.

## Installation

```powershell
git clone https://github.com/newellnarco/PC_Monitor.git
cd PC_Monitor
pip install --user psutil pywebview pystray pillow hidapi
```

Optional, for CPU temperature and fan speeds:

1. Install LibreHardwareMonitor (for example `winget install LibreHardwareMonitor.LibreHardwareMonitor`).
2. Run it as administrator and turn on **Options > Remote Web Server** (port 8085).
3. To have it start with Windows, create an elevated scheduled task for it at log-on.

## Usage

Start the desktop window:

```powershell
pythonw app.py
```

This starts the sensor server in the background if it isn't running, then opens the dashboard. You can also run the server on its own and use a browser:

```powershell
python server.py
# then open http://127.0.0.1:8765
```

To keep collecting history from log-on, add a shortcut to `pythonw server.py` (working folder set to this repo) in your Windows Startup folder.

On the dashboard:

1. A green dot at the top of a card means that area is healthy.
2. In **Network**, press **Test now** to run a speed test.
3. In **Memory** and **Events**, use the drop-down in the card's title to choose how many processes or events to list.
4. In **Temperature — last hour**, choose how often temperatures are read from the **read every** drop-down (1 to 60 s). Other readings stay at 1 s.
5. Press **Edit** to move, resize or hide cards, then **Save**.

## Configuration

Settings are stored in `settings.json` in the app folder. It is created and updated by the dashboard's **Save** button, so you rarely need to edit it by hand.

| Key | Meaning |
| --- | --- |
| `interval` | Seconds between temperature readings: 1, 2, 5, 10, 30 or 60. |
| `hidden` | Cards to hide: any of `issues`, `power`, `net`, `cpu`, `gpu`, `mem`, `fans`, `mobo`, `temps`. |
| `top_procs` | Processes listed on the Memory card, 1 to 20 (default 5). |
| `events_shown` | Past events listed on the Events card, 1 to 20 (default 5). |
| `window` | Saved window position and size (`x`, `y`, `width`, `height`). |
| `layout` | Card positions and sizes after you move them in Edit mode, or `null` for the automatic layout. |

Other settings live in the code:

- `temp_targets` in `settings.json` sets each temperature's target and limit in °F (defaults GPU 167/176, CPU 158/176, motherboard 113/131); the page colors and the Events warnings use them. `fan_ranges` sets the expected pump and CPU fan RPM.
- `HOST`, `PORT` (`127.0.0.1:8765`) in `server.py` and `app.py`.
- `LHM_URL` in `server.py` points at LibreHardwareMonitor.
- To use your own app icon, put an `icon.png` (or `.jpg`/`.webp`) in the folder. `icon.ico` is generated from it at start-up.

Files the app writes while running (not tracked in git): `settings.json`, `last_sample.json`, `event_log.jsonl` (cleared warnings) and `power_log.jsonl` (permanent record of power problems).

## API

The server only listens on `127.0.0.1`.

| Method | Path | Returns |
| --- | --- | --- |
| GET | `/api/now` | The latest readings as JSON. |
| GET | `/api/history` | Up to one hour of GPU, CPU and motherboard temperatures. |
| GET | `/api/settings` | Current settings, allowed intervals and the longest list length (`list_max`). |
| POST | `/api/settings` | Saves settings (only accepted from the dashboard's own origin). |
| POST | `/api/speedtest` | Starts a speed test. |

## License

Released under the [MIT License](LICENSE).
