"""System tests: run the real server.py and drive the dashboard in a browser,
both as a plain web page and as the app window (with a stand-in for pywebview's
window API, recording what the page asks the window to do).

Needs playwright. Uses the installed Chrome by default; set PW_CHANNEL="" for
Playwright's bundled Chromium, or PW_EXECUTABLE to a browser path.
"""
import json
import os
import shutil
import socket
import subprocess
import sys
import time
import urllib.request

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
BASE = "http://127.0.0.1:8765"
CARDS = ("issues", "power", "net", "cpu", "gpu", "mem", "fans", "temps")

FAKE_PYWEBVIEW = """
window.__calls = [];
const rec = (name, ret) => (...a) => { window.__calls.push([name, ...a]); return Promise.resolve(ret); };
window.pywebview = {api: {
  geometry: () => Promise.resolve({x: 10, y: 10, width: 1200, height: 900}),
  resize: rec('resize'), set_bounds: rec('set_bounds'), toggle_maximize: rec('toggle_maximize', true),
  minimize: rec('minimize'), restore: rec('restore'), close: rec('close')}};
window.addEventListener('load', () => window.dispatchEvent(new Event('pywebviewready')));
"""


def _get(path):
    with urllib.request.urlopen(BASE + path, timeout=5) as r:
        return json.loads(r.read())


def _post(path, body):
    req = urllib.request.Request(BASE + path, data=json.dumps(body).encode(), method="POST",
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=5) as r:
        return json.loads(r.read())


@pytest.fixture(scope="module")
def server(tmp_path_factory):
    with socket.socket() as s:
        if s.connect_ex(("127.0.0.1", 8765)) == 0:
            msg = "port 8765 is already in use; stop the other server (PC Monitor?) and rerun"
            if os.environ.get("CI"):
                pytest.fail(msg)       # never test someone else's server in CI
            pytest.skip(msg)
    run_dir = tmp_path_factory.mktemp("app")
    for name in ("server.py", "index.html"):
        shutil.copy(os.path.join(ROOT, name), run_dir)
    proc = subprocess.Popen([sys.executable, "server.py"], cwd=run_dir,
                            env={**os.environ, "PYTHONUNBUFFERED": "1"})
    end = time.time() + 30
    while True:
        if proc.poll() is not None:
            pytest.fail(f"server.py exited early with code {proc.returncode}")
        try:
            _get("/api/settings")
            break
        except OSError:
            if time.time() > end:
                proc.kill()
                pytest.fail("server.py did not answer on port 8765")
            time.sleep(0.5)
    yield run_dir
    proc.terminate()
    proc.wait(10)


@pytest.fixture(scope="module")
def browser():
    from playwright.sync_api import sync_playwright
    exe = os.environ.get("PW_EXECUTABLE") or None
    channel = None if exe else (os.environ.get("PW_CHANNEL", "chrome") or None)
    with sync_playwright() as p:
        b = p.chromium.launch(channel=channel, executable_path=exe)
        yield b
        b.close()


@pytest.fixture
def open_page(server, browser):
    """open_page(app=False) -> page that is already live; script errors fail the test."""
    pages, errors = [], []

    def opener(app=False):
        ctx = browser.new_context(viewport={"width": 1400, "height": 1000})
        if app:
            ctx.add_init_script(FAKE_PYWEBVIEW)
        page = ctx.new_page()
        page.on("pageerror", lambda e: errors.append(str(e)))
        # errors the page catches itself are only visible if it logs them
        page.on("console", lambda m: m.type == "error" and not m.text.startswith(
            "Failed to load resource") and errors.append("console.error: " + m.text))
        page.goto(BASE + ("/?app=1" if app else "/"))
        wait_live(page, errors)
        pages.append(ctx)
        return page
    yield opener
    for ctx in pages:
        ctx.close()
    assert not errors, f"script errors on the page: {errors}"


def saving(page):
    """Context manager: wait for the page's settings POST to finish and succeed."""
    return page.expect_response(
        lambda r: r.url.endswith("/api/settings") and r.request.method == "POST")


def wait_live(page, errors):
    try:
        page.wait_for_function(
            "document.getElementById('status').textContent.startsWith('live')", timeout=20000)
    except Exception:
        pytest.fail(f"page never went live; status shows {page.text_content('#status')!r}; "
                    f"script errors: {errors}")


@pytest.fixture
def restore_settings(server):
    before = _get("/api/settings")
    yield
    _post("/api/settings", {k: before[k] for k in
                            ("interval", "hidden", "layout", "top_procs", "events_shown")})


