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
PORT = int(os.environ.get("PC_MONITOR_PORT", 8765))   # set to test beside a running install
BASE = f"http://127.0.0.1:{PORT}"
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

# Like the real pywebview: window.pywebview.api exists from the start but its
# methods are attached a moment after the page loads, then pywebviewready fires.
FAKE_PYWEBVIEW_LATE = FAKE_PYWEBVIEW.replace("window.pywebview = {api: {", "const __api = {").replace(
    "close: rec('close')}};", "close: rec('close')}; window.pywebview = {api: {}};").replace(
    "window.addEventListener('load', () => window.dispatchEvent(new Event('pywebviewready')));",
    "window.addEventListener('load', () => setTimeout(() => { Object.assign(window.pywebview.api, __api);"
    " window.dispatchEvent(new Event('pywebviewready')); }, 700));")
MODES = {"browser": (False, None), "app-window": (True, FAKE_PYWEBVIEW),
         "app-window-late-bridge": (True, FAKE_PYWEBVIEW_LATE)}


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
        if s.connect_ex(("127.0.0.1", PORT)) == 0:
            msg = (f"port {PORT} is already in use; stop the other server (PC Monitor?) "
                   "or set PC_MONITOR_PORT, and rerun")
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
                pytest.fail(f"server.py did not answer on port {PORT}")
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
    """open_page(app=False, bridge=None, setup=None) -> page that is already live; script
    errors fail the test. setup(page) runs before the page loads (e.g. to add routes)."""
    pages, errors = [], []

    def opener(app=False, bridge=None, setup=None):
        ctx = browser.new_context(viewport={"width": 1400, "height": 1000})
        if app:
            ctx.add_init_script(bridge or FAKE_PYWEBVIEW)
        page = ctx.new_page()
        page.on("pageerror", lambda e: errors.append(str(e)))
        # errors the page catches itself are only visible if it logs them
        page.on("console", lambda m: m.type == "error" and not m.text.startswith(
            "Failed to load resource") and errors.append("console.error: " + m.text))
        if setup:
            setup(page)
        page.goto(BASE + ("/?app=1" if app else "/"))
        wait_live(page, errors)
        pages.append(ctx)
        return page
    opener.errors = errors       # a test that causes errors on purpose may remove the expected ones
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


@pytest.mark.parametrize("mode", list(MODES))
def test_page_goes_live_and_renders_every_card(open_page, mode):
    app, bridge = MODES[mode]
    page = open_page(app=app, bridge=bridge)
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
    assert page.evaluate("window.__pmStarted === true")


# ---- family page-startup: the page must reach "live" (or recover and say why in debug.log)
def _log_text(run_dir):
    p = os.path.join(run_dir, "debug.log")
    return open(p, encoding="utf-8").read() if os.path.exists(p) else ""


def _wait_for_log(run_dir, text, seconds=10):
    end = time.time() + seconds
    while time.time() < end and text not in _log_text(run_dir):
        time.sleep(0.2)
    return text in _log_text(run_dir)


@pytest.mark.parametrize("mode", list(MODES))
def test_page_recovers_when_its_main_script_never_arrives(browser, server, mode):
    """The first load is cut off before the main script, as a stalled download
    would be (seen on the PC: readyState still "loading" after 6 s). The page must
    log it and reload itself into a live view instead of sitting on "connecting..."."""
    app, bridge = MODES[mode]
    loads = []

    def cut_first_load(route):
        loads.append(1)
        if len(loads) > 1:
            return route.continue_()            # later loads come straight from the server
        with open(os.path.join(server, "index.html"), encoding="utf-8") as f:
            html = f.read()
        route.fulfill(status=200, content_type="text/html; charset=utf-8",
                      body=html[:html.rindex("<script>")])

    ctx = browser.new_context()
    errors = []
    try:
        if app:
            ctx.add_init_script(bridge)
        page = ctx.new_page()
        page.on("pageerror", lambda e: errors.append(str(e)))
        url = BASE + ("/?app=1" if app else "/")
        page.route(url, cut_first_load)
        page.goto(url, wait_until="commit")      # the page reloads itself, so don't wait for "load"
        wait_live(page, errors)
    finally:
        ctx.close()
    assert len(loads) >= 2, "page did not reload itself"
    assert _wait_for_log(server, "main script had not started"), _log_text(server)


@pytest.mark.parametrize("missing", ["gpu", "mem", "ups", "lhm"])
def test_page_goes_live_when_a_reading_is_missing(open_page, missing):
    """No NVIDIA card, no UPS, no LibreHardwareMonitor, or a server without the
    Memory section must not stop the page from rendering."""
    change = {"gpu": lambda d: d.update(gpu=None), "mem": lambda d: d.pop("mem", None),
              "ups": lambda d: d["power"].update(ups=None),
              "lhm": lambda d: d.update(lhm=False, fans=[], extra_temps=[])}[missing]

    def alter(route):
        resp = route.fetch()
        data = json.loads(resp.text())
        if data:
            change(data)
        route.fulfill(response=resp, body=json.dumps(data))

    open_page(app=True, setup=lambda page: page.route(BASE + "/api/now", alter))


