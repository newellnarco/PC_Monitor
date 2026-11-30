"""GPU controls (DESIGN.md F20): limits, one-click presets, validation, the fan curve
and the exact nvidia-smi commands. Pure logic, no GPU access, so it is unit-tested and
shared by server.py (not elevated) and gpu_helper.py (elevated), which both validate."""
import contextlib
import csv
import os
import sys
import time


FAN_FLOOR = 30          # % : never lower in manual modes (the card's own minimum level)
HEAT_ON_C = 80          # GPU at or above this: fans 100 % (the default GPU temperature limit, 176 F)
HEAT_OFF_C = 75         # ...until it is below this
CURVE_T = (40, 90)      # allowed curve temperatures, C
POWER_STEP = 5          # W
CLOCK_MIN_CAP = 1000    # MHz: lowest cap offered
CLOCK_FLOOR = 210       # MHz: low end of the locked range (idle clock)

PRESETS = {
    "silent": {"power_w": 300, "clock_cap": 1700,
               "fan": {"mode": "curve", "curve": [[60, 30], [70, 45], [80, 65], [85, 100]]}},
    "gaming": {"power_w": 350, "clock_cap": None, "fan": {"mode": "auto"}},
    "performance": {"power_w": 450, "clock_cap": None,
                    "fan": {"mode": "curve", "curve": [[50, 40], [60, 60], [70, 80], [78, 100]]}},
    "default": {"power_w": "default", "clock_cap": None, "fan": {"mode": "auto"}},
}
PRESET_ORDER = ("silent", "gaming", "performance", "default")


class Invalid(ValueError):
    """A request that is refused (HTTP 400); never corrected by guessing."""


def _int(v, name, lo, hi):
    if isinstance(v, bool) or not isinstance(v, (int, float)) or v != v:
        raise Invalid(f"{name} must be a number")
    if not lo <= v <= hi:
        raise Invalid(f"{name} must be between {lo} and {hi}")
    return int(round(v))


def check_limits(limits):
    """Card limits as read from nvidia-smi: {power_min, power_max, power_default, clock_max}."""
    try:
        lo, hi = float(limits["power_min"]), float(limits["power_max"])
        dflt, cmax = float(limits["power_default"]), float(limits["clock_max"])
    except (KeyError, TypeError, ValueError):
        raise Invalid("GPU limits could not be read")
    if not (0 < lo <= dflt <= hi and cmax > CLOCK_MIN_CAP):
        raise Invalid("GPU limits are not plausible")
    return {"power_min": lo, "power_max": hi, "power_default": dflt, "clock_max": cmax}


def validate_fan(fan):
    if not isinstance(fan, dict) or set(fan) - {"mode", "pct", "curve"}:
        raise Invalid("fan must be {mode, pct | curve}")
    mode = fan.get("mode")
    if mode == "auto":
        return {"mode": "auto"}
    if mode == "fixed":
        return {"mode": "fixed", "pct": _int(fan.get("pct"), "fan %", FAN_FLOOR, 100)}
    if mode == "curve":
        pts = fan.get("curve")
        if not isinstance(pts, list) or not 2 <= len(pts) <= 6:
            raise Invalid("curve needs 2 to 6 points")
        out = []
        for p in pts:
            if not isinstance(p, (list, tuple)) or len(p) != 2:
                raise Invalid("curve points are [temperature, %]")
            out.append([_int(p[0], "curve temperature", *CURVE_T),
                        _int(p[1], "curve %", FAN_FLOOR, 100)])
        if any(b[0] <= a[0] or b[1] < a[1] for a, b in zip(out, out[1:])):
            raise Invalid("curve must rise: temperatures increasing, % never falling")
        return {"mode": "curve", "curve": out}
    raise Invalid("fan mode must be auto, fixed or curve")


def fan_from_request(req):
    """The fan setting a saved request asks for (a preset's fans or the manual ones), or None
    (driver auto) when there is no request or it is not valid. Used by the server and by the
    elevated helper's fan loop (PCM-GPU-023)."""
    if not isinstance(req, dict):
        return None
    if "preset" in req:
        preset = req.get("preset")
        fan = PRESETS.get(preset, {}).get("fan") if isinstance(preset, str) else None
    else:
        fan = req.get("fan")
    try:
        return validate_fan(fan)
    except Invalid:
        return None


def validate(req, limits):
    """A POST /api/gpu body -> the setting to apply, plus the preset name (or None)."""
    lim = check_limits(limits)
    if not isinstance(req, dict):
        raise Invalid("body must be an object")
    if "preset" in req:
        if set(req) != {"preset"} or not isinstance(req["preset"], str) or req["preset"] not in PRESETS:
            raise Invalid("unknown preset")
        name = req["preset"]
        return dict(validate_setting(PRESETS[name], lim), preset=name)
    return dict(validate_setting(req, lim), preset=None)


