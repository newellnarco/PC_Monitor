# PC Monitor

A live, single-window hardware and health dashboard for a Windows PC. PC Monitor puts the things you normally check in five different tools (Event Viewer, your UPS software, fan control, a speed test site and a GPU overlay) on one dark-themed screen that refreshes every second.

![PC Monitor dashboard](Social.png)

## Features

The dashboard is made of panels. Each panel shows a one-line status with a colored dot (green means healthy) above the detail.

### Events
- Shows whether any critical or warning events are active right now.
- Lists the last 15 critical and warning entries from the Windows event logs, with source (for example **Power**), message and time.

### Power (UPS)
- AC or battery state, with the UPS model and battery charge (for example a CyberPower CP1500PFCLCD at 100%).
- Mains input voltage, UPS output voltage, current load in watts and estimated runtime in minutes.
- Load as a percentage of the UPS capacity, and when the UPS switches to battery.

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

### Temperature history
- A rolling one-hour chart of GPU, CPU package and motherboard temperatures, with the current value of each above the chart.
- A shaded band marks temperatures above the recommended limit (over 176 °F).
- A 14-3-3 stochastic oscillator of CPU load (fast %K, slow %K and slow %D, on 15-second bars) is drawn on the right-hand 0 to 100% scale, with 80% and 20% guide lines, to show load trends at a glance.
- The sample count and history length are shown, and the sampling interval can be changed from the drop-down (default 1 s).

### Window and layout
- The title bar names the machine being monitored (for example **PC Monitor · Office**) and shows when the data was last updated.
- An **Edit** mode for changing the dashboard.
- Temperatures are shown in °F.

## Screenshots

| Screen | File |
| --- | --- |
| Main dashboard | [`Social.png`](Social.png) |

<!-- TODO: add more screenshots under docs/screenshots/ and list them here, for example:
     - docs/screenshots/edit-mode.png      (the dashboard in Edit mode)
     - docs/screenshots/on-battery.png     (Power panel while running on UPS battery)
     - docs/screenshots/active-event.png   (Events panel with an active warning)
     - docs/screenshots/settings.png       (any settings or configuration screen) -->

## Requirements

- Windows 10 or 11.
- Optional: a USB-connected UPS to fill the Power panel.
- Optional: a supported NVIDIA graphics card for the Video card panel.

<!-- TODO: confirm the OS versions, runtime (for example .NET version) and any drivers or
     services the app depends on, and whether it needs to run as administrator to read sensors. -->

## Installation

> **TODO:** the source code is not in this repository yet. Once it is, add the build or install steps here, for example:
>
> ```powershell
> git clone https://github.com/newellnarco/PC_Monitor.git
> cd PC_Monitor
> # build / install command goes here
> ```

## Usage

1. Start PC Monitor. The dashboard opens and begins sampling right away.
2. Watch the status line at the top of each panel. A green dot means everything in that panel is healthy.
3. In **Network**, press **Test now** to run a speed test.
4. In **Temperature — last hour**, choose how often to read sensors from the **read every** drop-down.
5. Press **Edit** in the title bar to change the dashboard.

## Configuration

> **TODO:** document where settings are stored and what can be changed, for example the machine name shown in the title bar, temperature units, the warning threshold (176 °F by default), the sampling interval, and how the UPS is selected.

## License

> **TODO:** choose a license.
