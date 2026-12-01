"""Local PC monitor: samples sensors once a second, keeps one hour of
temperature history, and serves a dashboard at http://127.0.0.1:8765

Sources
  CPU usage / per-core      psutil
  CPU actual clock speed    Windows performance counters (PDH)
  GPU temp/fan/usage/power  nvidia-smi (streaming, 1 s)
  Power / UPS               psutil.sensors_battery
  Network                   psutil + a TCP reachability probe
  Memory / top processes    psutil (every 2 s)
  CPU temp + fan RPM        LibreHardwareMonitor web server (optional,
                            http://127.0.0.1:8085) - Windows exposes neither
                            without a kernel driver.
"""
import atexit
import ctypes
import datetime
import http.client
import json
import logging
import os
import re
import signal
import socket
import subprocess
import threading
import time
import urllib.parse
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import psutil

from instances import gpu_reader_args, stop_orphan_gpu_readers

HOST, PORT = "127.0.0.1", int(os.environ.get("PC_MONITOR_PORT", 8765))
INTERVAL = 1.0
# 8 h: enough for a temperature card as wide as a 4K screen at 6 s per pixel (DESIGN.md F18)
HISTORY_SECONDS = 8 * 3600
LHM_URL = "http://127.0.0.1:8085/data.json"
HERE = os.path.dirname(os.path.abspath(__file__))
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)

# debug.log in the app folder: server events, loop failures and the page's own
# errors/console output (sent to POST /api/log). app.py writes to it too.
log = logging.getLogger("server")
logging.basicConfig(filename=os.path.join(HERE, "debug.log"), encoding="utf-8", level=logging.INFO,
                    format="%(asctime)s %(name)s %(levelname)s %(message)s")
_last_err = {}


def log_failure(where, exc):
    """Log a background loop's exception once, not on every retry."""
    msg = f"{type(exc).__name__}: {exc}"
    if _last_err.get(where) != msg:
        _last_err[where] = msg
        log.warning("%s failed: %s", where, msg)


lock = threading.Lock()
latest = {}
history = deque(maxlen=int(HISTORY_SECONDS / INTERVAL))  # (t, gpu, cpu, zone)
issue_log = deque(maxlen=45)   # warnings/errors that have cleared, newest first (kept on disk)
ISSUE_LOG_FILE = os.path.join(HERE, "event_log.jsonl")
try:
    with open(ISSUE_LOG_FILE, encoding="utf-8") as _f:
        for _line in _f:
            try:
                issue_log.appendleft(json.loads(_line))
            except ValueError:
                pass
except OSError:
    pass

# User preferences, edited from the page (Edit / Save) and kept across restarts
SETTINGS_FILE = os.path.join(HERE, "settings.json")
LAST_FILE = os.path.join(HERE, "last_sample.json")
# One temperature card per sensor (DESIGN.md F18); before 2026-11-30 they were one card, "temps".
TEMP_CARDS = ("temp_gpu", "temp_cpu", "temp_board")
CARD_IDS = ("issues", "power", "net", "cpu", "gpu", "mem", "fans", "mobo") + TEMP_CARDS
CARD_W, CARD_GAP = 300, 8           # card width and gap, as in index.html
INTERVALS = (1, 2, 5, 10, 30, 60)   # seconds between temperature readings
LIST_MAX = 20                       # most rows the Memory / Events lists can show
# Expected RPM per fan kind (F21): [red_below, yellow_below, yellow_above, red_above]
FAN_RANGES = {"pump": [2000, 2600, 4200, 6000], "cpu_fan": [1, 400, 2200, 2800]}
FAN_RPM_MAX = 20000
# Target and limit per temperature series, °F (F22): green <= target, yellow <= limit, red above
TEMP_TARGETS = {"gpu": [167, 176], "cpu": [158, 176], "zone": [113, 131]}
TEMP_F_MIN, TEMP_F_MAX = 32, 250
# F26 (docs/design/grid-layout-themes.md): page font size in percent, and the colour theme
FONT_SCALES = (70, 80, 90, 100, 110, 120, 130)
THEMES = ("dark", "light")
# every setting and its factory value; the tests check theirs match (PCM-ISO-010)
DEFAULT_SETTINGS = {"interval": 1, "hidden": [], "window": None, "layout": None,
                    "top_procs": 5, "events_shown": 5,
                    "fan_ranges": {k: list(v) for k, v in FAN_RANGES.items()},
                    "temp_targets": {k: list(v) for k, v in TEMP_TARGETS.items()},
                    "psu_replaced_at": None, "theme": "dark", "font_scale": 100}
settings = json.loads(json.dumps(DEFAULT_SETTINGS))      # a deep copy


FAN_SWAP_HOLD_S = 5


def fans_look_swapped(fans, ranges=None):
    """F21: the pump reads slow (below its yellow) while the CPU fan reads fast (above its
    yellow): their cables are probably on each other's header. A stopped pump (0 RPM) has its
    own event, so it doesn't count as swapped. Same rule as the Fans card."""
    ranges = ranges or settings["fan_ranges"]
    rpm = {}
    for f in fans:
        low = (f.get("name") or "").lower()
        kind = "pump" if "pump" in low else "cpu_fan" if "cpu fan" in low else None
        if kind and f.get("rpm") is not None:
            rpm.setdefault(kind, f["rpm"])
    pump, cpu = rpm.get("pump"), rpm.get("cpu_fan")
    return (pump is not None and cpu is not None and 0 < pump < ranges["pump"][1]
            and cpu > ranges["cpu_fan"][2])


def add_fan_issues(found, fans):
    """F21: a swap goes to Events too, so it is on record even when nobody is watching."""
    if fans_look_swapped(fans):
        found["fans_swapped"] = ("CPU", "warn", "The pump and CPU fan readings look swapped: "
                                 "check which cable is on the CPU_FAN and PUMP_FAN headers",
                                 FAN_SWAP_HOLD_S)


def _ints_ok(r, n, lo, hi):
    """n ints (no bools) from lo to hi that never go down."""
    return (isinstance(r, list) and len(r) == n
            and all(isinstance(v, int) and not isinstance(v, bool) and lo <= v <= hi for v in r)
            and all(a <= b for a, b in zip(r, r[1:])))


def _split_old_temp_card(new):
    """Settings saved before the temperature graph became three cards name one card, "temps".
    Hidden, it hides all three; its saved place is shared by the three, side by side if it
    was at least three cards wide, otherwise stacked (the page then settles any overlap).
    Settings that already name one of the new cards are left as they are."""
    hidden = new.get("hidden")
    if isinstance(hidden, list) and "temps" in hidden:
        hidden = [c for c in hidden if c != "temps"]
        if not any(c in hidden for c in TEMP_CARDS):
            hidden += TEMP_CARDS
        new = {**new, "hidden": hidden}
    lay = new.get("layout")
    if isinstance(lay, dict) and "temps" in lay:
        old, lay = lay["temps"], {k: v for k, v in lay.items() if k != "temps"}
        if (not any(c in lay for c in TEMP_CARDS) and isinstance(old, dict)
                and all(isinstance(old.get(k), (int, float)) for k in "xyw")):
            x, y, w, h = int(old["x"]), int(old["y"]), int(old["w"]), old.get("h")
            if w >= 3 * CARD_W + 2 * CARD_GAP:
                cw = (w - 2 * CARD_GAP) // 3
                for i, cid in enumerate(TEMP_CARDS):
                    lay[cid] = {"x": x + i * (cw + CARD_GAP), "y": y, "w": cw, "h": h}
            else:
                step = (h if isinstance(h, (int, float)) else 360) + CARD_GAP
                for i, cid in enumerate(TEMP_CARDS):
                    lay[cid] = {"x": x, "y": int(y + i * step), "w": w, "h": h}
        new = {**new, "layout": lay}
    return new


def apply_settings(new):
    """Merge validated values from `new` into settings."""
    new = _split_old_temp_card(new)
    if new.get("interval") in INTERVALS:
        settings["interval"] = new["interval"]
    for key in ("top_procs", "events_shown"):     # rows listed on the Memory / Events cards
        v = new.get(key)
        if isinstance(v, int) and not isinstance(v, bool) and 1 <= v <= LIST_MAX:
            settings[key] = v
    if isinstance(new.get("hidden"), list):
        settings["hidden"] = [c for c in CARD_IDS if c in new["hidden"]]
    if "layout" in new:           # per-card position/size, or None for automatic
        lay, ok = new["layout"], {}
        if isinstance(lay, dict):
            for cid in CARD_IDS:
                r = lay.get(cid)
                if isinstance(r, dict) and all(isinstance(r.get(k), (int, float)) for k in "xyw"):
                    h = r.get("h")
                    ok[cid] = {"x": int(r["x"]), "y": int(r["y"]), "w": int(r["w"]),
                               "h": int(h) if isinstance(h, (int, float)) else None}
        settings["layout"] = ok or None
    fr = new.get("fan_ranges")
    if isinstance(fr, dict):      # each kind on its own; a bad list keeps the previous one
        for kind in FAN_RANGES:
            if _ints_ok(fr.get(kind), 4, 0, FAN_RPM_MAX):
                settings["fan_ranges"][kind] = list(fr[kind])
    tt = new.get("temp_targets")
    if isinstance(tt, dict):      # [target, limit] per series; a bad pair keeps the previous one
        for key in TEMP_TARGETS:
            if _ints_ok(tt.get(key), 2, TEMP_F_MIN, TEMP_F_MAX):
                settings["temp_targets"][key] = list(tt[key])
    psu = new.get("psu_replaced_at")      # when the power supply was replaced (PCM-GPU-019)
    if isinstance(psu, (int, float)) and not isinstance(psu, bool) and 0 < psu <= time.time() + 60:
        settings["psu_replaced_at"] = min(float(psu), time.time())    # never in the future
    if isinstance(new.get("theme"), str) and new["theme"] in THEMES:
        settings["theme"] = new["theme"]
    fs = new.get("font_scale")
    if isinstance(fs, int) and not isinstance(fs, bool) and fs in FONT_SCALES:
        settings["font_scale"] = fs
    win = new.get("window")
    if isinstance(win, dict) and all(isinstance(win.get(k), int) for k in ("x", "y", "width", "height")):
        settings["window"] = {k: win[k] for k in ("x", "y", "width", "height")}


try:
    with open(SETTINGS_FILE, encoding="utf-8") as _f:
        apply_settings(json.load(_f))
except (OSError, ValueError):
    pass


# ---------------------------------------------------------------- PDH counters
class _PdhValue(ctypes.Structure):
    _fields_ = [("CStatus", ctypes.c_ulong), ("value", ctypes.c_double)]


class _PdhItem(ctypes.Structure):
    _fields_ = [("name", ctypes.c_wchar_p), ("value", _PdhValue)]


