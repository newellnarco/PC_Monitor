"""Start server.py, check its API, then load the dashboard in a real browser and
make sure the page goes live (leaves "connecting...") without script errors.

Run from the repo root:  python ci/smoke_test.py
Needs psutil and playwright. Uses the installed Chrome by default; set
PW_CHANNEL="" for Playwright's bundled Chromium, or PW_EXECUTABLE to a browser path.
"""
import json
import os
import subprocess
import sys
import time
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BASE = "http://127.0.0.1:8765"


def get(path):
    with urllib.request.urlopen(BASE + path, timeout=5) as r:
        return r.status, r.read()


def wait_for_server(proc, seconds=30):
    end = time.time() + seconds
    while time.time() < end:
        if proc.poll() is not None:
            sys.exit(f"server.py exited early with code {proc.returncode}")
        try:
            get("/api/settings")
            return
        except OSError:
            time.sleep(0.5)
    sys.exit("server.py did not answer on port 8765")


def check_api():
    status, body = get("/")
    assert status == 200 and b"<script" in body, "index page not served"
    settings = json.loads(get("/api/settings")[1])
    assert "interval" in settings, f"unexpected /api/settings: {settings}"
    hist = json.loads(get("/api/history")[1])
    assert {"t", "gpu", "cpu", "zone"} <= hist.keys(), "unexpected /api/history"
    end = time.time() + 15            # sampler fills /api/now after its first tick
    while time.time() < end:
        now = json.loads(get("/api/now")[1])
        if now:
            print("/api/now keys:", ", ".join(sorted(now)))
            return
        time.sleep(0.5)
    sys.exit("/api/now stayed empty")


def check_page():
    from playwright.sync_api import sync_playwright

    channel = os.environ.get("PW_CHANNEL", "chrome") or None
    exe = os.environ.get("PW_EXECUTABLE") or None
    errors = []
    with sync_playwright() as p:
        browser = p.chromium.launch(channel=None if exe else channel, executable_path=exe)
        page = browser.new_page()
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.goto(BASE + "/")
        try:
            page.wait_for_function(
                "document.getElementById('status').textContent.startsWith('live')",
                timeout=20000)
        except Exception:
            status = page.text_content("#status")
            browser.close()
            sys.exit(f"Page never went live; status shows {status!r}. Script errors: {errors}")
        print("page status:", page.text_content("#status"))
        page.wait_for_timeout(3000)    # let a few more updates run
        browser.close()
    if errors:
        sys.exit("Script errors on the page:\n" + "\n".join(errors))


def main():
    env = {**os.environ, "PYTHONUNBUFFERED": "1"}
    proc = subprocess.Popen([sys.executable, "server.py"], cwd=ROOT, env=env)
    try:
        wait_for_server(proc)
        check_api()
        check_page()
    finally:
        proc.terminate()
        proc.wait(10)
    print("Smoke test passed")


if __name__ == "__main__":
    main()
