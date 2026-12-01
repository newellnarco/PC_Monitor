"""GPU fan control through NVAPI (DESIGN.md F20 step 2). NVIDIA has no documented fan API
for GeForce cards on Windows; these are the calls and structures LibreHardwareMonitor uses
(NvApi.cs: ClientFanCoolersGetStatus 0x35AED5E8, GetControl 0x814B209F, SetControl
0xA58971A5), checked read-only on the Office PC's RTX 3090 Ti on 2026-11-30 (2 coolers,
levels 30-100 %, both in auto).

FanLoop applies the person's fan setting every second with gpu_control.fan_target (floor,
curve, heat override) and puts the fans back on driver auto when it stops, fails three
times in a row, or has no GPU temperature."""
import ctypes
import json
import os
import threading
import time

import gpu_control as g

_U, _Q = ctypes.c_uint32, ctypes.c_uint64


class _StatusItem(ctypes.Structure):
    _fields_ = [("CoolerId", _U), ("CurrentRpm", _U), ("CurrentMinLevel", _U),
                ("CurrentMaxLevel", _U), ("CurrentLevel", _U), ("r", _U * 8)]


class _Status(ctypes.Structure):
    _fields_ = [("Version", _U), ("Count", _U), ("r1", _Q), ("r2", _Q), ("r3", _Q), ("r4", _Q),
                ("Items", _StatusItem * 32)]


class _CtlItem(ctypes.Structure):
    _fields_ = [("CoolerId", _U), ("Level", _U), ("ControlMode", _U), ("r", _U * 8)]


class _Control(ctypes.Structure):
    _fields_ = [("Version", _U), ("r0", _U), ("Count", _U), ("r", _U * 8), ("Items", _CtlItem * 32)]


class NvapiError(OSError):
    pass


NVAPI_INVALID_USER_PRIVILEGE = -137     # nvapi.h: "Current User is not Admin" (fan writes)


class Nvapi:
    """The few NVAPI calls PC Monitor needs, for the first NVIDIA GPU."""

    def __init__(self):
        nv = ctypes.CDLL("nvapi64.dll")
        qi = nv.nvapi_QueryInterface
        qi.restype, qi.argtypes = ctypes.c_void_p, [_U]

        def fn(fid, *args):
            p = qi(fid)
            if not p:
                raise NvapiError(f"NVAPI function {fid:#x} not available")
            return ctypes.CFUNCTYPE(ctypes.c_int, *args)(p)
        self._check(fn(0x0150E828)(), "initialize")
        handles, n = (ctypes.c_void_p * 64)(), _U()
        self._check(fn(0xE5AC921F, ctypes.POINTER(ctypes.c_void_p * 64), ctypes.POINTER(_U))(
            ctypes.byref(handles), ctypes.byref(n)), "enumerate GPUs")
        if n.value < 1:
            raise NvapiError("no NVIDIA GPU")
        self.h = handles[0]
        self._status = fn(0x35AED5E8, ctypes.c_void_p, ctypes.POINTER(_Status))
        self._get = fn(0x814B209F, ctypes.c_void_p, ctypes.POINTER(_Control))
        self._set = fn(0xA58971A5, ctypes.c_void_p, ctypes.POINTER(_Control))

    @staticmethod
    def _check(rc, what):
        if rc == NVAPI_INVALID_USER_PRIVILEGE:      # PCM-GPU-018: say why, in plain words
            raise NvapiError(f"NVAPI {what} needs administrator rights (status {rc})")
        if rc != 0:
            raise NvapiError(f"NVAPI {what} failed (status {rc})")

    def status(self):
        """[{id, rpm, level, min, max, manual}] for each cooler."""
        s = _Status()
        s.Version = ctypes.sizeof(_Status) | (1 << 16)
        self._check(self._status(self.h, ctypes.byref(s)), "fan status")
        c = self._control()
        modes = {c.Items[i].CoolerId: bool(c.Items[i].ControlMode) for i in range(c.Count)}
        return [{"id": it.CoolerId, "rpm": it.CurrentRpm, "level": it.CurrentLevel,
                 "min": it.CurrentMinLevel, "max": it.CurrentMaxLevel,
                 "manual": modes.get(it.CoolerId, False)}
                for it in (s.Items[i] for i in range(s.Count))]

    def _control(self):
        c = _Control()
        c.Version = ctypes.sizeof(_Control) | (1 << 16)
        self._check(self._get(self.h, ctypes.byref(c)), "fan control read")
        return c

    def set_level(self, pct):
        """pct (int) sets every cooler to manual at that level; None puts them on auto."""
        c = self._control()
        for i in range(c.Count):
            c.Items[i].ControlMode = 0 if pct is None else 1
            c.Items[i].Level = 0 if pct is None else int(pct)
        self._check(self._set(self.h, ctypes.byref(c)), "fan control write")


