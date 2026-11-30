"""Elevated GPU helper (DESIGN.md F20). Run by the scheduled task "PC Monitor GPU" from
the copy installed in Program Files (only administrators can change it).

    gpu_helper.py apply   apply the saved request (server asked, or at logon)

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
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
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


def apply(request, run=run):
    """Validate and apply one request. Returns the result record (never raises)."""
    res = {"t": time.time(), "ok": False, "applied": None, "error": None, "steps": []}
    try:
        lim = read_limits(run)
        setting = g.validate(request, lim)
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


def main(argv):
    if argv[1:] != ["apply"]:
        print(__doc__)
        return 2
    try:
        with open(REQUEST_FILE, encoding="utf-8") as f:
            request = json.load(f)
    except FileNotFoundError:
        return 0                        # nothing chosen yet: leave the driver defaults
    except (OSError, ValueError) as e:
        request, err = None, f"request unreadable: {e}"
    res = apply(request) if request is not None else {"t": time.time(), "ok": False,
                                                       "error": err, "steps": []}
    tmp = RESULT_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(res, f)
    os.replace(tmp, RESULT_FILE)
    return 0 if res["ok"] else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
