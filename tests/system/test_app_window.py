"""System tests in the real app window: start app.py (pywebview + WebView2) from a temp copy
of the app, with a DevTools port, and drive the real window over CDP. Unlike the browser
tests with a pywebview stand-in, this uses the real window bridge, the real screen size and
real window resizing (ledger family `layout-interaction`, PR #2 follow-up).

Windows only. Needs pywebview, pystray, pillow, psutil and playwright.
"""
import json
import os
import shutil
import subprocess
import sys
import time
import urllib.request

import pytest

if sys.platform != "win32":
    pytest.skip("the app window is Windows-only", allow_module_level=True)
pytest.importorskip("webview")
pytest.importorskip("pystray")

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)
from instances import find_previous  # noqa: E402

PORT, CDP = 8796, 9334
LIVE = "document.getElementById('status').textContent.startsWith('live')"

# the person's saved layout: 1840 px wide, wider than a 1920 px screen at 117 % scaling
WIDE_LAYOUT = {"issues": {"x": 0, "y": 0, "w": 300, "h": None}, "power": {"x": 308, "y": 0, "w": 300, "h": None},
               "net": {"x": 616, "y": 0, "w": 300, "h": None}, "cpu": {"x": 924, "y": 0, "w": 300, "h": None},
               "gpu": {"x": 1232, "y": 0, "w": 300, "h": None}, "mem": {"x": 1540, "y": 0, "w": 300, "h": None},
               "fans": {"x": 924, "y": 158, "w": 300, "h": None}, "temps": {"x": 0, "y": 348, "w": 1840, "h": 402}}


def _cdp_up():
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{CDP}/json", timeout=2) as r:
            return any(t.get("url", "").startswith(f"http://127.0.0.1:{PORT}") for t in json.loads(r.read()))
    except OSError:
        return False


@pytest.fixture(scope="module")
def app_window(tmp_path_factory):
    folder = tmp_path_factory.mktemp("appwin")
    for name in ("app.py", "server.py", "index.html", "instances.py"):
        shutil.copy(os.path.join(ROOT, name), folder)
    with open(folder / "settings.json", "w", encoding="utf-8") as f:
        json.dump({"interval": 1, "hidden": [], "layout": WIDE_LAYOUT, "top_procs": 5, "events_shown": 5,
                   "window": {"x": 40, "y": 40, "width": 1000, "height": 700}}, f)
    env = {**os.environ, "PC_MONITOR_PORT": str(PORT),
           "WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS": f"--remote-debugging-port={CDP}"}
    proc = subprocess.Popen([sys.executable, "app.py"], cwd=folder, env=env)
    end = time.time() + 60
    while not _cdp_up():
        if proc.poll() is not None:
            pytest.fail(f"app.py exited early with code {proc.returncode}")
        if time.time() > end:
            proc.kill()
            pytest.fail("the app window did not open (no DevTools target within 60 s)")
        time.sleep(0.5)
    yield folder
    for p in find_previous(str(folder), os.getpid()):      # the window and its server
        try:
            p.kill()
        except Exception:
            pass
    proc.wait(10)


@pytest.fixture
def page(app_window):
    from playwright.sync_api import sync_playwright
    with sync_playwright() as p:
        b = p.chromium.connect_over_cdp(f"http://127.0.0.1:{CDP}")
        pg = next(pg for ctx in b.contexts for pg in ctx.pages if f":{PORT}/" in pg.url)
        pg.wait_for_function(LIVE, timeout=30000)
        pg.wait_for_function("!!api()", timeout=15000)       # the real pywebview bridge is ready
        pg.wait_for_timeout(1500)                             # let the window fit its cards
        yield pg
        b.close()


def _drag(page, box, dx, dy, release=True):
    x, y = box["x"] + box["width"] / 2, box["y"] + box["height"] / 2
    page.mouse.move(x, y)
    page.mouse.down()
    page.mouse.move(x + dx, y + dy, steps=10)
    if release:
        page.mouse.up()


def test_real_window_cards_fit_the_screen(page):
    width, avail = page.evaluate("[document.getElementById('board').offsetWidth + 2 * PAD, screen.availWidth]")
    assert width <= avail, f"cards are {width}px wide on a {avail}px screen"


def test_real_window_resizes_and_cards_move(page):
    page.click("#bEdit")
    try:
        temps = page.locator('[data-card="temps"]')
        before = temps.bounding_box()
        _drag(page, page.locator('[data-card="temps"] .rs').bounding_box(), 0, -60)
        assert temps.bounding_box()["height"] < before["height"], "graph card resize did nothing"
        for cid in ("power", "net", "fans"):                 # shrinking is limited by the content
            _drag(page, page.locator(f'[data-card="{cid}"] .rs').bounding_box(), -200, -200)
        overflow = page.evaluate("""() => [...document.querySelectorAll('[data-card]')].filter(c => c.offsetParent)
            .filter(c => c.scrollWidth > c.clientWidth + 1 || c.scrollHeight > c.clientHeight + 1).map(c => c.dataset.card)""")
        assert overflow == [], f"cards smaller than their content: {overflow}"

        card = page.locator('[data-card="power"]')
        start = card.bounding_box()
        _drag(page, page.locator('[data-card="power"] h2 .t').bounding_box(), 60, 120, release=False)
        moved = card.bounding_box()
        page.mouse.up()
        assert (moved["x"], moved["y"]) != (start["x"], start["y"]), "card move did nothing"

        g0 = page.evaluate("api().geometry()")
        _drag(page, page.locator("#gripC").bounding_box(), -60, -40)
        page.wait_for_timeout(800)
        g1 = page.evaluate("api().geometry()")
        assert (g1["width"], g1["height"]) != (g0["width"], g0["height"]), f"window did not resize: {g0} -> {g1}"
    finally:
        page.click("#bEdit")