class FanLoop:
    """Runs in a thread. `setting()` returns the fan setting to follow (or None = auto),
    `temp()` the GPU temperature in C (or None). Writes a heartbeat file each second the
    fans are manual, which the helper's watchdog checks."""
    FAILS_BEFORE_AUTO = 3

    def __init__(self, api_factory, setting, temp, heartbeat_file, log=None, sleep=time.sleep,
                 state_file=None):
        self.api_factory, self.setting, self.temp = api_factory, setting, temp
        self.heartbeat_file, self.log, self.sleep = heartbeat_file, log, sleep
        self.state_file = state_file    # the elevated helper publishes its state here (PCM-GPU-023)
        # manual=None until known: the first auto pass reads the coolers and writes "auto"
        # only if one was left manual (an earlier server killed while driving them). Writes
        # need administrator rights, reads don't, so fans already on auto are left alone
        # (PCM-GPU-018).
        self.api, self.hot, self.fails, self.manual = None, False, 0, None
        self.state = {"mode": "auto", "pct": None, "hot": False, "error": None, "coolers": [],
                      "temp_error": None}
        self.stop_event = threading.Event()

    def _say(self, msg):
        if self.log:
            self.log(msg)

    def step(self):
        """One pass: decide and apply. Returns the % set (None = auto)."""
        if self.api is None:
            self.api = self.api_factory()
        fan = self.setting() or {"mode": "auto"}
        temp = self.temp()
        self.state["temp_error"] = getattr(self.temp, "error", None)
        if fan["mode"] == "suspended":
            # Another program (GPU Tweak II) drives the fans, or that couldn't be checked:
            # hand ours back once if we left them manual, then write nothing, not even the
            # heat override (CodeRabbit PR #20).
            pct, hot = None, False
        else:
            pct, hot = g.fan_target(fan, temp, self.hot)
        if hot and not self.hot:
            self._say("GPU at or above %d C: fans to 100 %%" % g.HEAT_ON_C)
        self.hot = hot
        if pct is None:
            if self.manual is None:
                self.manual = any(c["manual"] for c in self.api.status())
            if self.manual:
                self.api.set_level(None)
                self.manual = False
                self._beat(manual=False)     # ours no longer: the watchdog leaves them alone
        else:
            self.api.set_level(pct)
            self.manual = True
            self._beat()
        self.state.update(mode=fan["mode"], pct=pct, hot=hot, error=None,
                          coolers=self.api.status())
        self.fails = 0
        return pct

    def _publish(self):
        """Write the loop state (with the time) for the server to show. Best effort."""
        if not self.state_file:
            return
        tmp = self.state_file + ".tmp"
        try:
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump({**self.state, "t": time.time()}, f)
            os.replace(tmp, self.state_file)
        except OSError:
            pass

    def _beat(self, manual=True):
        tmp = self.heartbeat_file + ".tmp"
        try:
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump({"t": time.time(), "pid": os.getpid(), "manual": manual}, f)
            os.replace(tmp, self.heartbeat_file)
        except OSError:
            pass

    def run_once(self):
        """One pass of `run`: step, count failures, publish the state."""
        try:
            self.step()
        except Exception as e:      # noqa: BLE001
            self.fails += 1
            self.state["error"] = str(e)
            if self.fails == self.FAILS_BEFORE_AUTO:
                self._say(f"fan control failed {self.fails} times ({e}); fans to driver auto")
                self.restore_auto()
            if self.fails >= self.FAILS_BEFORE_AUTO:
                self.api = None              # try a fresh NVAPI session later
                self._publish()
                self.sleep(30)
        self._publish()

    def restore_auto(self):
        try:
            if self.api is not None and self.manual:
                self.api.set_level(None)
                self._say("fans back on driver auto")
                self.manual = False
                self._beat(manual=False)
            # no write made: an unknown state (None) stays unknown, so the next pass that can
            # read the coolers still puts manual fans back on auto (CodeRabbit PR #14)
        except Exception as e:      # noqa: BLE001 - best effort; the watchdog covers it
            self._say(f"could not put fans back on auto: {e}")

    def run(self):
        while not self.stop_event.is_set():
            self.run_once()
            self.sleep(1)
        self.restore_auto()


def watchdog_due(heartbeat, now, coolers_manual, stale=15):
    """The helper's watchdog: True only if PC Monitor's loop left the fans manual and then
    stopped beating. No heartbeat, or one the loop wrote when it handed the fans back
    ("manual": false), means the fans are someone else's (GPU Tweak II, the person): the
    watchdog must leave them alone (PCM-GPU-024: it reset GPU Tweak II's manual speed every
    minute)."""
    if not coolers_manual or not isinstance(heartbeat, dict):
        return False
    if heartbeat.get("manual", True) is not True:
        return False
    try:
        return now - float(heartbeat["t"]) > stale
    except (TypeError, KeyError, ValueError):
        return False