class Pdh:
    FMT_DOUBLE, NOCAP100, MORE_DATA = 0x200, 0x8000, 0x800007D2

    def __init__(self):
        self.ok = False
        self.counters = {}
        try:
            self.pdh = ctypes.windll.pdh
            self.query = ctypes.c_void_p()
            self.ok = self.pdh.PdhOpenQueryW(None, 0, ctypes.byref(self.query)) == 0
        except Exception:
            pass

    def add(self, key, path):
        if not self.ok:
            return
        h = ctypes.c_void_p()
        if self.pdh.PdhAddEnglishCounterW(self.query, path, 0, ctypes.byref(h)) == 0:
            self.counters[key] = h

    def expand(self, wildcard):
        if not self.ok:
            return []
        size = ctypes.c_ulong(0)
        self.pdh.PdhExpandWildCardPathW(None, wildcard, None, ctypes.byref(size), 0)
        if not size.value:
            return []
        buf = ctypes.create_unicode_buffer(size.value + 2)
        if self.pdh.PdhExpandWildCardPathW(None, wildcard, buf, ctypes.byref(size), 0) != 0:
            return []
        return [p for p in ctypes.wstring_at(buf, size.value).split("\0") if p]

    def collect(self):
        if self.ok:
            self.pdh.PdhCollectQueryData(self.query)

    def array(self, key):
        """[(instance, value)] for a wildcard counter, e.g. \\Process(*)\\Working Set - Private.
        A list, not a dict: processes with the same exe come back under the same name.
        None when the query failed (CodeRabbit PR #24), so the caller can say so."""
        h = self.counters.get(key)
        if h is None:
            return None
        size, count = ctypes.c_ulong(0), ctypes.c_ulong(0)
        rc = self.pdh.PdhGetFormattedCounterArrayW(h, self.FMT_DOUBLE | self.NOCAP100,
                                                   ctypes.byref(size), ctypes.byref(count), None)
        if (rc & 0xFFFFFFFF) != self.MORE_DATA or not size.value:   # PDH_STATUS is signed in ctypes
            return None
        buf = (ctypes.c_byte * size.value)()
        rc = self.pdh.PdhGetFormattedCounterArrayW(h, self.FMT_DOUBLE | self.NOCAP100,
                                                   ctypes.byref(size), ctypes.byref(count), buf)
        if rc != 0:
            return None
        items = ctypes.cast(buf, ctypes.POINTER(_PdhItem))
        return [(items[i].name, items[i].value.value) for i in range(count.value)
                if items[i].value.CStatus in (0, 1)]

    def get(self, key):
        h = self.counters.get(key)
        if h is None:
            return None
        v = _PdhValue()
        rc = self.pdh.PdhGetFormattedCounterValue(
            h, self.FMT_DOUBLE | self.NOCAP100, None, ctypes.byref(v))
        return v.value if rc == 0 and v.CStatus in (0, 1) else None


# ---------------------------------------------------- child processes (F19)
_job = None   # kept open for the life of the process; closing it ends every child


def tie_children_to_server():
    """Put this process in a Windows job object that ends all its children when it
    ends, however it ends (Windows leaves them running otherwise). True on success."""
    global _job
    if os.name != "nt":
        return False
    from ctypes import wintypes

    class IO_COUNTERS(ctypes.Structure):
        _fields_ = [(n, ctypes.c_ulonglong) for n in (
            "ReadOperationCount", "WriteOperationCount", "OtherOperationCount",
            "ReadTransferCount", "WriteTransferCount", "OtherTransferCount")]

    class BASIC_LIMITS(ctypes.Structure):
        _fields_ = [("PerProcessUserTimeLimit", ctypes.c_longlong),
                    ("PerJobUserTimeLimit", ctypes.c_longlong),
                    ("LimitFlags", wintypes.DWORD),
                    ("MinimumWorkingSetSize", ctypes.c_size_t),
                    ("MaximumWorkingSetSize", ctypes.c_size_t),
                    ("ActiveProcessLimit", wintypes.DWORD),
                    ("Affinity", ctypes.c_size_t),
                    ("PriorityClass", wintypes.DWORD),
                    ("SchedulingClass", wintypes.DWORD)]

    class EXTENDED_LIMITS(ctypes.Structure):
        _fields_ = [("BasicLimitInformation", BASIC_LIMITS),
                    ("IoInfo", IO_COUNTERS),
                    ("ProcessMemoryLimit", ctypes.c_size_t),
                    ("JobMemoryLimit", ctypes.c_size_t),
                    ("PeakProcessMemoryUsed", ctypes.c_size_t),
                    ("PeakJobMemoryUsed", ctypes.c_size_t)]

    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.CreateJobObjectW.restype = wintypes.HANDLE
    k32.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
    k32.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int,
                                            ctypes.c_void_p, wintypes.DWORD]
    k32.GetCurrentProcess.restype = wintypes.HANDLE
    k32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    KILL_ON_JOB_CLOSE, EXTENDED_INFO = 0x2000, 9
    job = k32.CreateJobObjectW(None, None)
    if not job:
        log.warning("helper programs may outlive the server: CreateJobObject error %d",
                    ctypes.get_last_error())
        return False
    info = EXTENDED_LIMITS()
    info.BasicLimitInformation.LimitFlags = KILL_ON_JOB_CLOSE
    if not (k32.SetInformationJobObject(job, EXTENDED_INFO, ctypes.byref(info),
                                        ctypes.sizeof(info))
            and k32.AssignProcessToJobObject(job, k32.GetCurrentProcess())):
        log.warning("helper programs may outlive the server: job object error %d",
                    ctypes.get_last_error())
        k32.CloseHandle(job)
        return False
    _job = job
    return True


# ------------------------------------------------------------------ GPU thread
GPU_FIELDS = ("name,temperature.gpu,utilization.gpu,fan.speed,memory.used,"
              "memory.total,power.draw,clocks.current.graphics")
gpu_state = {"data": None, "at": 0.0}


def _num(s):
    try:
        return float(s)
    except ValueError:
        return None


def gpu_loop():
    while True:
        try:
            p = subprocess.Popen(
                ["nvidia-smi", *gpu_reader_args(GPU_FIELDS)],
                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                text=True, creationflags=NO_WINDOW)
            for line in p.stdout:
                f = [x.strip() for x in line.split(",")]
                if len(f) < 8:
                    continue
                gpu_state["data"] = {
                    "name": f[0], "temp": _num(f[1]), "util": _num(f[2]),
                    "fan_pct": _num(f[3]), "mem_used": _num(f[4]),
                    "mem_total": _num(f[5]), "power": _num(f[6]),
                    "clock": _num(f[7])}
                gpu_state["at"] = time.time()
        except FileNotFoundError:
            log.info("nvidia-smi not found: no GPU readings")
            return  # no NVIDIA tooling on this machine
        except Exception as e:
            log_failure("gpu", e)
        time.sleep(3)


# ------------------------------------------------------------- internet thread
net_state = {"online": None, "latency_ms": None, "at": 0.0}


def connect_ms(target):
    t0 = time.perf_counter()
    try:
        socket.create_connection(target, timeout=1.5).close()
    except OSError:
        return None
    return (time.perf_counter() - t0) * 1000


