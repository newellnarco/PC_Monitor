"""F23 integration: the real server.py (in a temp copy of the app folder, on a spare port)
writes a readings line every second; killed like a power cut and started again, it answers
/api/history with the earlier readings at once and marks the gap in the log."""
import glob
import json
import os
import shutil
import subprocess
import sys
import time
import urllib.request

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
PORT = 8798
BASE = f"http://127.0.0.1:{PORT}"
# everything server.py may import (it imports instances.py since PR #8)
APP_FILES = sorted(n for n in os.listdir(ROOT) if n.endswith((".py", ".ps1")) or n == "index.html")


def start(folder):
    env = {**os.environ, "PC_MONITOR_PORT": str(PORT), "PYTHONUNBUFFERED": "1",
           "PC_MONITOR_SPEEDTEST": "0"}       # no live speed test (PCM-ISO-018)
    return subprocess.Popen([sys.executable, "server.py"], cwd=folder, env=env,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def records(folder):
    out = []
    for p in sorted(glob.glob(os.path.join(folder, "readings", "readings-*.jsonl"))):
        with open(p, encoding="utf-8") as f:
            for line in f:
                try:
                    out.append(json.loads(line))
                except ValueError:
                    pass
    return out


def wait_for(cond, seconds, what):
    end = time.time() + seconds
    while time.time() < end:
        try:
            if cond():
                return
        except OSError:
            pass
        time.sleep(0.3)
    pytest.fail(f"timed out waiting for {what}")


def history():
    with urllib.request.urlopen(BASE + "/api/history", timeout=3) as r:
        return json.loads(r.read())


def test_readings_survive_a_hard_kill_and_reload_into_history(tmp_path):
    for name in APP_FILES:
        shutil.copy(os.path.join(ROOT, name), tmp_path)
    first = start(tmp_path)
    try:
        wait_for(lambda: sum("ev" not in r for r in records(tmp_path)) >= 3, 40,
                 "three readings lines")
    finally:
        first.kill()               # no clean exit, like a power cut
        first.wait(10)
    before = [r for r in records(tmp_path) if "ev" not in r]
    assert records(tmp_path)[0]["ev"] == "start"
    assert {"t", "cpu_t", "gpu_t", "board_t", "cpu_pct", "fans", "ups", "ups_err"} <= set(before[0])
    # a UPS reading, or the reason there is none: never neither (read-status)
    assert all((r["ups"] is None) != (r["ups_err"] is None) for r in before)
    ts = [r["t"] for r in before]
    assert ts == sorted(ts) and ts[-1] - ts[0] >= 1.5

    second = start(tmp_path)
    try:
        wait_for(lambda: history()["t"], 30, "/api/history to answer")
        got = history()["t"]
        assert got[0] <= before[0]["t"] + 0.01, "earlier readings were not reloaded"
        evs = [r.get("ev") for r in records(tmp_path) if "ev" in r]
        assert evs[:3] == ["start", "gap", "start"]
        gap = next(r for r in records(tmp_path) if r.get("ev") == "gap")
        assert gap["from"] == pytest.approx(ts[-1], abs=0.01) and gap["rebooted"] is False
    finally:
        second.kill()
        second.wait(10)
