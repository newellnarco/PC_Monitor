"""Server side of the GPU controls (DESIGN.md F20). Not elevated: it reads the card,
saves the person's choice as a request and asks the elevated helper task to apply it."""
import json
import os
import subprocess
import sys
import time

import gpu_control as g

TASK = "PC Monitor GPU"
GPUTWEAK_TASK = "GPU Tweak II"
DATA_DIR = os.path.join(os.environ.get("ProgramData", r"C:\ProgramData"), "PC Monitor")
HELPER_INSTALLED = os.path.join(os.environ.get("ProgramFiles", r"C:\Program Files"),
                                "PC Monitor", "gpu_helper.py")
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
NOW_FIELDS = "power.limit,power.min_limit,power.max_limit,power.default_limit,clocks.max.graphics"


def _run(args, timeout=20):
    return subprocess.run(args, capture_output=True, text=True, timeout=timeout,
                          creationflags=NO_WINDOW)


class GpuService:
    """All outside calls go through `run` and `processes` so tests can fake them."""

    def __init__(self, data_dir=DATA_DIR, helper=HELPER_INSTALLED, run=_run, processes=None):
        self.request_file = os.path.join(data_dir, "gpu_request.json")
        self.result_file = os.path.join(data_dir, "gpu_result.json")
        self.helper, self.run = helper, run
        self.processes = processes or self._process_names
        self.heartbeat_file = os.path.join(data_dir, "fan_heartbeat.json")
        self._tweak_checked, self._tweak_running = 0.0, False
        self.fans = None                # FanLoop, when fan control runs (Windows + NVIDIA)

    @staticmethod
    def _process_names():
        import psutil
        return [p.info["name"] for p in psutil.process_iter(["name"])]

    def read_card(self):
        """(limits, now) from nvidia-smi, or (None, error text)."""
        try:
            out = self.run(["nvidia-smi", f"--query-gpu={NOW_FIELDS}", "--format=csv,noheader,nounits"])
            if out.returncode != 0:
                return None, "nvidia-smi could not read the GPU"
            f = [x.strip() for x in out.stdout.splitlines()[0].split(",")]
            lim = g.check_limits(dict(zip(("power_min", "power_max", "power_default", "clock_max"), f[1:])))
            return lim, {"power_limit": float(f[0])}
        except FileNotFoundError:
            return None, "no NVIDIA GPU tools on this PC"
        except (OSError, subprocess.SubprocessError, IndexError, ValueError) as e:
            return None, f"GPU read failed: {e}"

    def task_state(self, name):
        """'Ready', 'Running', 'Disabled'..., or None if the task doesn't exist."""
        try:
            out = self.run(["schtasks", "/Query", "/TN", name, "/FO", "CSV", "/NH"])
        except (OSError, subprocess.SubprocessError):
            return None
        if out.returncode != 0 or not out.stdout.strip():
            return None
        return out.stdout.strip().splitlines()[-1].split('","')[-1].strip('"')

    def _read_json(self, path):
        try:
            with open(path, encoding="utf-8") as f:
                return json.load(f)
        except (OSError, ValueError):
            return None

    def state(self, power_log=()):
        lim, now = self.read_card()
        gt = self.task_state(GPUTWEAK_TASK)
        request = self._read_json(self.request_file)
        result = self._read_json(self.result_file)
        st = {"available": lim is not None, "error": None if lim else now,
              "limits": lim, "now": now if lim else None,
              "helper_ready": os.path.exists(self.helper) and self.task_state(TASK) is not None,
              "conflict": g.gputweak_conflict(self.processes(), gt not in (None, "Disabled")),
              "presets": {k: g.PRESETS[k] for k in g.PRESET_ORDER},
              "request": request, "result": result,
              "performance_warning": g.performance_warning(power_log, time.time()),
              "fans": self.fans.state if self.fans else None}
        return st

    def fan_setting(self):
        """The fan setting the fan loop follows: from the saved request (a preset's fans or
        the manual ones), or None (driver auto) when there is none, it is invalid, or GPU
        Tweak II is running (two programs must not fight over the fans)."""
        req = self._read_json(self.request_file)
        if not isinstance(req, dict):
            return None
        fan = g.PRESETS.get(req.get("preset"), {}).get("fan") if "preset" in req else req.get("fan")
        try:
            fan = g.validate_fan(fan)
        except g.Invalid:
            return None
        now = time.time()
        if now - self._tweak_checked > 10:
            self._tweak_running = g.gputweak_conflict(self.processes(), False)["gputweak_running"]
            self._tweak_checked = now
        return None if self._tweak_running else fan

    def apply(self, body):
        """Validate, save the request and start the helper. Returns (status, payload)."""
        lim, now = self.read_card()
        if lim is None:
            return 409, {"error": now}
        try:
            setting = g.validate(body, lim)
        except g.Invalid as e:
            return 400, {"error": str(e)}
        conflict = g.gputweak_conflict(self.processes(), self.task_state(GPUTWEAK_TASK) not in (None, "Disabled"))
        if any(conflict.values()):
            return 409, {"error": "GPU Tweak II also controls this GPU; turn it off first"}
        if not (os.path.exists(self.helper) and self.task_state(TASK) is not None):
            return 409, {"error": "GPU controls are not enabled yet"}
        request = {"preset": setting["preset"]} if setting["preset"] else {
            k: setting[k] for k in ("power_w", "clock_cap", "fan")}
        os.makedirs(os.path.dirname(self.request_file), exist_ok=True)
        tmp = self.request_file + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(request, f)
        os.replace(tmp, self.request_file)
        out = self.run(["schtasks", "/Run", "/TN", TASK])
        if out.returncode != 0:
            return 500, {"error": "the GPU helper task could not be started"}
        return 200, {"request": request}

    def setup(self, app_dir):
        """Start the one-time elevated setup (shows a Windows approval prompt)."""
        pythonw = os.path.join(os.path.dirname(sys.executable), "pythonw.exe")
        user = f"{os.environ.get('USERDOMAIN', '')}\\{os.environ.get('USERNAME', '')}"
        script = os.path.join(app_dir, "gpu_setup.ps1")
        inner = (f"-NoProfile -ExecutionPolicy Bypass -File \"{script}\" -Source \"{app_dir}\" "
                 f"-Pythonw \"{pythonw}\" -User \"{user}\"")
        out = self.run(["powershell", "-NoProfile", "-Command",
                        "Start-Process powershell -Verb RunAs -WindowStyle Hidden -ArgumentList "
                        + "'" + inner.replace("'", "''") + "'"], timeout=120)
        return 200 if out.returncode == 0 else 500, {"started": out.returncode == 0}