def steady_latency(times):
    """The median of a few connects (PCM-READ-014): one connect timed in this busy process
    jumped between 7 and 130 ms when another thread held the interpreter."""
    ok = sorted(t for t in times if t is not None)
    return round(ok[(len(ok) - 1) // 2], 1) if ok else None


def link_mbps(speed):
    """psutil's link speed tops out at 4294 Mb/s (32 bits of bit/s), so a 10 Gb adapter read
    "4.3 Gb link" (PCM-READ-014). None means "over 4 Gb, exact speed unknown"."""
    return None if speed >= 4294 else speed


VIRTUAL_NIC_PS = ("[Console]::OutputEncoding = [System.Text.Encoding]::UTF8; "
                  "Get-NetAdapter -IncludeHidden | Where-Object Virtual | ForEach-Object Name")
virtual_nics_state = {"names": set()}


def virtual_nics(run=subprocess.run):
    """Names of Windows' virtual adapters (Hyper-V vEthernet, VPN, WAN miniport) and None, or
    None and why Windows couldn't be asked (PCM-READ-015). UTF-8 both ways, so a name with an
    accent matches psutil's (CodeRabbit PR #25)."""
    try:
        out = run(["powershell", "-NoProfile", "-Command", VIRTUAL_NIC_PS],
                  capture_output=True, encoding="utf-8", errors="replace", timeout=20,
                  creationflags=NO_WINDOW)
    except (OSError, subprocess.SubprocessError) as e:
        return None, f"{type(e).__name__}: {e}"
    if out.returncode != 0:
        return None, f"Get-NetAdapter exited {out.returncode}: {(out.stderr or '').strip()[:200]}"
    return {line.strip() for line in (out.stdout or "").splitlines() if line.strip()}, None


def is_virtual_nic(name, virtual):
    """Hyper-V names its host adapters "vEthernet (...)", which also covers the case where
    Windows couldn't be asked."""
    return name in virtual or name.lower().startswith(("vethernet", "vswitch"))


def net_rates(prev_io, io, stats, dt, virtual):
    """Per-adapter rates and the totals shown as "Down now" / "Up now". Traffic of a VM or WSL
    crosses a virtual adapter and then the physical one, so adding both counted it twice
    (PCM-READ-015): the totals add only adapters that are up and not virtual."""
    ifaces, down_total, up_total = [], 0.0, 0.0
    for name, st in stats.items():
        if "loopback" in name.lower():
            continue
        a, b = prev_io.get(name), io.get(name)
        down = max(0, (b.bytes_recv - a.bytes_recv) / dt) if a and b else 0
        up = max(0, (b.bytes_sent - a.bytes_sent) / dt) if a and b else 0
        virt = is_virtual_nic(name, virtual)
        if st.isup and not virt:
            down_total += down
            up_total += up
        ifaces.append({"name": name, "up": st.isup, "speed_mbps": link_mbps(st.speed),
                       "virtual": virt, "down": down, "up_rate": up})
    ifaces.sort(key=lambda i: (not i["up"], i["name"]))
    return ifaces, down_total, up_total


def refresh_virtual_nics(run=subprocess.run):
    """One refresh: keep the last good answer if Windows can't be asked, log the failure once
    and the recovery once (CodeRabbit PR #25)."""
    names, err = virtual_nics(run)
    if names is not None:
        virtual_nics_state["names"] = names
        if virtual_nics_state.get("err"):
            log.info("virtual adapter list: recovered")
            _last_err.pop("virtual adapters", None)   # the next failure is logged again
    else:
        log_failure("virtual adapters", OSError(err))
    virtual_nics_state["err"] = err
    return err


def virtual_nics_loop():
    """Adapters come and go (a VPN connects, Hyper-V starts), so ask again every 5 minutes.
    Started once with the other loops, not by the sampler, which restarts after a crash."""
    while True:
        refresh_virtual_nics()
        time.sleep(300)


def cpu_usage(per_core, utility):
    """CPU use as Task Manager shows it (PCM-READ-014): % Processor Utility, which counts
    turbo; psutil's % Processor Time read about 10 points lower on the i9. Falls back to the
    mean of the cores."""
    if utility is not None:
        return max(0.0, min(100.0, utility))
    return sum(per_core) / len(per_core)


def internet_loop():
    targets = [("1.1.1.1", 443), ("8.8.8.8", 53)]
    while True:
        online, latency = False, None
        for target in targets:
            times = [connect_ms(target) for _ in range(3)]
            if any(t is not None for t in times):
                online, latency = True, steady_latency(times)
                break
        net_state.update(online=online, latency_ms=latency, at=time.time())
        time.sleep(2)


# ------------------------------------------------------- UPS over USB (HID)
# CyberPower units (USB vendor 0x0764) report mains and load figures that
# Windows' battery driver doesn't pass on. Report IDs follow NUT's cps-hid map.
# "err" says why there is no reading (F23): "no UPS" and "could not read it" stay apart.
ups_state = {"at": 0.0}


class UpsNotFound(RuntimeError):
    pass


def _ups_error(msg):
    """Record why the UPS can't be read; log it once per change, never silently."""
    if ups_state.get("err") != msg:
        log.warning("ups: %s", msg)
    ups_state["err"] = msg


def ups_read(hid, dev):
    """Open the UPS if needed and take one reading into ups_state; returns the device."""
    if dev is None:
        info = next((d for d in hid.enumerate(0x0764) if d.get("usage_page") == 0x84), None)
        if info is None:
            raise UpsNotFound()
        dev = hid.device()
        try:
            dev.open_path(info["path"])
        except Exception:
            dev.close()
            raise
    rep = lambda rid, size=8: dev.get_feature_report(rid, size)
    word = lambda r, i=1: r[i] | (r[i + 1] << 8)
    try:
        status = rep(0x0b)[1]
        ups_state.update(
            at=time.time(), input_v=word(rep(0x0f)), output_v=word(rep(0x12)),
            load_pct=rep(0x13)[1], watts=word(rep(0x19)), max_watts=word(rep(0x18)),
            nominal_v=rep(0x0e)[1], low_v=word(rep(0x10), 1), high_v=word(rep(0x10), 3),
            runtime_s=word(rep(0x08), 2), on_mains=bool(status & 1),
            discharging=bool(status & 4), input_v_on_mains=bool(status & 1))
        ups_state.update(parse_ups_extras(rep))
        _ups_note_status(status, ups_state["input_v"])
    except Exception:
        try:
            dev.close()
        except Exception:
            pass
        raise
    return dev


# F21: more of what this unit reports (from its own HID report descriptor)
UPS_STATUS_EVERY = 0.25             # s between status-only reads, to catch short switches
UPS_TEST_TEXT = {1: "passed", 2: "warning", 3: "failed", 4: "aborted", 5: "running",
                 6: "never run"}
ups_transfers = deque(maxlen=50)


def ups_test_text(code):
    return UPS_TEST_TEXT.get(code)


def parse_ups_extras(rep):
    """Battery voltage, status flags, AVR boost / overload, self-test and VA. A report that
    can't be read leaves only its own fields None."""
    def get(rid, fn):
        try:
            return fn(rep(rid))
        except Exception:
            return None

    word = lambda r, i=1: r[i] | (r[i + 1] << 8)
    status = get(0x0b, lambda r: r[1])
    flags = get(0x17, lambda r: r[1])
    return {"battery_v": get(0x0a, lambda r: word(r) / 10),
            "battery_nominal_v": get(0x09, lambda r: word(r) / 10),
            "charging": None if status is None else bool(status & 2),
            "fully_charged": None if status is None else bool(status & 16),
            "boost": None if flags is None else bool(flags & 1),
            "overload": None if flags is None else bool(flags & 2),
            "test": get(0x14, lambda r: r[1]),
            "va": get(0x1d, word)}


class UpsTransferWatch:
    """Turns a stream of status reads into completed switches to battery."""

    def __init__(self):
        self.start, self.before, self.last_v = None, None, None

    def reset(self):
        """The UPS stopped answering: an open switch can't be confirmed, so drop it rather
        than count the communication gap as time on battery."""
        self.start = None

    def feed(self, status, input_v, t):
        on_mains = bool(status & 1)
        if not on_mains and self.start is None:
            self.start, self.before = t, self.last_v
        elif on_mains and self.start is not None:
            tr = {"start": self.start, "end": t, "secs": round(t - self.start, 2),
                  "input_v": self.before}
            self.start = None
            self.last_v = input_v
            return tr
        if on_mains:
            self.last_v = input_v
        return None


_ups_watch = UpsTransferWatch()
_now = time.time                    # the transfer clock; tests replace it


def _ups_note_status(status, input_v):
    """Feed one status observation (from a full or a status-only read) to the watcher."""
    tr = _ups_watch.feed(status, input_v, _now())
    if tr:
        ups_transfers.append(tr)


def _ups_watch_status(dev, seconds, sleep):
    """Read only the status report until the next full reading is due."""
    for _ in range(max(1, round(seconds / UPS_STATUS_EVERY))):
        sleep(UPS_STATUS_EVERY)
        try:
            status = dev.get_feature_report(0x0b, 8)[1]
        except Exception:
            _ups_watch.reset()
            try:
                dev.close()
            except Exception:
                pass
            raise
        on_mains = bool(status & 1)
        if on_mains and ups_state.get("input_v_on_mains") is False:
            # the last full reading was taken on battery; its mains voltage is stale until
            # the next one, so don't judge it (F21 review, PCM-POWER-005)
            ups_state["input_v"] = None
        _ups_note_status(status, ups_state.get("input_v"))
        ups_state["on_mains"], ups_state["discharging"] = on_mains, bool(status & 4)


def drain_ups_transfers():
    while ups_transfers:
        tr = ups_transfers.popleft()
        before = f" (mains was {tr['input_v']} V)" if tr["input_v"] is not None else ""
        log_power("warn", f"UPS switched to battery for {tr['secs']:g} s{before}", tr["start"])


def ups_issues(found, ups):
    """F21: mains sags and surges, AVR boost, overload, a weak battery, a failed self-test."""
    if not ups:
        return
    v, nom = ups.get("input_v"), ups.get("nominal_v")
    if ups.get("on_mains") and v is not None:
        if not ups["low_v"] + 4 <= v <= ups["high_v"] - 4:
            found["power_volts"] = ("Power", "error", f"Mains voltage out of range: {v} V "
                                    f"(UPS switches to battery outside {ups['low_v']}–"
                                    f"{ups['high_v']} V)", 0)
        elif nom and not round(nom * 0.9) <= v <= round(nom * 1.1):
            word = "low" if v < nom else "high"
            found["power_volts"] = ("Power", "warn", f"Mains voltage {word}: {v} V (normal "
                                    f"{round(nom * 0.9)}–{round(nom * 1.1)} V)", 0)
    if ups.get("boost"):
        found["power_boost"] = ("Power", "warn", "UPS is boosting low mains voltage (AVR)", 0)
    if ups.get("overload"):
        found["power_overload"] = ("Power", "error", "UPS reports an overload", 0)
    bv, bnom = ups.get("battery_v"), ups.get("battery_nominal_v")
    if (ups.get("on_mains") and ups.get("fully_charged") and bv is not None and bnom
            and bv < round(bnom * 1.08, 1)):
        found["power_battery_v"] = ("Power", "warn", f"UPS battery voltage low for a charged "
                                    f"battery: {bv:g} V; the battery may be failing", 60)
    if ups.get("test") == 2:
        found["power_selftest"] = ("Power", "warn", "UPS self-test finished with a warning", 0)
    elif ups.get("test") == 3:
        found["power_selftest"] = ("Power", "error", "UPS self-test failed; the battery may "
                                   "need replacing", 0)


def ups_loop(load_hid=None, sleep=time.sleep, passes=None):
    try:
        hid = load_hid() if load_hid else __import__("hid")
    except ImportError:
        _ups_error("hidapi not installed, so the UPS can't be read (pip install hidapi)")
        return
    dev, n = None, 0
    while passes is None or n < passes:
        n += 1
        try:
            dev = ups_read(hid, dev)
            if ups_state.get("err"):
                log.info("ups reading again")
            ups_state["err"] = None
            _ups_watch_status(dev, 2, sleep)
        except UpsNotFound:
            _ups_error("no CyberPower UPS found on USB")
            sleep(30)
        except Exception as e:
            _ups_error(f"read failed: {type(e).__name__}: {e}")
            _ups_watch.reset()
            dev = None
            sleep(10)


def ups_problem(now, state=None):
    """Why the snapshot has no UPS reading, or None when it has a fresh one."""
    state = ups_state if state is None else state
    if now - state["at"] < 10:
        return None
    if state.get("err"):
        return state["err"]
    if state["at"]:
        return f"no UPS reading for {now - state['at']:.0f} s"
    return "no UPS reading yet"


def ups_reading(now, state=None):
    """(reading, reason): from ONE copy of the UPS state, so the two never disagree."""
    snap = dict(ups_state if state is None else state)
    return (snap if now - snap["at"] < 10 else None), ups_problem(now, snap)


# ------------------------------------------------------- internet speed test
# Measures real throughput against Cloudflare's speed-test endpoint: several
# parallel connections for a few seconds each way. Runs at startup, every two
# hours, and on demand from the page.
SPEED_HOST = "speed.cloudflare.com"
SPEED_EVERY = 2 * 3600
SPEED_SECONDS = 6
speed_state = {"running": False, "down": None, "up": None, "at": None,
               "isp": None, "error": None}
speed_now = threading.Event()


def _speed_run(worker, conns):
    total, errors, lock = [0], [], threading.Lock()
    stop = time.time() + SPEED_SECONDS

    def add(nbytes):
        with lock:
            total[0] += nbytes

    def guarded():
        try:
            worker(stop, add)
        except Exception as e:
            errors.append(e)

    t0 = time.time()
    threads = [threading.Thread(target=guarded, daemon=True) for _ in range(conns)]
    for th in threads:
        th.start()
    for th in threads:
        th.join(SPEED_SECONDS + 8)
    if not total[0]:
        raise errors[0] if errors else OSError("no data transferred")
    return total[0] * 8 / (time.time() - t0) / 1e6   # Mb/s


def _speed_down(stop, add):
    c = http.client.HTTPSConnection(SPEED_HOST, timeout=5)
    while time.time() < stop:
        c.request("GET", "/__down?bytes=25000000", headers={"User-Agent": "pc-monitor"})
        r = c.getresponse()
        if r.status != 200:
            raise OSError(f"speed server answered {r.status}")
        while True:
            if time.time() >= stop:
                c.close()
                return
            block = r.read(262144)
            if not block:
                break
            add(len(block))
    c.close()


def _speed_up(stop, add):
    chunk, size = os.urandom(65536), 25_000_000
    while time.time() < stop:
        c = http.client.HTTPSConnection(SPEED_HOST, timeout=5)
        c.putrequest("POST", "/__up")
        c.putheader("Content-Length", str(size))
        c.putheader("Content-Type", "application/octet-stream")
        c.putheader("User-Agent", "pc-monitor")
        c.endheaders()
        sent = 0
        while sent < size and time.time() < stop:
            c.send(chunk)
            sent += len(chunk)
            add(len(chunk))
        if sent >= size:
            c.getresponse().read()
        c.close()


def speed_loop():
    # the tests turn the live speed test off, so a fast line can't change what they see
    # partway through a run (PCM-ISO-018); the page then says "speed test pending"
    if os.environ.get("PC_MONITOR_SPEEDTEST") == "0":
        return
    time.sleep(8)   # let the machine settle after startup
    while True:
        speed_state.update(running=True, error=None)
        try:
            if speed_state["isp"] is None:
                try:
                    c = http.client.HTTPSConnection(SPEED_HOST, timeout=5)
                    c.request("GET", "/meta", headers={"User-Agent": "pc-monitor"})
                    speed_state["isp"] = json.loads(c.getresponse().read()).get("asOrganization")
                    c.close()
                except Exception:
                    pass
            down = _speed_run(_speed_down, 6)
            up = _speed_run(_speed_up, 4)
            speed_state.update(down=round(down, 1), up=round(up, 1), at=round(time.time()))
        except Exception as e:
            speed_state["error"] = str(e)[:120] or type(e).__name__
            log_failure("speed test", e)
        speed_state["running"] = False
        speed_now.clear()
        # two hours (20 min after a failure), or sooner when the page asks
        speed_now.wait(SPEED_EVERY if not speed_state["error"] else 1200)


# ------------------------------------------------- memory + top processes
# Walking every process takes a moment, so it runs on its own thread every 2 s.
# Processes sharing an executable name (browser tabs, svchost...) are added up,
# as Task Manager's grouped view does; the page shows the first N of these.
mem_state = {"procs": [], "at": 0.0}


def private_by_name(pdh_values):
    """Private working set per executable, from \\Process(*)\\Working Set - Private.
    Instances come as "chrome" once per process (or "chrome#1"); they are added up to match
    psutil's names (PCM-READ-014: the full working set counted shared pages once per process
    and read about 1.7 times Task Manager's Memory column)."""
    out = {}
    for inst, v in pdh_values:
        base = inst.split("#")[0]
        if base in ("_Total", "Idle"):
            continue
        out[base.lower()] = out.get(base.lower(), 0) + v
    return out


def proc_bytes(name, rss_sum, private):
    """Task Manager's figure when the counter has it, else psutil's working set."""
    base = name[:-4] if name.lower().endswith(".exe") else name
    v = private.get(base.lower())
    return v if v is not None else rss_sum


def mem_loop():
    pdh = Pdh()
    pdh.add("pws", r"\Process(*)\Working Set - Private")
    pdh.collect()
    while True:
        try:
            groups = {}
            for p in psutil.process_iter(["name", "memory_info"]):
                mi, name = p.info.get("memory_info"), p.info.get("name")
                if not mi or not name or name in ("System Idle Process", "Memory Compression"):
                    continue
                g = groups.setdefault(name, [0, 0])
                g[0] += mi.rss          # full working set: the fallback (see proc_bytes)
                g[1] += 1
            pdh.collect()
            arr = pdh.array("pws")
            if arr is None and pdh.ok:      # say so, and show the working set instead
                log_failure("memory", OSError("private working set query failed; "
                                              "showing the working set"))
            private = private_by_name(arr or [])
            for name, g in groups.items():
                g[0] = proc_bytes(name, g[0], private)
            top = sorted(groups.items(), key=lambda kv: -kv[1][0])[:LIST_MAX]
            mem_state.update(source="private" if arr else "working_set",
                             procs=[{"name": k, "bytes": v[0], "count": v[1]} for k, v in top],
                             at=time.time())
        except Exception as e:
            log_failure("memory", e)
        time.sleep(2)


# ------------------------------------------- LibreHardwareMonitor (if running)
lhm_state = {"ok": False, "cpu_temp": None, "temps": [], "fans": [], "controls": [], "at": 0.0}


def _sensor_slot(node):
    """The number at the end of LHM's SensorId ("/gpu-nvidia/0/control/2" -> 2), or None."""
    m = re.search(r"/(\d+)$", node.get("SensorId", "") or "")
    return int(m.group(1)) if m else None


def _lhm_walk(node, trail, kinds, temps, fans, controls=None):
    """Collect temperatures, fan speeds and (read only) fan duty cycles from LHM's tree."""
    text = node.get("Text", "")
    kind = os.path.basename(node.get("ImageURL", "")).split(".")[0]
    typ = node.get("Type")
    if typ == "Control" and controls is not None:
        m = re.match(r"-?[\d.,]+", node.get("Value", "") or "")
        if m:
            c = {"name": text, "hw": trail[2] if len(trail) > 2 else "",
                 "pct": float(m.group().replace(",", "."))}
            if _sensor_slot(node) is not None:
                c["slot"] = _sensor_slot(node)
            controls.append(c)
    if typ in ("Temperature", "Fan"):
        m = re.match(r"-?[\d.,]+", node.get("Value", "") or "")
        if m:
            val = float(m.group().replace(",", "."))
            if typ == "Temperature" and node.get("Value", "").rstrip().endswith("F"):
                val = (val - 32) * 5 / 9      # LHM set to Fahrenheit; keep °C inside (PCM-READ-013)
            hw = trail[2] if len(trail) > 2 else ""  # root / computer / hardware
            if typ == "Temperature":
                temps.append({"name": text, "hw": hw, "value": val,
                              "cpu": "cpu" in kinds})
            else:
                f = {"name": text, "hw": hw, "rpm": val}
                if _sensor_slot(node) is not None:
                    f["slot"] = _sensor_slot(node)
                fans.append(f)
    for child in node.get("Children", []):
        _lhm_walk(child, trail + [text], kinds | {kind}, temps, fans, controls)


def vram_issue(found, gpu):
    """Video memory almost full. nvidia-smi's [N/A] is None, which crashed every sampler pass
    and froze the readings (PCM-READ-013)."""
    if gpu and gpu["mem_total"] and gpu["mem_used"] is not None \
            and gpu["mem_used"] / gpu["mem_total"] > 0.97:
        found["gpu_vram"] = ("Video card", "warn", "Video memory almost full "
                             f"({gpu['mem_used'] / 1024:.1f} of {gpu['mem_total'] / 1024:.1f} GB)", 10)


def is_gpu_hw(hw):
    """The same match the page uses for NVIDIA fans (PCM-READ-013)."""
    return bool(re.search(r"nvidia|geforce", hw or "", re.I))


def gpu_fan_pcts(rows, controls, smi_pct):
    """Each GPU fan row's duty cycle (PCM-READ-012). LHM reports one control per GPU fan,
    named like its fan ("GPU Fan 2"); nvidia-smi's fan.speed is only the first fan's, so it
    is used only when the card has a single fan row and LHM gave no control."""
    by_name = {(c["hw"], c["name"]): c["pct"] for c in controls}
    by_slot = {(c["hw"], c["slot"]): c["pct"] for c in controls if c.get("slot") is not None}
    for f in rows:
        f["pct"] = by_name.get((f["hw"], f["name"]))
        if f["pct"] is None and f.get("slot") is not None:   # LHM can name a control apart
            f["pct"] = by_slot.get((f["hw"], f["slot"]))     # from its fan (CodeRabbit PR #23)
    if len(rows) == 1 and rows[0]["pct"] is None:
        rows[0]["pct"] = smi_pct
    return rows


def lhm_loop():
    # LHM truncates its response when the client sends "Connection: close"
    # (urllib's default), so hold one keep-alive connection instead.
    url = urllib.parse.urlsplit(LHM_URL)
    conn = None
    while True:
        try:
            if conn is None:
                conn = http.client.HTTPConnection(url.hostname, url.port, timeout=2)
            conn.request("GET", url.path, headers={"Connection": "keep-alive"})
            tree = json.loads(conn.getresponse().read())
            temps, fans, controls = [], [], []
            _lhm_walk(tree, [], set(), temps, fans, controls)
            cpu = [t for t in temps if t["cpu"]]
            pick = None
            for pat in ("package", "tctl", "core max", "core average"):
                pick = next((t for t in cpu if pat in t["name"].lower()), None)
                if pick:
                    break
            cpu_temp = pick["value"] if pick else (
                max(t["value"] for t in cpu) if cpu else None)
            lhm_state.update(ok=True, cpu_temp=cpu_temp, temps=temps, fans=fans,
                             controls=controls, at=time.time())
            time.sleep(1)
        except Exception as e:
            log_failure("LibreHardwareMonitor", e)
            if conn is not None:
                conn.close()
                conn = None
            lhm_state.update(ok=False, cpu_temp=None, temps=[], fans=[])
            time.sleep(5)


# ------------------------------------------ Windows event log (hardware faults)
EVENT_PS = r"""
$e = Get-WinEvent -FilterHashtable @{LogName='System';Level=1,2,3;StartTime=(Get-Date).AddDays(-14)} -ErrorAction SilentlyContinue |
  Where-Object { $_.ProviderName -match 'WHEA|nvlddmkm|^Display$|Kernel-Power|Kernel-Processor-Power|Kernel-Thermal|^ACPI$|SystemErrorReporting' } |
  Select-Object -First 45 @{n='t';e={([DateTimeOffset]$_.TimeCreated).ToUnixTimeSeconds()}}, @{n='src';e={$_.ProviderName}}, Id,
    @{n='level';e={$_.Level}}, @{n='msg';e={(($_.Message -split "`n")[0]).Trim()}}
ConvertTo-Json -Compress -InputObject @($e)
"""
events_state = {"items": []}


def _event_cat(src, msg):
    s = src.lower()
    if "nvlddmkm" in s or s == "display":
        return "Video card"
    if "whea" in s:
        return "CPU" if "processor" in msg.lower() else "Motherboard"
    if "processor-power" in s or "thermal" in s:
        return "CPU"
    if "kernel-power" in s:
        return "Power"
    if s == "acpi":
        return "Motherboard"
    return "System"


def events_loop():
    while True:
        try:
            out = subprocess.run(
                ["powershell", "-NoProfile", "-NonInteractive", "-Command", EVENT_PS],
                capture_output=True, text=True, timeout=40, creationflags=NO_WINDOW)
            rows = json.loads(out.stdout or "[]") or []
            events_state["items"] = [
                {"t": r["t"], "cat": _event_cat(r["src"], r.get("msg") or ""),
                 "sev": "error" if r["level"] <= 2 else "warn",
                 "msg": f'{(r.get("msg") or r["src"])[:160]} (event {r["Id"]})'}
                for r in rows if isinstance(r, dict)]
        except Exception as e:
            log_failure("event log", e)
        time.sleep(60)


# ---------------------------------------- permanent power / shut-off record
POWER_LOG_FILE = os.path.join(HERE, "power_log.jsonl")
power_log = deque(maxlen=200)      # newest first
try:
    with open(POWER_LOG_FILE, encoding="utf-8") as _f:
        for _line in _f:
            try:
                power_log.appendleft(json.loads(_line))
            except ValueError:
                pass
except OSError:
    pass


def log_power(sev, msg, t=None):
    """Record a power event; kept on disk so it survives reboots and crashes."""
    entry = {"id": "power_log", "cat": "Power", "sev": sev, "msg": msg,
             "end": round(t or time.time()), "last": True}
    power_log.appendleft(entry)
    try:
        with open(POWER_LOG_FILE, "a", encoding="utf-8") as f:
            f.write(json.dumps(entry) + chr(10))
    except OSError:
        pass


# ----------------------------------- readings log: survives power cuts (F23)
READINGS_DIR = os.path.join(HERE, "readings")
READINGS_KEEP_DAYS = 7
_READINGS_NAME = re.compile(r"^readings-(\d{4}-\d{2}-\d{2})\.jsonl$")
readings = None                    # the running server's ReadingsLog (set in __main__)


class ReadingsLog:
    """Append-only per-day JSON-lines file. Every line is flushed and fsynced before
    write() returns, so a power cut loses at most the line being written."""

    def __init__(self, folder, keep_days=READINGS_KEEP_DAYS, fsync=os.fsync, clock=time.time):
        self.folder, self.keep_days, self.fsync, self.clock = folder, keep_days, fsync, clock
        self._f, self._day, self._closed = None, None, False
        self._lock = threading.Lock()

    def _open(self, day):
        os.makedirs(self.folder, exist_ok=True)
        f = open(os.path.join(self.folder, f"readings-{day}.jsonl"), "ab")
        try:
            if f.tell():       # a line torn by a power cut must not swallow the next one
                with open(f.name, "rb") as r:
                    r.seek(-1, os.SEEK_END)
                    if r.read(1) != b"\n":
                        f.write(b"\n")
        except OSError:
            f.close()
            raise
        return f

    def write(self, rec, close_after=False):
        with self._lock:
            if self._closed:
                return False
            if close_after:            # last record: nothing may land after it
                ok = self._write(rec)
                self._close()
                return ok
            return self._write(rec)

    def _write(self, rec):
        try:
            day = time.strftime("%Y-%m-%d", time.localtime(self.clock()))
            if day != self._day:
                if self._f:
                    self._f.close()
                self._f, self._day = None, None
                self._f, self._day = self._open(day), day
                self.prune()
            self._f.write(json.dumps(rec, separators=(",", ":")).encode() + b"\n")
            self._f.flush()
            self.fsync(self._f.fileno())
            return True
        except (OSError, ValueError) as e:
            log_failure("readings log", e)
            if self._f:
                try:
                    self._f.close()
                except OSError:
                    pass
            self._f, self._day = None, None
            return False

    def prune(self):
        """Delete readings files more than keep_days days old (only names we write)."""
        try:          # calendar days, so a daylight-saving change can't shift the cutoff
            cutoff = str(datetime.date.fromtimestamp(self.clock())
                         - datetime.timedelta(days=self.keep_days))
        except (OSError, OverflowError, ValueError):
            cutoff = "0000-00-00"
        gone = []
        try:
            names = os.listdir(self.folder)
        except OSError:
            return gone
        for name in names:
            m = _READINGS_NAME.match(name)
            if m and m.group(1) < cutoff:
                try:
                    os.remove(os.path.join(self.folder, name))
                    gone.append(name)
                except OSError as e:
                    log_failure("readings prune", e)
        return gone

    def close(self):
        with self._lock:
            self._close()

    def _close(self):
        self._closed = True
        if self._f:
            try:
                self._f.close()
            except OSError:
                pass
        self._f = None


def _readings_files(folder):
    try:
        return sorted(n for n in os.listdir(folder) if _READINGS_NAME.match(n))
    except OSError:
        return []


def _rec_t(rec):
    return rec["t"] if "t" in rec else rec.get("to")


def _parse_lines(path):
    out = []
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            for line in f:
                try:
                    rec = json.loads(line)
                except ValueError:
                    continue          # a line torn by a power cut, or damage
                if isinstance(rec, dict) and isinstance(_rec_t(rec), (int, float)):
                    out.append(rec)
    except OSError:
        pass
    return out


def _local_day(t, fallback):
    try:          # Windows' localtime refuses times before 1970 or far in the future
        return time.strftime("%Y-%m-%d", time.localtime(t))
    except (OSError, OverflowError, ValueError):
        return fallback


def load_readings(folder, since, until):
    """Records with since <= t <= until, oldest first, from the files for those days."""
    first, last = _local_day(since - 86400, "0000-00-00"), _local_day(until, "9999-99-99")
    out = []
    for name in _readings_files(folder):
        if first <= _READINGS_NAME.match(name).group(1) <= last:
            out += [r for r in _parse_lines(os.path.join(folder, name))
                    if since <= _rec_t(r) <= until]
    out.sort(key=_rec_t)
    return out


def last_record(folder, sample=False):
    """The newest record (sample=True: the newest reading, skipping run markers)."""
    for name in reversed(_readings_files(folder)):
        recs = [r for r in _parse_lines(os.path.join(folder, name)) if not sample or "ev" not in r]
        if recs:
            return recs[-1]
    return None


def begin_run(rlog, boot_time, now=None):
    """Mark the start of a run. If the previous run did not end with a clean "stop",
    write a "gap" from its last record to now first, and return it."""
    now = rlog.clock() if now is None else now
    prev, gap = last_record(rlog.folder), None
    if prev is not None and prev.get("ev") != "stop":
        last_t = _rec_t(prev)
        gap = {"ev": "gap", "from": last_t, "to": now, "rebooted": last_t < boot_time}
        if not rlog.write(gap):
            log.warning("could not record the gap after the previous run (%s)", gap)
            gap = None
    rlog.write({"ev": "start", "t": now, "pid": os.getpid()})
    return gap


def end_run(rlog):
    rlog.write({"ev": "stop", "t": rlog.clock()}, close_after=True)


def _r(v, nd=1):
    return round(v, nd) if isinstance(v, (int, float)) else None


def reading_row(t, cpu_t, gpu, board_t, usage, mhz, fans, ups, ups_err):
    """One readings-log line: compact keys, rounded values (DESIGN.md F23)."""
    gpu = gpu or {}
    return {"v": 2, "t": round(t, 2), "cpu_t": _r(cpu_t), "gpu_t": _r(gpu.get("temp")),
            "board_t": _r(board_t), "cpu_pct": _r(usage), "cpu_mhz": _r(mhz, None),
            "gpu_pct": _r(gpu.get("util")), "gpu_w": _r(gpu.get("power")),
            "gpu_mhz": _r(gpu.get("clock"), None),
            "fans": {f["name"]: round(f["rpm"]) for f in fans if f.get("rpm") is not None},
            "ups": {"in_v": ups["input_v"], "out_v": ups["output_v"], "load": ups["load_pct"],
                    "w": ups["watts"], "on_bat": not ups["on_mains"], "rt": ups["runtime_s"]}
            if ups else None,
            "ups_err": ups_err}


def load_history(folder, now, window, interval):
    """Saved temperatures for the chart history: (t, gpu, cpu, zone), thinned to interval."""
    rows, last = [], float("-inf")
    for r in load_readings(folder, now - window, now):
        if "ev" in r or r["t"] - last < interval - 0.05:
            continue
        # from v2 rows board_t is only ever the board's own sensor (PCM-READ-014). Older rows
        # held the ACPI zone until LHM answered; LHM gives the CPU too, so in those, no CPU
        # reading means the board value was the ACPI zone (CodeRabbit PR #24)
        legacy = r.get("v", 1) < 2
        board = None if legacy and r.get("cpu_t") is None else r.get("board_t")
        rows.append((r["t"], r.get("gpu_t"), r.get("cpu_t"), board))
        last = r["t"]
    return rows


# ------------------- open issues on disk, so one in progress survives a power cut (F23)
ACTIVE_FILE = os.path.join(HERE, "active_issues.json")


def _durable_replace(src, dst):
    """os.replace, but on Windows the rename itself is written through to disk
    (MoveFileEx with MOVEFILE_WRITE_THROUGH), so a power cut can't undo it."""
    if os.name == "nt":
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        if not k32.MoveFileExW(ctypes.c_wchar_p(src), ctypes.c_wchar_p(dst), 0x1 | 0x8):
            raise ctypes.WinError(ctypes.get_last_error())
    else:
        os.replace(src, dst)
        fd = os.open(os.path.dirname(dst) or ".", os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


def _write_json_durably(path, data):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f)
        f.flush()
        os.fsync(f.fileno())
    _durable_replace(tmp, path)


def save_active(active):
    """Write the open issues: temp file, fsync, then a written-through swap, so it is never
    half written. True if saved (the caller retries until it is)."""
    try:
        _write_json_durably(ACTIVE_FILE, active)
        return True
    except OSError as e:
        log_failure("active issues file", e)
        return False


def _read_issues(path):
    try:
        with open(path, encoding="utf-8") as f:
            d = json.load(f)
    except (OSError, ValueError):
        return {}
    if not isinstance(d, dict):
        return {}
    return {k: v for k, v in d.items() if isinstance(v, dict) and isinstance(v.get("msg"), str)
            and isinstance(v.get("since"), (int, float)) and v.get("sev") in ("error", "warn", "info")}


def read_active():
    """Open issues not yet closed: the sampler's file plus any a restart is still closing."""
    return {**_read_issues(ACTIVE_FILE), **_read_issues(ACTIVE_FILE + ".pending")}


def _span(seconds):
    return f"{seconds:.0f} s" if seconds < 90 else f"{seconds / 60:.0f} min"


# ------------------------------------------------------------- issue tracking
_pending, _active = {}, {}
_seen_spinning = set()


def _fmt_f(c):
    return f"{c * 9 / 5 + 32:.0f} °F"


def limit_c(key):
    """F22: the saved limit for a temperature series ("gpu", "cpu", "zone"), in °C."""
    return (settings["temp_targets"][key][1] - 32) * 5 / 9


def add_temp_issues(found, gpu_c, cpu_c, zone_c):
    """F22: "temperature high" Events at each sensor's own limit (the page's red), not one
    shared 80 °C. GPU over 90 °C and CPU over 95 °C stay errors, as before."""
    if gpu_c is not None and gpu_c > limit_c("gpu"):
        found["gpu_temp"] = ("Video card", "error" if gpu_c > 90 else "warn",
                             f"GPU temperature high: {_fmt_f(gpu_c)}", 3)
    if cpu_c is not None and cpu_c > limit_c("cpu"):
        found["cpu_temp"] = ("CPU", "error" if cpu_c > 95 else "warn",
                             f"CPU temperature high: {_fmt_f(cpu_c)}", 3)
    if zone_c is not None and zone_c > limit_c("zone"):
        found["board_temp"] = ("Motherboard", "warn",
                               f"Motherboard temperature high: {_fmt_f(zone_c)}", 3)


def _record_cleared(done, now, why=""):
    """Move an issue that ended into the Events record; power trouble to the permanent one."""
    done["end"] = round(now)
    if done["id"].startswith("power_"):
        log_power(done["sev"], f"{done['msg']} — lasted {_span(now - done['since'])}{why}",
                  done["since"])
    else:
        done["msg"] += why
        issue_log.appendleft(done)
        try:
            with open(ISSUE_LOG_FILE, "a", encoding="utf-8") as f:
                f.write(json.dumps(done) + chr(10))
        except OSError:
            pass


_active_saved = True


def track_issues(now, found):
    """found: {id: (category, severity, message, hold_seconds)} true right now."""
    before = set(_active)
    for key in list(_pending):
        if key not in found:
            del _pending[key]
    for key, (cat, sev, msg, hold) in found.items():
        first = _pending.setdefault(key, now)
        if now - first >= hold:
            cur = _active.setdefault(key, {"id": key, "since": round(first)})
            cur.update(cat=cat, sev=sev, msg=msg)
    for key in [k for k in _active if k not in found]:
        _record_cleared(_active.pop(key), now)
    global _active_saved
    if set(_active) != before:         # on disk the moment one starts or ends (F23)
        _active_saved = False
    if not _active_saved:              # a failed save is retried on the next pass
        _active_saved = save_active(_active)
    order = {"error": 0, "warn": 1, "info": 2}
    return sorted(_active.values(), key=lambda i: (order[i["sev"]], i["since"]))


# ------------------------------------------------------------------ static info
def cpu_name():
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE,
                            r"HARDWARE\DESCRIPTION\System\CentralProcessor\0") as k:
            return winreg.QueryValueEx(k, "ProcessorNameString")[0].strip()
    except Exception:
        return "CPU"


def battery_name():
    try:
        out = subprocess.run(
            ["powershell", "-NoProfile", "-Command",
             "(Get-CimInstance Win32_Battery | Select-Object -First 1).Name"],
            capture_output=True, text=True, timeout=20, creationflags=NO_WINDOW)
        return out.stdout.strip() or None
    except Exception:
        return None


# ------------------------------------------------- motherboard details (F17)
# Read once at server start (the data can't change while Windows runs), never per sample.
BOARD_PS = r"""
# Each class is read on its own: one that fails is named in "failed" and the rest are kept.
$failed = @()
function Q($cls) {
  try { Get-CimInstance $cls -ErrorAction Stop | Select-Object -First 1 }
  catch { $script:failed += $cls; $null }
}
$bb = Q 'Win32_BaseBoard'
$bi = Q 'Win32_BIOS'
$cs = Q 'Win32_ComputerSystem'
$en = Q 'Win32_SystemEnclosure'
$d = $null
if ($bi.ReleaseDate) { $d = $bi.ReleaseDate.ToUniversalTime().ToString('yyyy-MM-dd') }
[pscustomobject]@{
  board_maker = $bb.Manufacturer; board_model = $bb.Product; board_version = $bb.Version
  serial = $bb.SerialNumber; bios_vendor = $bi.Manufacturer; bios_version = $bi.SMBIOSBIOSVersion
  bios_date = $d; system_maker = $cs.Manufacturer; system_model = $cs.Model
  chassis = @(if ($en) { $en.ChassisTypes | ForEach-Object { [int]$_ } }); failed = @($failed)
} | ConvertTo-Json -Compress
"""
BOARD_CLASSES = ("Win32_BaseBoard", "Win32_BIOS", "Win32_ComputerSystem", "Win32_SystemEnclosure")
BOARD_TIMEOUT = 30            # seconds for one query
BOARD_TRIES = 3
BOARD_RETRY_WAIT = 30         # seconds between tries
BOARD_TEXT = ("board_maker", "board_model", "board_version", "serial", "bios_vendor",
              "bios_version", "bios_date", "system_maker", "system_model")
# strings vendors leave in SMBIOS fields they never filled in (compared lower-case)
BOARD_PLACEHOLDERS = {
    "default string", "to be filled by o.e.m.", "system serial number", "base board serial number",
    "system product name", "system manufacturer", "system version", "not applicable",
    "not specified", "none", "n/a", "o.e.m.", "chassis serial number", "serial number",
    "123456789", "0", "invalid", "x.x", ""}
# SMBIOS chassis types (Win32_SystemEnclosure.ChassisTypes); 1 Other and 2 Unknown say nothing
CHASSIS = {3: "Desktop", 4: "Low-profile desktop", 5: "Pizza box", 6: "Mini tower", 7: "Tower",
           8: "Portable", 9: "Laptop", 10: "Notebook", 11: "Handheld", 12: "Docking station",
           13: "All-in-one", 14: "Sub-notebook", 15: "Space-saving", 16: "Lunch box",
           17: "Main server chassis", 18: "Expansion chassis", 19: "Sub-chassis",
           20: "Bus expansion chassis", 21: "Peripheral chassis", 22: "Storage chassis",
           23: "Rack mount", 24: "Sealed-case PC", 25: "Multi-system chassis",
           26: "Compact PCI", 27: "Advanced TCA", 28: "Blade", 29: "Blade enclosure",
           30: "Tablet", 31: "Convertible", 32: "Detachable", 33: "IoT gateway",
           34: "Embedded PC", 35: "Mini PC", 36: "Stick PC"}
board_info = {"status": "loading"}     # swapped whole, so a snapshot never holds half a result


class BoardQueryError(RuntimeError):
    """The motherboard query failed. The message never holds its output (it has the serial)."""


def parse_board(raw):
    """Clean the query's JSON: strings only, vendor placeholders and odd values -> None."""
    raw = raw if isinstance(raw, dict) else {}
    out = {}
    for k in BOARD_TEXT:
        v = raw.get(k)
        v = v.strip()[:100] if isinstance(v, str) else None
        out[k] = None if v is None or v.lower() in BOARD_PLACEHOLDERS else v
    if out["bios_date"] and not re.fullmatch(r"\d{4}-\d{2}-\d{2}", out["bios_date"]):
        out["bios_date"] = None
    out["chassis"] = None
    codes = raw.get("chassis")
    if isinstance(codes, list):
        codes = [c for c in codes if isinstance(c, int) and not isinstance(c, bool) and c > 2]
        known = [c for c in codes if c in CHASSIS]
        out["chassis"] = CHASSIS[known[0]] if known else f"type {codes[0]}" if codes else None
    return out


def read_board(run=subprocess.run):
    try:
        out = run(["powershell", "-NoProfile", "-NonInteractive", "-Command", BOARD_PS],
                  capture_output=True, text=True, timeout=BOARD_TIMEOUT, creationflags=NO_WINDOW)
    except subprocess.TimeoutExpired:
        raise BoardQueryError(f"board query took over {BOARD_TIMEOUT} s") from None
    except OSError as e:
        raise BoardQueryError(f"could not run PowerShell ({type(e).__name__})") from None
    if out.returncode != 0:
        raise BoardQueryError(f"board query failed (exit {out.returncode})")
    try:
        raw = json.loads(out.stdout or "")
    except ValueError:
        raise BoardQueryError("board query did not return JSON") from None
    if not isinstance(raw, dict):
        raise BoardQueryError("board query did not return an object")
    failed = raw.get("failed")
    failed = [c for c in BOARD_CLASSES if c in failed] if isinstance(failed, list) else []
    if failed:              # some classes failed: keep what was read, and say what wasn't
        return {"status": "partial", **parse_board(raw), "failed": failed}
    return {"status": "ok", **parse_board(raw)}


def board_loop(read=read_board, sleep=time.sleep):
    """Read the motherboard details once. A failed or partial read is retried; a partial
    result is shown meanwhile and kept if the last try is no better. Then it stops until
    the server restarts."""
    global board_info
    for attempt in range(BOARD_TRIES):
        if attempt:
            sleep(BOARD_RETRY_WAIT)
        try:
            r = read()
        except Exception as e:      # fail-safe boundary: a background thread must not die silently
            log_failure("motherboard details", e)
            continue
        board_info = r
        if r.get("status") == "ok":
            return
        log_failure("motherboard details", BoardQueryError("WMI classes failed: " + ", ".join(r.get("failed", []))))
    if board_info.get("status") == "loading":
        board_info = {"status": "error"}


# ---------------------------------------------------------------- main sampler
# All three temperature series start in the same history row (DESIGN.md F18, PCM-READ-008):
# rows wait until LibreHardwareMonitor (CPU and board sensors) has answered once, or LHM_WAIT
# seconds after start if it never does.
LHM_WAIT = 30


def history_ready(now, started, lhm_at):
    return lhm_at > 0 or now - started >= LHM_WAIT


def pick_board_temp(acpi, board, board_seen):
    """The motherboard temperature: the board's own sensor (via LibreHardwareMonitor) when
    there is one. Once it has been seen, a missing reading is a gap, never the ACPI thermal
    zone, which is a different (often frozen) sensor and would put a step in the line."""
    # PCM-READ-014: the ACPI zone is never charted or logged, even before LHM has answered;
    # on the Office PC it sits at 27.9 °C while the board reads 41.5 °C, so every start put a
    # false dip in the line. The alert still checks it (see add_temp_issues).
    return board


def sampler():
    """Keep sampling even if one pass fails; log the failure."""
    while True:
        try:
            _sampler()
        except Exception:
            log.exception("sampler crashed, restarting it")
            time.sleep(2)


def _sampler():
    pdh = Pdh()
    pdh.add("perf", r"\Processor Information(_Total)\% Processor Performance")
    pdh.add("freq", r"\Processor Information(_Total)\Processor Frequency")
    pdh.add("util", r"\Processor Information(_Total)\% Processor Utility")
    zones = pdh.expand(r"\Thermal Zone Information(*)\High Precision Temperature")
    for i, path in enumerate(zones):
        pdh.add(f"zone{i}", path)
    pdh.collect()

    static = {"cpu_name": cpu_name(), "battery_name": None,
              "cores": psutil.cpu_count(logical=False),
              "threads": psutil.cpu_count(), "host": socket.gethostname()}
    threading.Thread(target=lambda: static.update(battery_name=battery_name()),
                     daemon=True).start()

    psutil.cpu_percent(percpu=True)
    temps, temp_t, saved_t = {"gpu": None, "cpu": None, "zone": None}, 0.0, 0.0
    started, board_seen = time.time(), False
    prev_io, prev_t = psutil.net_io_counters(pernic=True), time.time()
    next_tick = time.time() + INTERVAL

    while True:
        time.sleep(max(0, next_tick - time.time()))
        next_tick += INTERVAL
        now = time.time()
        if next_tick < now:  # machine slept / stalled: don't burst to catch up
            next_tick = now + INTERVAL

        # CPU
        per_core = psutil.cpu_percent(percpu=True)
        pdh.collect()
        perf, base = pdh.get("perf"), pdh.get("freq")
        if perf and base:
            mhz = base * perf / 100
        else:
            f = psutil.cpu_freq()
            mhz, base = (f.current, f.max) if f else (None, None)
        zone_vals = [v for v in (pdh.get(f"zone{i}") for i in range(len(zones)))
                     if v]
        zone = round(max(zone_vals) / 10 - 273.15, 1) if zone_vals else None

        # GPU
        gpu = gpu_state["data"] if now - gpu_state["at"] < 5 else None

        # LibreHardwareMonitor extras
        # one view of LibreHardwareMonitor per pass: its thread may answer mid-pass, and a
        # row must not mix the two (CodeRabbit PR #12, PCM-READ-009)
        lhm = dict(lhm_state)
        lhm_ok = lhm["ok"] and now - lhm["at"] < 6
        cpu_temp = lhm["cpu_temp"] if lhm_ok else None

        # Prefer the board's own "System" sensor over the (often frozen) ACPI zone
        board = next((x["value"] for x in lhm["temps"]
                      if x["name"] == "System" and not x["cpu"]), None) if lhm_ok else None
        acpi_zone = zone                   # issue detection still checks whatever there is
        zone = pick_board_temp(zone, board, board_seen)
        board_seen = board_seen or board is not None

        # Fans
        fans = []
        if lhm_ok:
            fans += [{"name": f["name"], "hw": f["hw"], "rpm": f["rpm"], "pct": None,
                      "slot": f.get("slot")} for f in lhm["fans"]]
        gpu_rows = [f for f in fans if is_gpu_hw(f["hw"])]
        # LHM has each fan's RPM and duty cycle; nvidia-smi's is the first fan's only
        gpu_fan_pcts(gpu_rows, lhm.get("controls", []) if lhm_ok else [],
                     gpu["fan_pct"] if gpu else None)
        for f in fans:
            f.pop("slot", None)           # only for pairing fans with their controls
        if gpu and gpu["fan_pct"] is not None and not gpu_rows:
            fans.append({"name": "GPU fan", "hw": gpu["name"], "rpm": None,
                         "pct": gpu["fan_pct"]})

        # Network
        io, stats = psutil.net_io_counters(pernic=True), psutil.net_if_stats()
        ifaces, down_total, up_total = net_rates(prev_io, io, stats, max(now - prev_t, 1e-3),
                                                 virtual_nics_state["names"])
        prev_io, prev_t = io, now

        # Memory
        vm = psutil.virtual_memory()
        mem = {"total": vm.total, "used": vm.total - vm.available, "free": vm.available,
               "percent": round((vm.total - vm.available) / vm.total * 100, 1),
               "procs": mem_state["procs"] if now - mem_state["at"] < 10 else [],
               "procs_source": mem_state.get("source")}   # "private" or "working_set"

        # Power
        bat = psutil.sensors_battery()
        power = {"has_battery": bat is not None,
                 "name": static["battery_name"]}
        if bat:
            secs = bat.secsleft if isinstance(bat.secsleft, int) and bat.secsleft >= 0 else None
            power.update(plugged=bat.power_plugged, percent=bat.percent,
                         secs_left=secs)

        ups, ups_err = ups_reading(now)
        power["ups"] = ups
        power["ups_err"] = ups_err

        # Issues happening right now
        found = {}
        ups_issues(found, ups)                # F21: sags, surges, AVR, overload, battery
        drain_ups_transfers()                 # F21: short switches to battery
        if ups and ups["load_pct"] >= 90:
            found["power_load"] = ("Power", "error", f"UPS nearly overloaded: {ups['load_pct']}% "
                                   f"({ups['watts']} W)", 3)
        if bat and not bat.power_plugged:
            left = f", about {round(power['secs_left'] / 60)} min left" if power.get("secs_left") else ""
            found["power_battery"] = ("Power", "error",
                                      f"Mains power lost — running on battery at {bat.percent:.0f}%{left}", 0)
        if bat and bat.percent < 30:
            found["power_low"] = ("Power", "error" if bat.percent < 15 else "warn",
                                  f"Battery low: {bat.percent:.0f}%", 0)
        if gpu_state["at"] and not gpu:
            found["gpu_silent"] = ("Video card", "error",
                                   "Video card stopped reporting (driver not responding?)", 8)
        # safety: any motherboard reading counts for the alert, even the ACPI zone
        add_temp_issues(found, gpu["temp"] if gpu else None, cpu_temp,
                        zone if zone is not None else acpi_zone)
        vram_issue(found, gpu)
        if lhm_ok:
            for x in lhm["temps"]:
                if x["name"] in ("GPU Hot Spot", "GPU Memory Junction") and x["value"] > 100:
                    found["gpu_" + x["name"]] = ("Video card", "warn",
                                                 f"{x['name']} high: {_fmt_f(x['value'])}", 3)
        usage = cpu_usage(per_core, pdh.get("util"))
        if usage >= 95:
            found["cpu_pegged"] = ("CPU", "warn", "CPU pinned at full load for over 2 minutes", 120)
        if mhz and base and mhz < base * 0.7 and usage > 60:
            found["cpu_throttle"] = ("CPU", "warn", "CPU clock held below base speed under load "
                                     f"({mhz / 1000:.2f} GHz) — possible throttling", 10)
        if not lhm_ok:
            found["board_sensors"] = ("Motherboard", "warn", "Sensor service (LibreHardwareMonitor) "
                                      "not running — CPU temperature unavailable", 20)
        # A pump or CPU fan that was spinning and has now stopped
        for f in fans:
            if f["rpm"] is None or not re.search(r"pump|cpu fan", f["name"], re.I):
                continue
            if f["rpm"] > 200:
                _seen_spinning.add(f["name"])
            elif f["name"] in _seen_spinning:
                what = "CPU coolant pump" if "pump" in f["name"].lower() else "CPU fan"
                found["cool_" + f["name"]] = ("CPU", "error", f"{what} has stopped ({f['rpm']:.0f} RPM)", 4)
        add_fan_issues(found, fans)
        if net_state["online"] is False:
            found["net_offline"] = ("Network", "error", "No internet connection", 5)
        active = track_issues(now, found)

        t = round(now, 2)
        # temperatures are re-read on the user's chosen interval; the rest stays 1 s
        fresh = now - temp_t >= settings["interval"] - 0.05
        if fresh:
            temp_t = now
            temps = {"gpu": gpu["temp"] if gpu else None, "cpu": cpu_temp, "zone": zone}
        snap = {
            "t": t, "host": static["host"], "lhm": lhm_ok,
            "interval": settings["interval"], "temps_t": round(temp_t, 2),
            "cpu": {"name": static["cpu_name"], "cores": static["cores"],
                    "threads": static["threads"],
                    "usage": round(usage, 1),
                    "per_core": per_core,
                    "mhz": round(mhz) if mhz else None,
                    "base_mhz": round(base) if base else None,
                    "temp": cpu_temp},
            "gpu": gpu, "mem": mem, "fans": fans, "temps": temps,
            "extra_temps": [{"name": x["name"], "hw": x["hw"], "value": x["value"]}
                            for x in lhm["temps"]] if lhm_ok else [],
            "net": {"online": net_state["online"],
                    "latency_ms": net_state["latency_ms"],
                    "down": down_total, "up": up_total, "ifaces": ifaces,
                    "speed": dict(speed_state)},
            "power": power,
            "mobo": board_info,
            "issues": {"active": active, "recent": list(issue_log)[:45] + list(power_log)[:45],
                       "events": events_state["items"]},
        }
        with lock:
            latest.clear()
            latest.update(snap)
            if fresh and history_ready(now, started, lhm["at"]):
                history.append((t, temps["gpu"], temps["cpu"], temps["zone"]))

        # Readings log: every pass, fsynced, so the seconds before a power cut are kept (F23)
        if readings is not None:
            readings.write(reading_row(now, cpu_temp, gpu, zone, usage, mhz, fans, ups, ups_err))

        # Black box: keep the latest readings on disk so they survive a crash
        if now - saved_t >= 2:
            saved_t = now
            try:
                with open(LAST_FILE + ".tmp", "w", encoding="utf-8") as f:
                    json.dump({"t": t, "cpu": cpu_temp, "gpu": gpu["temp"] if gpu else None,
                               "usage": round(usage), "gpu_util": gpu["util"] if gpu else None,
                               "gpu_power": gpu["power"] if gpu else None,
                               "mains_v": ups["input_v"] if ups else None}, f)
                os.replace(LAST_FILE + ".tmp", LAST_FILE)
            except OSError:
                pass


# ------------------------------------------------------------------ HTTP server
class Handler(BaseHTTPRequestHandler):
    CLOSE_WAIT = 2.0          # seconds to wait for the client to close first (PCM-PAGE-012)

    def log_message(self, *a):
        pass

    def finish(self):
        """Let the client close the connection first. On the Office PC a filter on local
        traffic sometimes drops the last part of a reply when the server closes right after
        sending it, so the page or history never finishes loading (PCM-PAGE-012). The client
        closes once it has the whole body (HTTP/1.0 with Content-Length); wait for that, up to
        CLOSE_WAIT, then let socketserver shut the socket down as usual."""
        super().finish()
        try:
            self.connection.settimeout(self.CLOSE_WAIT)
            while self.connection.recv(65536):
                pass
        except OSError:
            pass

    def log_error(self, fmt, *args):
        log.warning("http: " + fmt, *args)

    def _send(self, body, ctype, code=200):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _drain(self, limit=1_000_000):
        """Read and drop the request body, so closing the socket doesn't reset it."""
        try:
            size = int(self.headers.get("Content-Length", 0))
        except ValueError:
            return
        if 0 < size <= limit:
            self.rfile.read(size)

    def do_GET(self):
        t0 = time.perf_counter()
        try:
            self._get()
        finally:
            took = time.perf_counter() - t0
            if took > 0.5 or self.path.split("?")[0] in ("/", "/index.html"):   # page loads, slow calls
                log.info("GET %s took %.2f s", self.path, took)

    def _get(self):
        path = self.path.split("?")[0]
        if path == "/api/now":
            with lock:
                body = json.dumps(latest).encode()
            self._send(body, "application/json")
        elif path == "/api/history":
            cutoff = time.time() - HISTORY_SECONDS
            with lock:
                rows = [r for r in history if r[0] >= cutoff]
            body = json.dumps({
                "t": [r[0] for r in rows], "gpu": [r[1] for r in rows],
                "cpu": [r[2] for r in rows], "zone": [r[3] for r in rows],
            }).encode()
            self._send(body, "application/json")
        elif path == "/api/settings":
            self._send(json.dumps({**settings, "intervals": INTERVALS,
                                   "list_max": LIST_MAX, "font_scales": FONT_SCALES,
                                   "history_seconds": HISTORY_SECONDS}).encode(), "application/json")
        elif path in ("/", "/index.html"):
            with open(os.path.join(HERE, "index.html"), "rb") as f:
                self._send(f.read(), "text/html; charset=utf-8")
        else:
            self._send(b"not found", "text/plain", 404)

    def do_POST(self):
        # Only the dashboard itself may change settings (blocks other web pages)
        origin = self.headers.get("Origin")
        if self.path not in ("/api/settings", "/api/speedtest", "/api/log") or origin not in (
                None, f"http://{HOST}:{PORT}", f"http://localhost:{PORT}"):
            self._drain()      # an unread body makes Windows reset the connection (PCM-INPUT-006)
            return self._send(b"forbidden", "text/plain", 403)
        if self.path == "/api/speedtest":
            speed_now.set()
            return self._send(b"{}", "application/json")
        if self.path == "/api/log":            # the page's errors and console output
            try:
                size = int(self.headers.get("Content-Length", 0))
                if not 0 <= size <= 20000:          # a negative length would read to EOF
                    return self._send(b"bad length", "text/plain", 400)
                body = json.loads(self.rfile.read(size))
                level = {"error": logging.ERROR, "warn": logging.WARNING}.get(body.get("level"), logging.INFO)
                logging.getLogger("page").log(level, "%s", str(body.get("msg", ""))[:4000])
            except (ValueError, AttributeError):
                pass
            return self._send(b"{}", "application/json")
        try:
            size = int(self.headers.get("Content-Length", 0))
            if not 0 <= size <= 1_000_000:          # a negative length would read to EOF
                return self._send(b"bad length", "text/plain", 400)
            body = json.loads(self.rfile.read(size))
            before = json.loads(json.dumps(settings))
            apply_settings(body if isinstance(body, dict) else {})
            tmp = SETTINGS_FILE + ".tmp"
            try:
                # temp file then swap: a failed write never leaves a half file (PCM-DATA-004)
                with open(tmp, "w", encoding="utf-8") as f:
                    json.dump(settings, f, indent=2)
                    f.flush()
                    os.fsync(f.fileno())
                _durable_replace(tmp, SETTINGS_FILE)
            except OSError:
                # not saved: nothing changes, so the page's "not saved" is true (PCM-INPUT-004)
                settings.clear()
                settings.update(before)
                raise
        except (ValueError, OSError):
            return self._send(b"bad request", "text/plain", 400)
        self._send(json.dumps(settings).encode(), "application/json")


class Server(ThreadingHTTPServer):
    """Only one server may own the port. Python's default (SO_REUSEADDR) lets a
    second copy bind the same port on Windows, and the two then answer requests
    at random, so a page can be served by a stale or half-started copy."""
    allow_reuse_address = False
    daemon_threads = True

    def server_bind(self):
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()


# Get-WinEvent throws when nothing matches; that one error means 0, any other is a failure.
KP41_PS = ("try {{ @(Get-WinEvent -FilterHashtable @{{LogName='System';"
           "ProviderName='Microsoft-Windows-Kernel-Power';Id=41;StartTime=[datetime]'{since}'}}"
           " -ErrorAction Stop).Count }} catch {{ if ($_.FullyQualifiedErrorId -like"
           " 'NoMatchingEventsFound*') {{ 0 }} else {{ 'ERR: ' + $_.Exception.Message; exit 1 }} }}")


def kernel_power_41_since(t, run=subprocess.run):
    """True if Windows logged an unexpected power loss (Kernel-Power 41) since about t,
    False if the query worked and found none, None if the event log could not be read."""
    try:
        since = time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(t - 60))
        out = run(["powershell", "-NoProfile", "-NonInteractive", "-Command",
                   KP41_PS.format(since=since)],
                  capture_output=True, text=True, timeout=40, creationflags=NO_WINDOW)
        text = (out.stdout or "").strip()
        if out.returncode != 0 or not text.isdigit():
            raise RuntimeError(f"exit {out.returncode}: {text[:200]}")
        return int(text) >= 1
    except Exception as e:
        log_failure("kernel-power query", e)
        return None