def validate_setting(s, lim):
    if set(s) - {"power_w", "clock_cap", "fan"} or "power_w" not in s:
        raise Invalid("expected power_w, clock_cap and fan")
    pw = s["power_w"]
    power = "default" if pw == "default" else _int(pw, "power limit", lim["power_min"], lim["power_max"])
    cap = s.get("clock_cap")
    if cap is not None:
        cap = _int(cap, "clock cap", CLOCK_MIN_CAP, lim["clock_max"])
    return {"power_w": power, "clock_cap": cap, "fan": validate_fan(s.get("fan", {"mode": "auto"}))}


def curve_pct(curve, temp):
    """Fan % for a temperature on a rising curve: flat before the first point and after
    the last, straight lines between."""
    if temp <= curve[0][0]:
        return curve[0][1]
    for (t0, p0), (t1, p1) in zip(curve, curve[1:]):
        if temp <= t1:
            return round(p0 + (p1 - p0) * (temp - t0) / (t1 - t0))
    return curve[-1][1]


def fan_target(fan, temp, hot):
    """(% or None for driver auto, hot) for a fan setting at a GPU temperature. `hot` is the
    heat-override state from the last call: on at HEAT_ON_C, off below HEAT_OFF_C."""
    if temp is not None:
        hot = temp >= HEAT_ON_C or (hot and temp >= HEAT_OFF_C)
    if hot:
        return 100, True
    if fan["mode"] == "auto":
        return None, False
    if temp is None:
        return 100, False          # no reading: fail safe
    pct = fan["pct"] if fan["mode"] == "fixed" else curve_pct(fan["curve"], temp)
    return max(FAN_FLOOR, min(100, pct)), False


def nvsmi_commands(setting, lim):
    """The exact nvidia-smi argument lists that apply a validated setting."""
    pw = setting["power_w"]
    watts = lim["power_default"] if pw == "default" else pw
    cmds = [["nvidia-smi", "-pl", str(int(watts))]]
    cap = setting["clock_cap"]
    cmds.append(["nvidia-smi", "-rgc"] if cap is None else
                ["nvidia-smi", "-lgc", f"{CLOCK_FLOOR},{int(cap)}"])
    return cmds


def gputweak_conflict(process_names, task_enabled):
    """GPU Tweak II also controls this GPU while it runs or starts at logon."""
    running = any((n or "").lower().startswith("gputweakii") for n in process_names)
    return {"gputweak_running": running, "gputweak_autostart": bool(task_enabled)}


def performance_warning(power_log, now, days=30, since=None):
    """True if a hard shut-off was logged in the last `days` days, after `since` (when the
    power supply was replaced, PCM-GPU-019: shut-offs before it say nothing about the new one)."""
    for e in power_log:
        try:
            end = float(e["end"])
            if "hard shut off" in e.get("msg", "") and now - end < days * 86400 \
                    and (since is None or end > since):
                return True
        except (AttributeError, KeyError, TypeError, ValueError):
            continue
    return False


# ------------------------------------------------------------------ scheduled tasks
TASK_QUERY = ["schtasks", "/Query", "/FO", "CSV", "/NH"]   # every task: rc 0 only if the query worked


def task_states(csv_text):
    """{"\\Task name": "Ready" | "Running" | "Disabled" ...} from TASK_QUERY's output.
    Listing every task (instead of /TN name) is what tells "no such task" (absent from a
    listing that worked) from "could not ask" (the listing failed), PCM-READ-005. None when
    the output holds no task at all: Windows always has tasks, so an empty or unreadable
    listing is a failed one, not proof that a task is absent (PCM-READ-007)."""
    out = {}
    for row in csv.reader(csv_text.splitlines()):
        if len(row) >= 3 and row[0].startswith("\\"):
            out.setdefault(row[0], row[-1])
    return out or None


# ------------------------------------------------------------------ request file lock
@contextlib.contextmanager
def file_lock(path, timeout=10.0):
    """Exclusive lock shared by the server (publish + start the helper, or roll back) and the
    helper (read the request), so the helper never reads a request whose start then failed
    (PCM-GPU-002). Raises TimeoutError if it can't be had within `timeout` seconds."""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    # Read-only is enough to lock, and it still opens when the elevated helper created the
    # file first and the server (not elevated) may only read it.
    fd = os.open(path, os.O_RDONLY | os.O_CREAT, 0o666)
    try:
        deadline = time.monotonic() + timeout
        while True:
            try:
                if sys.platform == "win32":
                    import msvcrt
                    msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError:
                if time.monotonic() > deadline:
                    raise TimeoutError(f"{path} is locked") from None
                time.sleep(0.05)
        try:
            yield
        finally:
            if sys.platform == "win32":
                import msvcrt
                os.lseek(fd, 0, 0)
                msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
            else:
                import fcntl
                fcntl.flock(fd, fcntl.LOCK_UN)
    finally:
        os.close(fd)
