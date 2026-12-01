"""Elevated GPU helper (DESIGN.md F20). Run by the scheduled task "PC Monitor GPU" from
the copy installed in Program Files (only administrators can change it).

    gpu_helper.py apply      apply the saved request (server asked, or at logon)
    gpu_helper.py watchdog   every minute: fans manual but their loop stopped -> driver auto
    gpu_helper.py fans       the fan loop, run elevated from logon (PCM-GPU-023)

It trusts nothing in the request: it reads the card's limits itself, validates the
request with gpu_control.validate and runs nvidia-smi with fixed argument lists only.
"""
import json
import os
import subprocess
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import gpu_control as g  # noqa: E402

DATA_DIR = os.path.join(os.environ.get("ProgramData", r"C:\ProgramData"), "PC Monitor")
REQUEST_FILE = os.path.join(DATA_DIR, "gpu_request.json")
RESULT_FILE = os.path.join(DATA_DIR, "gpu_result.json")
HEARTBEAT_FILE = os.path.join(DATA_DIR, "fan_heartbeat.json")
FAN_STATE_FILE = os.path.join(DATA_DIR, "fan_state.json")
LOCK_FILE = os.path.join(DATA_DIR, "gpu_request.lock")
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
GPUTWEAK_TASK = "GPU Tweak II"
LIMIT_FIELDS = "power.min_limit,power.max_limit,power.default_limit,clocks.max.graphics"


def run(args, timeout=20):
    return subprocess.run(args, capture_output=True, text=True, timeout=timeout,
                          creationflags=NO_WINDOW)


def read_limits(run=run):
    out = run(["nvidia-smi", f"--query-gpu={LIMIT_FIELDS}", "--format=csv,noheader,nounits"])
    if out.returncode != 0:
        raise g.Invalid("nvidia-smi could not read the GPU limits")
    f = [x.strip() for x in out.stdout.splitlines()[0].split(",")]
    return g.check_limits(dict(zip(("power_min", "power_max", "power_default", "clock_max"), f)))


def process_names(run=run):
    out = run(["tasklist", "/FO", "CSV", "/NH"])
    if out.returncode != 0:
        raise g.Invalid("could not list running programs to check for GPU Tweak II")
    return [ln.split('","')[0].strip('"') for ln in out.stdout.splitlines() if ln.strip()]


def gputweak_check(run=run):
    """Refuse (g.Invalid) while GPU Tweak II runs or starts at logon. The helper checks this
    itself because it also runs at logon, when the server's check never happened
    (PCM-GPU-001). It uses tasklist, not psutil: the helper runs isolated (python -I)
    and sees only the standard library."""
    names = process_names(run)
    q = run(g.TASK_QUERY)               # all tasks: only a listing that worked proves absence
    tasks = g.task_states(q.stdout) if q.returncode == 0 else None
    if tasks is None:                   # failed, empty or unreadable (PCM-GPU-008, PCM-READ-007)
        raise g.Invalid("could not check whether GPU Tweak II starts at logon; nothing was changed")
    state = tasks.get("\\" + GPUTWEAK_TASK)
    c = g.gputweak_conflict(names, state not in (None, "Disabled"))
    if c["gputweak_running"]:
        raise g.Invalid("GPU Tweak II is running and also controls this GPU; nothing was changed")
    if c["gputweak_autostart"]:
        raise g.Invalid("GPU Tweak II starts at logon and would undo these settings; nothing was changed")


def apply(request, run=run):
    """Validate and apply one request. Returns the result record (never raises)."""
    res = {"t": time.time(), "ok": False, "applied": None, "error": None, "steps": []}
    try:
        lim = read_limits(run)
        setting = g.validate(request, lim)
        gputweak_check(run)
        for cmd in g.nvsmi_commands(setting, lim):
            out = run(cmd)
            res["steps"].append({"cmd": " ".join(cmd[1:]), "rc": out.returncode,
                                 "out": (out.stdout + out.stderr).strip()[-300:]})
            if out.returncode != 0:
                raise g.Invalid(f"nvidia-smi {' '.join(cmd[1:])} failed")
        res.update(ok=True, applied=setting)
    except g.Invalid as e:
        res["error"] = str(e)
    except (OSError, subprocess.SubprocessError, IndexError) as e:
        res["error"] = f"{type(e).__name__}: {e}"
    return res


def watchdog(api_factory=None, heartbeat_file=HEARTBEAT_FILE, now=None, run=run):
    """Put the fans back on driver auto if PC Monitor's loop left them manual and its
    heartbeat went stale (the loop was killed while driving them). Returns True if it did.
    It hands them back once and marks the heartbeat, and it never touches fans while GPU
    Tweak II runs or that can't be checked: manual fans are then someone else's (PCM-GPU-024)."""
    import gpu_fans
    try:
        with open(heartbeat_file, encoding="utf-8") as f:
            beat = json.load(f)
    except (OSError, ValueError):
        return False                    # PC Monitor never drove the fans
    try:
        if g.gputweak_conflict(process_names(run), False)["gputweak_running"]:
            return False
    except (g.Invalid, OSError, subprocess.SubprocessError):
        return False
    api = (api_factory or gpu_fans.Nvapi)()
    manual = any(c["manual"] for c in api.status())
    if not gpu_fans.watchdog_due(beat, time.time() if now is None else now, manual):
        return False
    api.set_level(None)
    tmp = heartbeat_file + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump({**beat, "manual": False}, f)
    os.replace(tmp, heartbeat_file)
    return True


