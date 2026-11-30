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
        fans={fans})
    server.net_state.update(online=False, latency_ms=None, at=far)
    threading.Thread(target=server.sampler, daemon=True).start()
    time.sleep(7.5)
    with server.lock:
        print(json.dumps({{"latest": server.latest, "history": len(server.history)}}))
""")


def _run_sampler(tmp_path, fans):
    code = CHILD.format(root=ROOT, tmp=str(tmp_path), fans=repr(fans))
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True,
                         timeout=60)
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout.strip().splitlines()[-1])


def test_sampler_snapshot_and_issues(tmp_path):
    res = _run_sampler(tmp_path, [{"name": "CPU Fan", "hw": "Board", "rpm": 1100.0}])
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


def test_sampler_flags_swapped_pump_and_cpu_fan(tmp_path):
    """F20: the 2026-11-29 readings (pump header 1,623 RPM, CPU fan header 3,183 RPM)."""
    res = _run_sampler(tmp_path, [{"name": "Pump Fan", "hw": "Board", "rpm": 1623.0},
                                  {"name": "CPU Fan", "hw": "Board", "rpm": 3183.0},
                                  {"name": "System Fan #1", "hw": "Board", "rpm": 900.0}])
    d = res["latest"]
    fans = {f["name"]: f for f in d["fans"]}
    assert fans["Pump Fan"]["level"] == "warn" and fans["Pump Fan"]["expected"] == "2,000–4,800 RPM"
    assert fans["CPU Fan"]["level"] == "warn" and fans["CPU Fan"]["expected"] == "200–2,500 RPM"
    assert "level" not in fans["System Fan #1"]
    assert d["fans_swapped"] is True
    active = {i["id"]: i for i in d["issues"]["active"]}
    assert active["fans_swapped"]["sev"] == "warn"
