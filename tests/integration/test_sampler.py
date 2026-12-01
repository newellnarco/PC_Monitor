"""Integration test: run server.py's sampler loop with fake sensor feeds and check
the snapshot it publishes, including issue detection.

Runs in a child process because the sampler is an endless loop that changes
module state."""
import json
import os
import shutil
import subprocess
import sys
import textwrap

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

CHILD = textwrap.dedent("""
    import collections, json, os, sys, threading, time
    sys.path.insert(0, {root!r})
    os.chdir({tmp!r})
    import copy, psutil, server
    sys.path.insert(0, os.path.join({root!r}, "tests"))
    from conftest import FACTORY_SETTINGS
    for name in ("SETTINGS_FILE", "LAST_FILE", "ISSUE_LOG_FILE", "POWER_LOG_FILE", "ACTIVE_FILE"):
        setattr(server, name, os.path.join({tmp!r}, name.lower()))
    # importing server loaded the developer's settings.json: replace all of it with the
    # factory defaults (CodeRabbit PR #9, PCM-ISO-010: saved temp_targets changed the limits)
    server.settings.clear()
    server.settings.update(copy.deepcopy(FACTORY_SETTINGS))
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
    server.readings = server.ReadingsLog(os.path.join({tmp!r}, "readings"))
    threading.Thread(target=server.sampler, daemon=True).start()
    # wait for the slowest condition (net_offline holds 5 s) with a deadline, not a fixed
    # time: a fixed 7.5 s failed under load (ledger PCM-ISO-006)
    end = time.time() + 30
    while time.time() < end:
        with server.lock:
            ids = {{i["id"] for i in server.latest.get("issues", {{}}).get("active", [])}}
            # and five rows already on disk, so exiting can't cut a write short (PR #10 review)
            rdir = os.path.join({tmp!r}, "readings")
            rows = sum(open(os.path.join(rdir, n), encoding="utf-8").read().count(chr(10))
                       for n in os.listdir(rdir)) if os.path.isdir(rdir) else 0
            if "net_offline" in ids and len(server.history) >= 5 and rows >= 5:
                break
        time.sleep(0.2)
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

    # F23: every pass also went to the fsynced readings log, with the live readings
    rows = []
    for name in os.listdir(tmp_path / "readings"):
        with open(tmp_path / "readings" / name, encoding="utf-8") as f:
            rows += [json.loads(x) for x in f]
    assert len(rows) >= 5
    last = rows[-1]
    assert (last["cpu_t"], last["gpu_t"], last["board_t"]) == (85.0, 95.0, 33.0)
    assert last["gpu_w"] == 120.0 and last["gpu_mhz"] == 1500 and last["fans"] == {"CPU Fan": 1100}
    assert last["ups"] is None and last["ups_err"]      # no UPS here: says why
    assert d["power"]["ups_err"] == last["ups_err"]
    # F23: issues are on disk the moment they start
    with open(tmp_path / "active_file", encoding="utf-8") as f:
        assert "power_battery" in json.load(f)


# ---- DESIGN.md F18 (2026-11-30, PCM-READ-008): LibreHardwareMonitor answers a few seconds
# after the server starts. The history must not start with GPU-only rows, or with the ACPI
# zone standing in for the board sensor.
# (CodeRabbit PR #12, PCM-ISO-015) The child runs from its own copy of the app with every
# runtime file in that folder and factory settings, a fake ACPI zone (27.0 °C) distinct from
# the board sensor (38.0 °C), and waits for each phase with a deadline instead of sleeping.
APP_FILES = sorted(n for n in os.listdir(ROOT) if n.endswith((".py", ".ps1")) or n == "index.html")

LATE_LHM_SETUP = textwrap.dedent("""
    import copy, json, os, sys, threading, time
    sys.path.insert(0, {app!r})
    os.chdir({app!r})
    import server
    assert os.path.dirname(os.path.abspath(server.__file__)) == {app!r}
    sys.path.insert(0, os.path.join({root!r}, "tests"))
    from conftest import FACTORY_SETTINGS
    for name in ("SETTINGS_FILE", "LAST_FILE", "ISSUE_LOG_FILE", "POWER_LOG_FILE", "ACTIVE_FILE"):
        setattr(server, name, os.path.join({app!r}, name.lower()))
    server.settings.clear()
    server.settings.update(copy.deepcopy(FACTORY_SETTINGS))

    class FakeZonePdh(server.Pdh):
        # one ACPI thermal zone reading 27.0 C, so a fallback to it is visible
        def expand(self, wildcard):
            return ["fake-zone"] if "Thermal Zone" in wildcard else super().expand(wildcard)
        def add(self, key, path):
            if path != "fake-zone":
                super().add(key, path)
        def get(self, key):
            return 3001.5 if key.startswith("zone") else super().get(key)
    server.Pdh = FakeZonePdh
    far = time.time() + 3600
    server.gpu_state.update(at=far, data={{"name": "Fake GPU", "temp": 45.0, "util": 5.0,
        "fan_pct": 0.0, "mem_used": 1000.0, "mem_total": 8000.0, "power": 20.0, "clock": 300.0}})
    LHM = dict(ok=True, at=far, cpu_temp=55.0,
        temps=[{{"name": "CPU Package", "hw": "Fake CPU", "value": 55.0, "cpu": True}},
               {{"name": "System", "hw": "Board", "value": 38.0, "cpu": False}}], fans=[])

    def wait(cond, what, seconds=20):
        end = time.time() + seconds
        while time.time() < end:
            with server.lock:
                if cond():
                    return
            time.sleep(0.1)
        raise SystemExit("timed out waiting for " + what)
""")

LATE_LHM = LATE_LHM_SETUP + textwrap.dedent("""
    threading.Thread(target=server.sampler, daemon=True).start()
    seen = []
    # two finished passes before LibreHardwareMonitor answers
    wait(lambda: server.latest.get("t") and (seen.append(server.latest["t"]) or len(set(seen)) >= 2),
         "two sampler passes")
    with server.lock:
        early, early_zone = len(server.history), server.latest["temps"]["zone"]
    server.lhm_state.update(**LHM)                                      # it answers
    wait(lambda: len(server.history) >= 3, "three history rows")
    server.lhm_state.update(ok=False, cpu_temp=None, temps=[], fans=[])   # and then drops out
    wait(lambda: server.history and server.history[-1][3] is None, "a row after the dropout")
    with server.lock:
        print(json.dumps({{"early": early, "early_zone": early_zone, "rows": list(server.history)}}))
""")


def _run_child(tmp_path, template):
    app = tmp_path / "app"
    app.mkdir()
    for name in APP_FILES:
        shutil.copy(os.path.join(ROOT, name), app)
    code = template.format(root=ROOT, app=str(app))
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=90)
    assert out.returncode == 0, out.stdout + out.stderr
    return json.loads(out.stdout.strip().splitlines()[-1])


def test_history_rows_start_with_every_sensor(tmp_path):
    res = _run_child(tmp_path, LATE_LHM)
    rows = res["rows"]
    assert res["early"] == 0, "history rows were added before LibreHardwareMonitor answered"
    # PCM-READ-014: the ACPI zone (27.9 °C frozen on the Office PC) is never shown as the board
    assert res["early_zone"] is None, "the ACPI zone was shown as the motherboard temperature"
    first = rows[0]
    assert first[1] == 45.0 and first[2] == 55.0 and first[3] == 38.0, f"first row is missing a sensor: {first}"
    # after LibreHardwareMonitor drops out, the board series shows a gap, never the ACPI zone
    assert rows[-1][3] is None and 27.0 not in {r[3] for r in rows}, rows


# CodeRabbit PR #12 (PCM-READ-009): LibreHardwareMonitor can answer between two reads of its
# state in one sampler pass. Simulated with a state whose "ok" still reads as the old value
# while "at" is already new: the row must not be written half-updated (no CPU, ACPI board).
RACE = LATE_LHM_SETUP + textwrap.dedent("""
    class Answering(dict):
        def __getitem__(self, key):
            return False if key == "ok" else dict.__getitem__(self, key)
    server.lhm_state = Answering(LHM)
    threading.Thread(target=server.sampler, daemon=True).start()
    wait(lambda: len(server.history) >= 2, "two history rows")
    with server.lock:
        print(json.dumps({{"rows": list(server.history)}}))
""")


def test_history_row_uses_one_view_of_librehardwaremonitor(tmp_path):
    rows = _run_child(tmp_path, RACE)["rows"]
    assert all(r[2] == 55.0 and r[3] == 38.0 for r in rows), f"half-updated rows: {rows}"