# ------------------------------------------------------------------ tests
def test_server_api_is_up(server):
    end = time.time() + 15            # the sampler publishes after its first tick
    while not (now := _get("/api/now")) and time.time() < end:
        time.sleep(0.5)
    assert {"cpu", "mem", "net", "issues"} <= now.keys()


@pytest.mark.parametrize("app", [False, True], ids=["browser", "app-window"])
def test_page_goes_live_and_renders_every_card(open_page, app):
    page = open_page(app=app)
    for cid in CARDS:
        card = page.locator(f'[data-card="{cid}"]')
        assert card.is_visible(), f"{cid} card not shown"
        box = card.bounding_box()
        assert box["width"] >= 250 and box["height"] > 30, f"{cid} card collapsed: {box}"
    assert page.text_content("#host").strip()
    for cid in ("cpu", "mem", "net"):
        assert any(ch.isdigit() for ch in page.inner_text(f"#{cid}")), f"{cid} card has no numbers"
    # the temperature graph collects samples
    page.wait_for_function("parseInt(document.getElementById('span').textContent) >= 2",
                           timeout=10000)


def test_status_turns_red_when_server_stops_answering(open_page):
    page = open_page()
    page.route("**/api/now", lambda route: route.abort())
    page.wait_for_function(
        "document.getElementById('status').textContent === 'monitor server not responding'",
        timeout=10000)
    page.unroute("**/api/now")
    page.wait_for_function(
        "document.getElementById('status').textContent.startsWith('live')", timeout=10000)


def test_dropdowns_save_settings(open_page, restore_settings):
    page = open_page()
    for sel, val in (("#interval", "5"), ("#topprocs", "10"), ("#evshown", "3")):
        with saving(page) as resp:
            page.select_option(sel, val)
        assert resp.value.ok
    s = _get("/api/settings")
    assert (s["interval"], s["top_procs"], s["events_shown"]) == (5, 10, 3)
    page.reload()
    page.wait_for_function("document.getElementById('interval').value === '5'", timeout=10000)
    assert page.input_value("#topprocs") == "10" and page.input_value("#evshown") == "3"


def test_hide_card_save_and_show_again(open_page, restore_settings):
    page = open_page(app=True)
    page.click("#bEdit")
    page.locator('[data-card="gpu"] .hidebtn').click()
    assert not page.locator('[data-card="gpu"]').is_visible()
    with saving(page) as resp:
        page.click("#bSave")
    assert resp.value.ok
    s = _get("/api/settings")
    assert s["hidden"] == ["gpu"]
    assert s["window"] == {"x": 10, "y": 10, "width": 1200, "height": 900}

    page.reload()
    page.wait_for_function("document.getElementById('status').textContent.startsWith('live')")
    assert not page.locator('[data-card="gpu"]').is_visible()
    page.click("#bEdit")
    page.click('#hiddenlist [data-id="gpu"]')
    assert page.locator('[data-card="gpu"]').is_visible()
    with saving(page) as resp:
        page.click("#bSave")
    assert resp.value.ok
    assert _get("/api/settings")["hidden"] == []


def test_app_menu_buttons_call_the_window(open_page):
    page = open_page(app=True)
    page.click("#bMin")
    page.click("#bMax")
    page.click("#bExit")
    names = [c[0] for c in page.evaluate("window.__calls")]
    assert {"minimize", "toggle_maximize", "close"} <= set(names)


def test_page_helpers(open_page):
    page = open_page()
    r = page.evaluate("""() => ({
        n: [n(null), n(3.456, 1)], F: [F(0), F(100), F(null)],
        color: [tempColor(null), tempColor(150), tempColor(160), tempColor(177)],
        mbps: [mbps(null), mbps(250.4), mbps(12.34), mbps(1.234)], rate: rate(1e6),
        dur: [dur(600), dur(3900)], esc: esc('<a href="x">&')})""")
    assert r["n"] == ["–", "3.5"]
    assert r["F"] == [32, 212, None]
    assert r["color"] == ["var(--dim)", "var(--text)", "var(--warn)", "var(--bad)"]
    assert r["mbps"] == ["–", "250", "12.3", "1.23"] and r["rate"] == "8.00"
    assert r["dur"] == ["10 min", "1 h 5 min"]
    assert r["esc"] == "&lt;a href=&quot;x&quot;&gt;&amp;"
