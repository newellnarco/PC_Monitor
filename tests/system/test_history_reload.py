"""F23 system test: a server started on a folder that already holds an hour of saved
readings (as after a power cut) shows them on the temperature chart as soon as the page
goes live, with no wait for new samples. Own port, so it never meets the live app."""
import json
import os
import shutil
import subprocess
import sys
import time
import urllib.request

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
PORT = 8797
BASE = f"http://127.0.0.1:{PORT}"
# everything server.py may import (it imports instances.py since PR #8)
APP_FILES = sorted(n for n in os.listdir(ROOT) if n.endswith((".py", ".ps1")) or n == "index.html")


@pytest.fixture
def seeded_server(tmp_path):
    for name in APP_FILES:
        shutil.copy(os.path.join(ROOT, name), tmp_path)
    now = time.time()
    by_day = {}
    for i in range(3600, 0, -5):                       # the hour before, every 5 s
        t = now - i
        day = time.strftime("%Y-%m-%d", time.localtime(t))
        by_day.setdefault(day, []).append(json.dumps(
            {"t": round(t, 2), "cpu_t": 55.0, "gpu_t": 45.0, "board_t": 35.0}))
    os.makedirs(tmp_path / "readings")
    for day, rows in by_day.items():
        (tmp_path / "readings" / f"readings-{day}.jsonl").write_text(
            "\n".join(rows) + "\n", encoding="utf-8")
    env = {**os.environ, "PC_MONITOR_PORT": str(PORT), "PYTHONUNBUFFERED": "1",
           "PC_MONITOR_SPEEDTEST": "0"}       # no live speed test (PCM-ISO-018)
    proc = subprocess.Popen([sys.executable, "server.py"], cwd=tmp_path, env=env)
    try:
        end = time.time() + 30
        while True:
            if proc.poll() is not None:
                pytest.fail(f"server.py exited early with code {proc.returncode}")
            try:
                urllib.request.urlopen(BASE + "/api/settings", timeout=2).read()
                break
            except OSError:
                if time.time() > end:
                    pytest.fail("server.py did not answer")
                time.sleep(0.3)
        yield now
    finally:
        proc.kill()
        proc.wait(10)


def test_saved_readings_are_on_the_chart_when_the_page_goes_live(seeded_server):
    from playwright.sync_api import sync_playwright
    exe = os.environ.get("PW_EXECUTABLE") or None
    channel = None if exe else (os.environ.get("PW_CHANNEL", "chrome") or None)
    errors = []
    with sync_playwright() as p:
        b = p.chromium.launch(channel=channel, executable_path=exe)
        try:
            page = b.new_page(viewport={"width": 1400, "height": 1000})
            page.on("pageerror", lambda e: errors.append(str(e)))
            page.goto(BASE + "/")
            page.wait_for_function(
                "document.getElementById('status').textContent.startsWith('live')", timeout=20000)
            # the charts actually plot the saved points, not only hold them (PR #10 review)
            page.wait_for_function("charts.every(c => c.drawn && c.drawn.n > 100)", timeout=10000)
            got = page.evaluate("({n: hist.t.length, first: hist.t[0],"
                                " cpu: hist.cpu.filter(v => v != null).length})")
        finally:
            b.close()
    assert not errors, errors
    assert got["n"] >= 700 and got["cpu"] >= 700          # 720 saved rows, plus any new ones
    assert got["first"] == pytest.approx(seeded_server - 3600, abs=6)
