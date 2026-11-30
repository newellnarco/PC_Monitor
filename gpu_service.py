"""Server side of the GPU controls (DESIGN.md F20). Not elevated: it reads the card,
saves the person's choice as a request and asks the elevated helper task to apply it."""
import json
import os
import subprocess
import sys
import tempfile
import threading
import time

import gpu_control as g

TASK = "PC Monitor GPU"
GPUTWEAK_TASK = "GPU Tweak II"
DATA_DIR = os.path.join(os.environ.get("ProgramData", r"C:\ProgramData"), "PC Monitor")
HELPER_INSTALLED = os.path.join(os.environ.get("ProgramFiles", r"C:\Program Files"),
                                "PC Monitor", "gpu_helper.py")
QUERY_FAILED = "query failed"      # task_state: schtasks itself failed, nothing is known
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
        self._apply_lock = threading.Lock()
        self.lock_file = os.path.join(data_dir, "gpu_request.lock")
        self._tasks, self._tasks_t = None, 0.0
        self._fan_last = None           # fan setting from the last request read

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

    def _task_list(self, fresh=False):
        """Every scheduled task's state, or None if the listing failed. A listing that worked
        is kept for 10 s (it takes about a second on the Office PC); `fresh` forces a new one."""
        now = time.monotonic()
        if not fresh and self._tasks is not None and now - self._tasks_t < 10:
            return self._tasks
        try:
            out = self.run(g.TASK_QUERY)
        except (OSError, subprocess.SubprocessError):
            return None
        tasks = g.task_states(out.stdout) if out.returncode == 0 else None
        if tasks is None:
            return None
        self._tasks, self._tasks_t = tasks, now
        return self._tasks

    def task_state(self, name, fresh=False):
        """'Ready', 'Running', 'Disabled'..., None only when a listing that worked doesn't
        have the task, or QUERY_FAILED when the listing failed (PCM-READ-005)."""
        tasks = self._task_list(fresh)
        return QUERY_FAILED if tasks is None else tasks.get("\\" + name)

    def _read_json(self, path):
        try:
            with open(path, encoding="utf-8") as f:
                return json.load(f)
        except (OSError, ValueError):
            return None

    def _conflict(self, fresh=False):
        """GPU Tweak II running or starting at logon; `check_failed` when its task could
        not be queried, which blocks changes like a conflict does."""
        gt = self.task_state(GPUTWEAK_TASK, fresh)
        c = g.gputweak_conflict(self.processes(), gt not in (None, "Disabled", QUERY_FAILED))
        c["check_failed"] = gt == QUERY_FAILED
        return c

    def helper_ready(self, fresh=False):
        """Installed and its task exists and is enabled (a Disabled task never runs)."""
        return os.path.exists(self.helper) and self.task_state(TASK, fresh) not in (None, "Disabled", QUERY_FAILED)

    def state(self, power_log=(), psu_since=None):
        lim, now = self.read_card()
        request = self._read_json(self.request_file)
        result = self._read_json(self.result_file)
        st = {"available": lim is not None, "error": None if lim else now,
              "limits": lim, "now": now if lim else None,
              "helper_ready": self.helper_ready(),
              "helper_disabled": self.task_state(TASK) == "Disabled",
              "conflict": self._conflict(),
              "presets": {k: g.PRESETS[k] for k in g.PRESET_ORDER},
              "request": request, "result": result,
              "performance_warning": g.performance_warning(power_log, time.time(), since=psu_since),
              "fans": self.fans.state if self.fans else None}
        return st

    def fan_setting(self):
        """The fan setting the fan loop follows: from the saved request (a preset's fans or
        the manual ones), or None (driver auto) when there is none, it is invalid, or GPU
        Tweak II is running (two programs must not fight over the fans)."""
        # Read under the request lock, like the helper: while a change is being started (or
        # rolled back) the fans keep the last setting instead of following a choice whose
        # start may still fail (PCM-GPU-012).
        try:
            with g.file_lock(self.lock_file, timeout=0.2):
                req = self._read_json(self.request_file)
        except TimeoutError:
            return self._fan_last
        except OSError:                 # the lock can't be opened: back to driver auto
            return None
        self._fan_last = self._fan_from(req)
        return self._fan_last

    def _fan_from(self, req):
        if not isinstance(req, dict):
            return None
        preset = req.get("preset")
        fan = (g.PRESETS.get(preset, {}).get("fan") if isinstance(preset, str) else None) \
            if "preset" in req else req.get("fan")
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
        conflict = self._conflict(fresh=True)
        if conflict["check_failed"]:
            return 409, {"error": "could not check whether GPU Tweak II starts at logon; try again"}
        if any(conflict.values()):
            return 409, {"error": "GPU Tweak II also controls this GPU; turn it off first"}
        if not self.helper_ready():          # the listing just made above
            return 409, {"error": "GPU controls are not enabled yet"}
        request = {"preset": setting["preset"]} if setting["preset"] else {
            k: setting[k] for k in ("power_w", "clock_cap", "fan")}
        # One save at a time (the server is threaded, PCM-GPU-004). The file lock is shared
        # with the helper, which reads the request only while holding it: a helper already
        # running can't read this request until its start is known to have worked, and a
        # failed start puts the previous choice back first (PCM-GPU-002). The task queues,
        # so the newest saved choice is always the one applied last (PCM-GPU-006).
        try:
            with self._apply_lock, g.file_lock(self.lock_file):
                return self._publish_and_start(request)
        except TimeoutError:
            return 503, {"error": "the GPU helper is busy; try again"}

    def _publish_and_start(self, request):
        """Called holding both locks."""
        previous = self._read_bytes(self.request_file)
        self._publish(json.dumps(request).encode())
        try:
            started = self.run(["schtasks", "/Run", "/TN", TASK]).returncode == 0
        except (OSError, subprocess.SubprocessError):
            started = False
        if not started:
            if previous is None:
                os.remove(self.request_file)
            else:
                self._publish(previous)
            return 500, {"error": "the GPU helper task could not be started"}
        return 200, {"request": request}

    @staticmethod
    def _read_bytes(path):
        try:
            with open(path, "rb") as f:
                return f.read()
        except FileNotFoundError:
            return None

    def _publish(self, data):
        """Write the request file atomically through a staging file of its own."""
        d = os.path.dirname(self.request_file)
        os.makedirs(d, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=d, prefix="gpu_request.", suffix=".tmp")
        try:
            with os.fdopen(fd, "wb") as f:
                f.write(data)
            os.replace(tmp, self.request_file)
        except BaseException:
            if os.path.exists(tmp):
                os.remove(tmp)
            raise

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