def _last_readings(rlog):
    """The newest saved readings, in last_sample.json's shape: the black-box file or the
    readings log, whichever is newer (the log is fsynced, the black box is not)."""
    try:
        with open(LAST_FILE, encoding="utf-8") as f:
            d = json.load(f)
        d["t"] = float(d["t"])
    except (OSError, ValueError, KeyError, TypeError):
        d = None
    r = last_record(rlog.folder, sample=True) if rlog else None
    if r and (d is None or r["t"] > d["t"]):
        d = {"t": float(r["t"]), "cpu": r.get("cpu_t"), "gpu": r.get("gpu_t"),
             "usage": round(r["cpu_pct"]) if isinstance(r.get("cpu_pct"), (int, float)) else None,
             "gpu_power": r.get("gpu_w"),
             "mains_v": (r.get("ups") or {}).get("in_v") if isinstance(r.get("ups"), dict) else None}
    return d


def check_last_shutdown(rlog=None, boot_time=None, kp41=kernel_power_41_since, threaded=True):
    """Find out how the previous run ended. If the PC went down since the last saved readings
    and Windows says it was not a clean shutdown, record a hard shut-off with those final
    readings. Issues that were still open then are closed with the reason (F23)."""
    open_issues = read_active()          # read before the sampler saves its own
    pending = ACTIVE_FILE + ".pending"   # kept until every closure is written (PR #10 review)
    if open_issues:
        try:
            _write_json_durably(pending, open_issues)
            save_active({})
        except OSError as e:
            log_failure("pending issues file", e)

    def done():
        if open_issues:
            try:
                os.remove(pending)
            except OSError:
                pass
    d = _last_readings(rlog)
    boot = psutil.boot_time() if boot_time is None else boot_time
    if d is None or d["t"] >= boot - 5:  # same Windows session: only the monitor restarted
        end = d["t"] if d else time.time()
        for issue in open_issues.values():
            _record_cleared(issue, max(end, issue["since"]), " — interrupted when the monitor stopped")
        done()
        return
    t = d["t"]

    def worker():
        lost = kp41(t)
        lost = None if lost is None else bool(lost)
        why = {True: " — interrupted by power loss", False: " — interrupted by a Windows restart",
               None: " — interrupted when the PC went down (cause unknown)"}[lost]
        for issue in open_issues.values():
            _record_cleared(issue, max(t, issue["since"]), why)
        done()
        if not lost:
            return
        if rlog is not None:
            rlog.write({"ev": "power_loss", "t": rlog.clock(), "last": t})
        parts = [f"mains {d['mains_v']} V" if d.get("mains_v") is not None else None,
                 f"CPU {_fmt_f(d['cpu'])}" if d.get("cpu") is not None else None,
                 f"GPU {_fmt_f(d['gpu'])}" if d.get("gpu") is not None else None,
                 f"CPU load {d['usage']}%" if d.get("usage") is not None else None,
                 f"GPU {d['gpu_power']:.0f} W" if d.get("gpu_power") is not None else None]
        log_power("error", "PC hard shut off (power cut, reset or freeze). Last readings: "
                  + ", ".join(p for p in parts if p), t)

    if threaded:
        threading.Thread(target=worker, daemon=True).start()
    else:
        worker()


