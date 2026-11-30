"""Integration test: run server.py's sampler loop with fake sensor feeds and check
the snapshot it publishes, including issue detection.

Runs in a child process because the sampler is an endless loop that changes
module state."""
import json
import os
import subprocess
import sys
import textwrap

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

CHILD = textwrap.dedent("""
    import collections, json, os, sys, threading, time
    sys.path.insert(0, {root!r})
    os.chdir({tmp!r})
    import psutil, server
    for name in ("SETTINGS_FILE", "LAST_FILE", "ISSUE_LOG_FILE", "POWER_LOG_FILE"):
        setattr(server, name, os.path.join({tmp!r}, name.lower()))
    # importing server loaded the developer's settings.json: use known values instead
    server.settings.update(interval=1, hidden=[], window=None, layout=None,
                           top_procs=5, events_shown=5)
    far = time.time() + 3600          # keep the fake feeds "fresh"
    Bat = collections.namedtuple("Bat", "percent secsleft power_plugged")
    psutil.sensors_battery = lambda: Bat(20.0, 1200, False)
    server.gpu_state.update(at=far, data={{"name": "Fake GPU", "temp": 95.0, "util": 50.0,
        "fan_pct": 40.0, "mem_used": 1000.0, "mem_total": 8000.0, "power": 120.0,
        "clock": 1500.0}})
    server.lhm_state.update(ok=True, at=far, cpu_temp=85.0,
        temps=[{{"name": "CPU Package", "hw": "Fake CPU", "value": 85.0, "cpu": True}},
               {{"name": "System", "hw": "Board", "value": 33.0, "cpu": False}}],
        fans=[{{"name": "CPU Fan", "hw": "Board", "rpm": 1100.0}}])
    server.net_state.update(online=False, latency_ms=None, at=far)
    threading.Thread(target=server.sampler, daemon=True).start()
    time.sleep(7.5)
    with server.lock:
        print(json.dumps({{"latest": server.latest, "history": len(server.history)}}))
""")


def test_sampler_snapshot_and_issues(tmp_path):
    code = CHILD.format(root=ROOT, tmp=str(tmp_path))
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True,
                         timeout=60)
    assert out.returncode == 0, out.stderr
    res = json.loads(out.stdout.strip().splitlines()[-1])
    d = res["latest"]
    assert res["history"] >= 5

    assert set(d) >= {"t", "host", "cpu", "gpu", "mem", "fans", "temps", "net", "power", "issues"}
    assert d["mobo"] == {"status": "loading"}        # F17: read once by board_loop, not started here
    assert d["temps"] == {"gpu": 95.0, "cpu": 85.0, "zone": 33.0}   # board sensor beats ACPI
    assert d["cpu"]["threads"] >= 1 and 0 <= d["cpu"]["usage"] <= 100
    assert 0 < d["mem"]["percent"] <= 100 and d["mem"]["total"] > 0
    assert d["power"]["has_battery"] and d["power"]["percent"] == 20.0
    assert d["fans"][0]["name"] == "CPU Fan"
    assert {"name": "GPU fan", "hw": "Fake GPU", "rpm": None, "pct": 40.0} in d["fans"]

    active = {i["id"]: i for i in d["issues"]["active"]}
    assert active["power_battery"]["sev"] == "error"
    assert active["power_low"]["sev"] == "warn"
    assert active["gpu_temp"]["sev"] == "error"          # > 90 °C
    assert active["cpu_temp"]["sev"] == "warn"           # 80-95 °C
    assert "203 °F" in active["gpu_temp"]["msg"]
    assert active["net_offline"]["sev"] == "error"       # held 5 s
    assert "board_sensors" not in active
    sevs = [i["sev"] for i in d["issues"]["active"]]
    assert sevs == sorted(sevs, key=["error", "warn", "info"].index)

    with open(tmp_path / "last_file", encoding="utf-8") as f:
        black_box = json.load(f)
    assert black_box["cpu"] == 85.0 and black_box["gpu"] == 95.0


# ---- DESIGN.md F18 (2026-11-30, PCM-READ-003): LibreHardwareMonitor answers a few seconds
# after the server starts. The history must not start with GPU-only rows, or with the ACPI
# zone standing in for the board sensor.
LATE_LHM = textwrap.dedent("""
    import json, os, sys, threading, time
    sys.path.insert(0, {root!r})
    os.chdir({tmp!r})
    import server
    for name in ("SETTINGS_FILE", "LAST_FILE", "ISSUE_LOG_FILE", "POWER_LOG_FILE"):
        setattr(server, name, os.path.join({tmp!r}, name.lower()))
    server.settings.update(interval=1, hidden=[], window=None, layout=None,
                           top_procs=5, events_shown=5)
    far = time.time() + 3600
    server.gpu_state.update(at=far, data={{"name": "Fake GPU", "temp": 45.0, "util": 5.0,
        "fan_pct": 0.0, "mem_used": 1000.0, "mem_total": 8000.0, "power": 20.0, "clock": 300.0}})
    threading.Thread(target=server.sampler, daemon=True).start()
    time.sleep(3.2)                   # LibreHardwareMonitor answers late
    with server.lock:
        early = len(server.history)
    server.lhm_state.update(ok=True, at=far, cpu_temp=55.0,
        temps=[{{"name": "CPU Package", "hw": "Fake CPU", "value": 55.0, "cpu": True}},
               {{"name": "System", "hw": "Board", "value": 38.0, "cpu": False}}], fans=[])
    time.sleep(3.5)
    server.lhm_state.update(ok=False, cpu_temp=None, temps=[], fans=[])   # and then drops out
    time.sleep(2.2)
    with server.lock:
        print(json.dumps({{"early": early, "rows": list(server.history)}}))
""")


def test_history_rows_start_with_every_sensor(tmp_path):
    code = LATE_LHM.format(root=ROOT, tmp=str(tmp_path))
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=60)
    assert out.returncode == 0, out.stderr
    res = json.loads(out.stdout.strip().splitlines()[-1])
    rows = res["rows"]
    assert res["early"] == 0, "history rows were added before LibreHardwareMonitor answered"
    assert len(rows) >= 3, rows
    first = rows[0]
    assert first[1] == 45.0 and first[2] == 55.0 and first[3] == 38.0, f"first row is missing a sensor: {first}"
    # after LibreHardwareMonitor drops out, the board series shows a gap, never the ACPI zone
    assert {r[3] for r in rows} <= {38.0, None}, rows