def test_startup_script_error_is_written_to_debug_log(server, browser):
    """If the page script throws while starting, the cause lands in debug.log."""
    ctx = browser.new_context()
    page = ctx.new_page()

    def broken(route):
        resp = route.fetch()
        route.fulfill(response=resp, body=resp.text().replace(
            "const SERIES = [", "undefinedFunctionForTest(); const SERIES = [", 1))

    page.route(BASE + "/", broken)
    page.goto(BASE + "/")
    try:
        assert _wait_for_log(server, "undefinedFunctionForTest"), _log_text(server)
    finally:
        ctx.close()


def test_status_turns_red_when_server_stops_answering(open_page):
    page = open_page()
    page.route("**/api/now", lambda route: route.abort())
    page.wait_for_function(
        "document.getElementById('status').textContent === 'monitor server not responding'",
        timeout=10000)
    page.unroute("**/api/now")
    page.wait_for_function(
        "document.getElementById('status').textContent.startsWith('live')", timeout=10000)
    # the page must report the failed updates (they reach debug.log); they are expected here
    reported = [e for e in open_page.errors if "update failed" in e]
    assert reported, "the page did not report its failed updates"
    for e in reported:
        open_page.errors.remove(e)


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


# ---- family layout-interaction: cards and the window must stay draggable and resizable
SMALL_SCREEN = {"width": 1000, "height": 700}


def _many_events(route):
    """Make the Events card long, as on a PC with a busy event log."""
    resp = route.fetch()
    data = json.loads(resp.text())
    if data:
        data["issues"]["events"] = [{"t": data["t"] - i * 60, "cat": "Power", "sev": "warn",
                                     "msg": f"test event {i}"} for i in range(20)]
    route.fulfill(response=resp, body=json.dumps(data))


@pytest.fixture
def crowded_app(server, browser, restore_settings):
    """App window on a small screen whose cards cannot all fit."""
    _post("/api/settings", {"events_shown": 20, "top_procs": 20, "layout": None, "hidden": []})
    ctx = browser.new_context(viewport=SMALL_SCREEN, screen=SMALL_SCREEN)
    ctx.add_init_script(FAKE_PYWEBVIEW)
    page = ctx.new_page()
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.route(BASE + "/api/now", _many_events)
    page.goto(BASE + "/?app=1")
    wait_live(page, errors)
    page.wait_for_timeout(1500)            # a few updates, so the layout has settled
    yield page
    ctx.close()
    assert not errors, f"script errors on the page: {errors}"


def test_automatic_layout_is_never_wider_than_the_screen(crowded_app):
    page = crowded_app
    width, avail = page.evaluate("[document.getElementById('board').offsetWidth + 2 * PAD, screen.availWidth]")
    assert width <= avail, f"cards are {width}px wide on a {avail}px screen"


def _drag(page, box, dx, dy, release=True):
    page.mouse.move(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
    page.mouse.down()
    page.mouse.move(box["x"] + box["width"] / 2 + dx, box["y"] + box["height"] / 2 + dy, steps=8)
    if release:
        page.mouse.up()


def test_cards_and_window_can_be_dragged_and_resized_when_cards_overflow(crowded_app):
    page = crowded_app
    page.click("#bEdit")

    cpu = page.locator('[data-card="cpu"]')
    before = cpu.bounding_box()
    # the layout already sticks out (too tall for the screen), so growing a card is refused,
    # but making it smaller, which brings the layout back towards fitting, must work
    _drag(page, page.locator('[data-card="cpu"] .rs').bounding_box(), -60, -20)
    after = cpu.bounding_box()
    assert after["width"] < before["width"], f"card resize was refused: {before} -> {after}"

    power = page.locator('[data-card="power"]')
    start = power.bounding_box()
    _drag(page, page.locator('[data-card="power"] h2 .t').bounding_box(), 120, 60, release=False)
    moved = power.bounding_box()
    page.mouse.up()
    assert (moved["x"], moved["y"]) != (start["x"], start["y"]), "card move was refused"

    page.evaluate("window.__calls = []")
    _drag(page, page.locator("#gripC").bounding_box(), -80, 0)
    widths = [c[3] for c in page.evaluate("window.__calls") if c[0] == "set_bounds"]
    avail = page.evaluate("screen.availWidth * (window.devicePixelRatio || 1)")
    assert widths and min(widths) < avail, f"window could not be made narrower than the screen: {widths}"


def test_page_goes_live_when_startup_requests_never_answer(open_page):
    """CodeRabbit PR #2: /api/settings and /api/history are awaited before updates start.
    If the server accepts them but never answers, the page must still go live."""
    def hang(route):
        pass                                  # never answered

    open_page(app=True, setup=lambda page: (page.route(BASE + "/api/settings", hang),
                                            page.route(BASE + "/api/history", hang)))