SUSPENDED = {"mode": "suspended"}     # another program owns the fans: no writes at all


def fan_setting_reader(request_file=REQUEST_FILE, lock_file=LOCK_FILE, run=run,
                       clock=time.monotonic):
    """The fan loop's `setting()`: the saved request's fans, read under the request lock like
    `apply_file` (PCM-GPU-012). Driver auto (None) when there is no valid choice or the lock
    can't be opened. SUSPENDED while GPU Tweak II runs or can't be checked: two programs must
    not fight over the fans, so the loop makes no writes at all, not even the heat override
    (CodeRabbit PR #20). While the lock is busy the last setting is kept."""
    last = {"fan": None, "tweak_at": None, "tweak": False}

    def setting():
        now = clock()
        if last["tweak_at"] is None or now - last["tweak_at"] >= 10:
            try:
                last["tweak"] = g.gputweak_conflict(process_names(run), False)["gputweak_running"]
            except (g.Invalid, OSError, subprocess.SubprocessError):
                last["tweak"] = True            # unknown: leave the fans to the driver
            last["tweak_at"] = now
        try:
            with g.file_lock(lock_file, timeout=0.2):
                try:
                    with open(request_file, encoding="utf-8") as f:
                        req = json.load(f)
                except (OSError, ValueError):
                    req = None
        except TimeoutError:
            return SUSPENDED if last["tweak"] else last["fan"]
        except OSError:
            return SUSPENDED if last["tweak"] else None
        last["fan"] = g.fan_from_request(req)
        return SUSPENDED if last["tweak"] else last["fan"]
    return setting


def smi_temp(run=run, every=2.0, clock=time.monotonic):
    """The fan loop's `temp()`: GPU temperature in C from nvidia-smi, read at most every
    `every` seconds; None when the read fails. `temp.error` keeps why the last read failed
    (None once a read works), so the page can say the fans run at 100 % because the
    temperature can't be read (CodeRabbit PR #20, read-status)."""
    cache = {"at": None, "temp": None}

    def temp():
        now = clock()
        if cache["at"] is None or now - cache["at"] >= every:
            cache["at"] = now
            try:
                out = run(["nvidia-smi", "--query-gpu=temperature.gpu", "--format=csv,noheader,nounits"])
                if out.returncode != 0:
                    raise ValueError(f"nvidia-smi exited with {out.returncode}")
                cache["temp"], temp.error = float(out.stdout.splitlines()[0]), None
            except (OSError, subprocess.SubprocessError, IndexError, ValueError) as e:
                cache["temp"] = None
                temp.error = f"could not read the GPU temperature ({type(e).__name__}: {e})"[:200]
        return cache["temp"]
    temp.error = None
    return temp


def fan_loop(api_factory=None, run=run, sleep=time.sleep):
    """The elevated fan loop (PCM-GPU-023). Returns only if stopped."""
    import gpu_fans
    loop = gpu_fans.FanLoop(api_factory or gpu_fans.Nvapi, fan_setting_reader(run=run),
                            smi_temp(run=run), HEARTBEAT_FILE, sleep=sleep,
                            state_file=FAN_STATE_FILE)
    loop.run()
    return loop


def main(argv):
    if argv[1:] == ["fans"]:
        os.makedirs(DATA_DIR, exist_ok=True)
        fan_loop()
        return 0
    if argv[1:] == ["watchdog"]:
        try:
            watchdog()
        except OSError:
            return 1                    # no NVIDIA GPU / NVAPI: nothing to guard
        return 0
    if argv[1:] != ["apply"]:
        print(__doc__)
        return 2
    return apply_file(REQUEST_FILE, RESULT_FILE)


def apply_file(request_file, result_file, run=run, lock_file=None):
    """Apply the saved request and write the result. Exit code 0 when applied or when
    nothing was chosen yet. Whatever parses (even JSON null) goes to apply(), which refuses
    what is not a valid request; only a file that can't be read or parsed is reported as
    unreadable (PCM-INPUT-003). The request is read holding the lock the server holds while it
    publishes a request and starts this task (PCM-GPU-002)."""
    lock_file = lock_file or os.path.join(os.path.dirname(request_file), "gpu_request.lock")
    try:
        with g.file_lock(lock_file), open(request_file, encoding="utf-8") as f:
            request = json.load(f)
    except FileNotFoundError:
        return 0                        # nothing chosen yet: leave the driver defaults
    except (OSError, ValueError) as e:      # TimeoutError (lock) is an OSError too
        res = {"t": time.time(), "ok": False, "applied": None,
               "error": f"request unreadable: {e}", "steps": []}
    else:
        res = apply(request, run)
    tmp = result_file + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(res, f)
    os.replace(tmp, result_file)
    return 0 if res["ok"] else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