def start_persistence(rlog, boot_time, kp41=kernel_power_41_since, threaded=True):
    """Startup order matters: the gap is taken from the previous run's last record BEFORE
    the shut-off check (which may write a power_loss marker) starts. Returns the gap."""
    gap = begin_run(rlog, boot_time)
    check_last_shutdown(rlog, boot_time, kp41=kp41, threaded=threaded)
    return gap


def _stop_cleanly(*_):
    raise SystemExit(0)                  # unwinds serve_forever, then atexit writes "stop"


if __name__ == "__main__":
    log.info("server starting (pid %d)", os.getpid())
    try:
        httpd = Server((HOST, PORT), Handler)
    except OSError as e:
        log.error("port %d already in use, another server is running (%s); exiting", PORT, e)
        raise SystemExit(1)
    tie_children_to_server()
    try:
        n = stop_orphan_gpu_readers(GPU_FIELDS)
        if n:
            log.info("stopped %d GPU reader(s) left running by an earlier server", n)
    except Exception as e:
        log_failure("orphan cleanup", e)
    readings = ReadingsLog(READINGS_DIR)
    readings.prune()
    if start_persistence(readings, psutil.boot_time()):
        log.warning("previous run ended without a clean stop (power cut, crash or kill)")
    history.extend(load_history(READINGS_DIR, time.time(), HISTORY_SECONDS, settings["interval"]))
    log.info("reloaded %d saved temperature readings", len(history))
    atexit.register(end_run, readings)
    for sig in ("SIGTERM", "SIGBREAK"):
        if hasattr(signal, sig):
            signal.signal(getattr(signal, sig), _stop_cleanly)
    for fn in (gpu_loop, internet_loop, lhm_loop, mem_loop, virtual_nics_loop, events_loop, speed_loop, ups_loop, board_loop,
               sampler):
        threading.Thread(target=fn, daemon=True).start()
    print(f"PC monitor running at http://{HOST}:{PORT}  (Ctrl+C to stop)")
    httpd.serve_forever()
