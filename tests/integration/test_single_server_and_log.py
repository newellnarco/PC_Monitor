"""Integration tests that run server.py as a real process (in a temp copy of the
app folder, on a spare port): only one server per port, and debug.log."""
import json
import os
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
# Everything the app runs from its folder: every root .py module (server.py imports
# the others) and the page. Listing files by hand missed new modules (PCM-ISO-008).
APP_FILES = sorted(n for n in os.listdir(ROOT) if n.endswith((".py", ".ps1")) or n == "index.html")
PORT = 8799
BASE = f"http://127.0.0.1:{PORT}"


def start(folder):
    env = {**os.environ, "PC_MONITOR_PORT": str(PORT), "PYTHONUNBUFFERED": "1",
           "PC_MONITOR_SPEEDTEST": "0"}       # no live speed test (PCM-ISO-018)
    return subprocess.Popen([sys.executable, "server.py"], cwd=folder, env=env,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def app_copy(tmp_path_factory):
    d = tmp_path_factory.mktemp("app")
    for name in APP_FILES:
        shutil.copy(os.path.join(ROOT, name), d)
    return d


def read_log(folder):
    p = os.path.join(folder, "debug.log")
    return open(p, encoding="utf-8").read() if os.path.exists(p) else ""


def wait_for_log(folder, text, seconds=10):
    end = time.time() + seconds
    while time.time() < end and text not in read_log(folder):
        time.sleep(0.2)
    return text in read_log(folder)


def post(path, body, origin=BASE):
    req = urllib.request.Request(BASE + path, data=json.dumps(body).encode(), method="POST",
                                 headers={"Content-Type": "application/json", "Origin": origin})
    with urllib.request.urlopen(req, timeout=5) as r:
        return r.status


@pytest.fixture(scope="module")
def running(tmp_path_factory):
    folder = app_copy(tmp_path_factory)
    proc = start(folder)
    end = time.time() + 30
    while True:
        if proc.poll() is not None:
            pytest.fail(f"server.py exited early with code {proc.returncode}: {read_log(folder)}")
        try:
            urllib.request.urlopen(BASE + "/api/settings", timeout=2).read()
            break
        except OSError:
            if time.time() > end:
                proc.kill()
                pytest.fail("server.py did not start")
            time.sleep(0.3)
    yield folder
    proc.terminate()
    proc.wait(10)


def test_second_server_on_the_same_port_refuses_to_start(running, tmp_path_factory):
    """Family page-startup: two servers sharing a port answer requests at random,
    so a page can be served by a stale or half-started copy."""
    other = app_copy(tmp_path_factory)
    proc = start(other)
    try:
        code = proc.wait(20)
    except subprocess.TimeoutExpired:
        proc.kill()
        pytest.fail("a second server kept running on a port that was already in use")
    assert code != 0
    assert "already in use" in read_log(other)


def test_server_start_is_logged(running):
    assert wait_for_log(running, "server starting")


def test_page_messages_reach_debug_log(running):
    assert post("/api/log", {"level": "error", "msg": "integration-marker"}) == 200
    assert wait_for_log(running, "page ERROR integration-marker"), read_log(running)


def test_log_endpoint_refuses_other_sites(running):
    with pytest.raises(urllib.error.HTTPError) as e:
        post("/api/log", {"msg": "x"}, origin="http://evil.example")
    assert e.value.code == 403
