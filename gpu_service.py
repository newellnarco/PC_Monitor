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
FAN_TASK = "PC Monitor GPU fans"   # the elevated fan loop (PCM-GPU-023)
HELPER_FILES = ("gpu_helper.py", "gpu_control.py", "gpu_fans.py")
FAN_STATE_FRESH = 5.0              # seconds: older fan_state.json means the loop isn't running
FAN_TASK_RETRY = 60.0              # start the fan task at most this often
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

    def __init__(self, data_dir=DATA_DIR, helper=HELPER_INSTALLED, run=_run, processes=None,
                 app_dir=None, read_coolers=None, clock=time.time):
        self.request_file = os.path.join(data_dir, "gpu_request.json")
        self.fan_state_file = os.path.join(data_dir, "fan_state.json")
        self.app_dir = app_dir or os.path.dirname(os.path.abspath(__file__))
        self.read_coolers = read_coolers      # set on Windows with NVIDIA (reads need no rights)
        self.clock = clock
        self._fan_task_started = None
        self.result_file = os.path.join(data_dir, "gpu_result.json")
        self.helper, self.run = helper, run
        self.processes = processes or self._process_names
        self.heartbeat_file = os.path.join(data_dir, "fan_heartbeat.json")
        self.fans = False               # True when this PC has NVAPI fans to show (Windows + NVIDIA)
        self._apply_lock = threading.Lock()
        self.lock_file = os.path.join(data_dir, "gpu_request.lock")
        self._tasks, self._tasks_t = None, 0.0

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

    def helper_current(self):
        """The installed helper files are byte for byte the app's (PCM-GPU-023). An older
        helper lacks the fan loop, so the card offers to update it."""
        installed = os.path.dirname(self.helper)
        for name in HELPER_FILES:
            mine, theirs = (self._read_bytes(os.path.join(d, name)) for d in (self.app_dir, installed))
            if mine is None or mine != theirs:
                return False
        return True

    def start_fan_task(self, force=False):
        """Start the elevated fan loop's task (one instance: a running one ignores this).
        At most once a minute unless `force`. Returns True if it was asked to start."""
        now = self.clock()
        if not force and self._fan_task_started is not None and now - self._fan_task_started < FAN_TASK_RETRY:
            return False
        self._fan_task_started = now
        try:
            return self.run(["schtasks", "/Run", "/TN", FAN_TASK]).returncode == 0
        except (OSError, subprocess.SubprocessError):
            return False

    def fans_state(self, ready=None, current=None):
        """What the card shows about the fans. The server never writes to them: the elevated
        helper's loop does and publishes fan_state.json (PCM-GPU-023, PCM-GPU-018)."""
        st = self._read_json(self.fan_state_file)
        if isinstance(st, dict) and isinstance(st.get("t"), (int, float)) \
                and 0 <= self.clock() - st["t"] < FAN_STATE_FRESH:
            return {k: st.get(k) for k in ("mode", "pct", "hot", "error", "coolers", "temp_error")}
        try:
            coolers = self.read_coolers() if self.read_coolers else []
        except OSError:
            coolers = []
        ready = self.helper_ready() if ready is None else ready
        current = self.helper_current() if current is None else current
        if not ready:
            why = None                  # the card already asks to enable GPU controls
        elif self.setup_needed(ready, current):
            why = "needs the updated GPU helper: click Update GPU controls and approve the Windows prompt"
        elif self.task_state(FAN_TASK) == "Disabled":
            why = "The GPU fan task is turned off in Task Scheduler"
        else:
            self.start_fan_task()
            why = "Starting the GPU fan control…"
        return {"mode": "auto", "pct": None, "hot": False, "error": why, "coolers": coolers,
                "temp_error": None}

    def setup_needed(self, ready, current):
        """The helper is installed but setup must run again: its files are older than the
        app's, or the fan task is missing or can't be listed. The card's message and its
        "Update GPU controls" button both use this, so they always agree (CodeRabbit PR #20)."""
        return bool(ready) and (not current or self.task_state(FAN_TASK) in (None, QUERY_FAILED))

    def state(self, power_log=(), psu_since=None):
        lim, now = self.read_card()
        request = self._read_json(self.request_file)
        result = self._read_json(self.result_file)
        ready, current = self.helper_ready(), self.helper_current()
        st = {"available": lim is not None, "error": None if lim else now,
              "limits": lim, "now": now if lim else None,
              "helper_ready": ready, "helper_current": current,
              "setup_needed": self.setup_needed(ready, current) if self.fans else
              bool(ready) and current is False,
              "helper_disabled": self.task_state(TASK) == "Disabled",
              "conflict": self._conflict(),
              "presets": {k: g.PRESETS[k] for k in g.PRESET_ORDER},
              "request": request, "result": result,
              "performance_warning": g.performance_warning(power_log, time.time(), since=psu_since),
              "fans": self.fans_state(ready, current) if self.fans else None}
        return st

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
        if self.fans:
            self.start_fan_task(force=True)   # follow the new fan choice now (PCM-GPU-023)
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
