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
# Everything the app runs from its folder: every root .py module (server.py imports
# the others) and the page. Listing files by hand missed new modules (PCM-ISO-008).
APP_FILES = sorted(n for n in os.listdir(ROOT) if n.endswith((".py", ".ps1")) or n == "index.html")
PORT = int(os.environ.get("PC_MONITOR_PORT", 8765))   # set to test beside a running install
BASE = f"http://127.0.0.1:{PORT}"
TEMP_CARDS = ("temp_gpu", "temp_cpu", "temp_board")     # DESIGN.md F18 (was one "temps" card)
CARDS = ("issues", "power", "net", "cpu", "gpu", "gpuctl", "mem", "fans", "mobo", "rgb") + TEMP_CARDS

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
    for name in APP_FILES:
        shutil.copy(os.path.join(ROOT, name), run_dir)
    with socket.socket() as s:            # a port nothing listens on: no real OpenRGB (F24)
        s.bind(("127.0.0.1", 0))
        no_openrgb = str(s.getsockname()[1])
    proc = subprocess.Popen([sys.executable, "server.py"], cwd=run_dir,
                            env={**os.environ, "PYTHONUNBUFFERED": "1",
                                 "PC_MONITOR_OPENRGB_PORT": no_openrgb,
                                 "PC_MONITOR_SPEEDTEST": "0"})   # PCM-ISO-018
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
                            ("interval", "hidden", "layout", "top_procs", "events_shown", "fan_ranges", "temp_targets")})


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
    # (2026-11-30) each of the three cards says how much time it shows (DESIGN.md F18)
    page.wait_for_function("hist.t.length >= 2 && [...document.querySelectorAll('.card.graph .win')]"
                           ".filter(e => /last \\d/.test(e.textContent)).length === 3", timeout=10000)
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


@pytest.mark.parametrize("missing", ["gpu", "mem", "ups", "lhm", "mobo"])
def test_page_goes_live_when_a_reading_is_missing(open_page, missing):
    """No NVIDIA card, no UPS, no LibreHardwareMonitor, or a server without the
    Memory section must not stop the page from rendering."""
    change = {"gpu": lambda d: d.update(gpu=None), "mem": lambda d: d.pop("mem", None),
              "ups": lambda d: d["power"].update(ups=None),
              "lhm": lambda d: d.update(lhm=False, fans=[], extra_temps=[]),
              "mobo": lambda d: d.pop("mobo", None)}[missing]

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
    for sel, val in (("[data-card=temp_gpu] .interval", "5"), ("#topprocs", "10"), ("#evshown", "3")):
        with saving(page) as resp:
            page.select_option(sel, val)
        assert resp.value.ok
    s = _get("/api/settings")
    assert (s["interval"], s["top_procs"], s["events_shown"]) == (5, 10, 3)
    page.reload()
    page.wait_for_function("[...document.querySelectorAll('.interval')].every(s => s.value === '5')",
                           timeout=10000)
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
    try:
        resp = route.fetch()
    except Exception:              # the page closed while this request was in flight
        return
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

# Counts the page's completed updates (each one rewrites the status line), so a test can wait
# for real layout passes instead of a timer (CodeRabbit PR #6).
COUNT_UPDATES = """() => { window.__updates = 0;
  new MutationObserver(() => window.__updates++).observe(document.getElementById('status'),
    {childList: true, characterData: true, subtree: true}); }"""


def wait_updates(page, n=2, timeout=10000):
    page.wait_for_function(f"window.__updates >= {n}", timeout=timeout)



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
    # (2026-11-29, follow-up) cards can no longer be made smaller than their content, so the
    # resize checked here is the graph card's height, which may shrink down to TEMP_MIN_H
    temps = page.locator('[data-card="temp_cpu"]')      # (2026-11-30) one of the three graph cards
    t0 = temps.bounding_box()
    page.locator('[data-card="temp_cpu"] .rs').scroll_into_view_if_needed()     # the window scrolls here
    t0 = temps.bounding_box()
    _drag(page, page.locator('[data-card="temp_cpu"] .rs').bounding_box(), 0, 60)
    t1 = temps.bounding_box()
    assert t1["height"] > t0["height"], f"graph card resize was refused: {t0} -> {t1}"
    assert cpu.bounding_box()["width"] >= before["width"]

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


# The person's real saved layout (PR #2 follow-up): 1840 px wide, saved before the automatic
# layout was capped to the screen.
WIDE_LAYOUT = {"issues": {"x": 0, "y": 0, "w": 300, "h": None}, "power": {"x": 308, "y": 0, "w": 300, "h": None},
               "net": {"x": 616, "y": 0, "w": 300, "h": None}, "cpu": {"x": 924, "y": 0, "w": 300, "h": None},
               "gpu": {"x": 1232, "y": 0, "w": 300, "h": None}, "mem": {"x": 1540, "y": 0, "w": 300, "h": None},
               "fans": {"x": 924, "y": 158, "w": 300, "h": None}, "temps": {"x": 0, "y": 348, "w": 1840, "h": 402}}


def test_saved_layout_wider_than_the_screen_is_replaced(server, browser, restore_settings):
    """A saved layout that doesn't fit the screen must not lock the window at full-screen size
    with cards cut off: the page switches to the automatic layout and the window can shrink."""
    _post("/api/settings", {"layout": WIDE_LAYOUT, "hidden": []})
    ctx = browser.new_context(viewport=SMALL_SCREEN, screen=SMALL_SCREEN)
    ctx.add_init_script(FAKE_PYWEBVIEW)
    page = ctx.new_page()
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    try:
        page.goto(BASE + "/?app=1")
        wait_live(page, errors)
        page.wait_for_function("document.getElementById('board').offsetWidth + 2 * PAD <= screen.availWidth", timeout=10000)
        width, avail = page.evaluate("[document.getElementById('board').offsetWidth + 2 * PAD, screen.availWidth]")
        assert width <= avail, f"saved layout kept: cards are {width}px wide on a {avail}px screen"
        assert page.evaluate("prefs.layout") is None
        # the person couldn't resize the temperature card: its corner was off the right edge
        page.click("#bEdit")
        for cid in TEMP_CARDS:          # (2026-11-30) the old "temps" entry became three cards
            box = page.locator(f'[data-card="{cid}"] .rs').bounding_box()
            assert box["x"] + box["width"] <= page.evaluate("innerWidth"), f"{cid} resize corner off screen: {box}"
        page.click("#bEdit")
        page.evaluate("window.__calls = []")
        _drag(page, page.locator("#gripC").bounding_box(), -80, 0)
        widths = [c[3] for c in page.evaluate("window.__calls") if c[0] == "set_bounds"]
        assert widths and min(widths) < avail * page.evaluate("devicePixelRatio"), widths
    finally:
        ctx.close()
    assert not errors, errors


# ---- family layout-interaction: a card is never smaller than its content (no scrollbars,
# no overlapping numbers), at any size the person can choose (follow-up to PR #2).
NO_OVERFLOW = """() => {
  const bad = [], cards = [...document.querySelectorAll('[data-card]')].filter(c => c.offsetParent);
  for (const c of cards) {
    const id = c.dataset.card;
    if (c.scrollHeight > c.clientHeight + 1) bad.push(id + ': content cut off at the bottom');
    for (const e of c.querySelectorAll('*')) {          // a scrollbar inside a card
      const o = getComputedStyle(e);
      if (e.id !== 'recent' && /auto|scroll/.test(o.overflowY + o.overflowX) &&
          (e.scrollHeight > e.clientHeight + 1 || e.scrollWidth > e.clientWidth + 1))
        bad.push(id + ': scrollbar on ' + (e.id || e.className || e.tagName));
    }
    for (const e of c.querySelectorAll('.big'))      // numbers clipped or running into each other
      if (e.scrollWidth > e.clientWidth + 1) bad.push(id + ': number clipped "' + e.textContent + '"');
  }
  return bad;
}"""
TINY = {cid: {"x": i * 160, "y": 0, "w": 150, "h": 40} for i, cid in enumerate(
    ("issues", "power", "net", "cpu", "gpu", "mem", "fans", "mobo"))}
for i, cid in enumerate(("temp_gpu", "temp_cpu", "temp_board")):     # was one "temps" card
    TINY[cid] = {"x": i * 160, "y": 400, "w": 150, "h": 60}


def test_cards_never_get_smaller_than_their_content(open_page, restore_settings):
    page = open_page(app=True)
    page.click("#bEdit")
    for cid in CARDS:
        page.locator(f'[data-card="{cid}"] .rs').scroll_into_view_if_needed()
        _drag(page, page.locator(f'[data-card="{cid}"] .rs').bounding_box(), -250, -250)
    page.wait_for_function(NO_OVERFLOW.replace('return bad;', 'return bad.length === 0;'), timeout=10000)
    assert page.evaluate(NO_OVERFLOW) == []
    widths = page.evaluate("[...document.querySelectorAll('[data-card]')].map(c => c.offsetWidth)")
    assert min(widths) >= 300, widths
    for cid in TEMP_CARDS:
        assert page.locator(f'[data-card="{cid}"]').bounding_box()["height"] >= 240, cid


def test_saved_layout_with_tiny_cards_is_shown_in_full(server, browser, restore_settings):
    """A layout saved while cards could be shrunk below their content (the person's screenshot:
    scrollbars, overlapping numbers) must display every card in full, and a card whose
    content grows (a longer Events list) grows with it."""
    _post("/api/settings", {"layout": TINY, "hidden": [], "events_shown": 20})
    ctx = browser.new_context(viewport={"width": 1400, "height": 1000})
    ctx.add_init_script(FAKE_PYWEBVIEW)
    page = ctx.new_page()
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.route(BASE + "/api/now", _many_events)
    try:
        page.goto(BASE + "/?app=1")
        wait_live(page, errors)
        page.wait_for_function("document.querySelector('[data-card=issues]').offsetHeight > 200 && document.querySelectorAll('#recent .issue').length >= 20", timeout=15000)
        assert page.evaluate(NO_OVERFLOW) == []
        assert page.locator('[data-card="issues"]').bounding_box()["height"] > 200
    finally:
        ctx.close()
    assert not errors, errors


@pytest.mark.parametrize("cid", TEMP_CARDS)
def test_graph_card_resizes(open_page, restore_settings, cid):
    """The person couldn't resize the temperature card: its resize corner was under the graph.
    (2026-11-30) Checked for each of the three temperature cards."""
    page = open_page(app=True)
    page.click("#bEdit")
    page.locator(f'[data-card="{cid}"] .rs').scroll_into_view_if_needed()
    corner = page.locator(f'[data-card="{cid}"] .rs').bounding_box()
    hit = page.evaluate("([x, y]) => document.elementFromPoint(x, y).className", [corner["x"] + 8, corner["y"] + 8])
    assert hit == "rs", f"the resize corner is covered by {hit!r}"
    t0 = page.locator(f'[data-card="{cid}"]').bounding_box()
    _drag(page, corner, 0, 60)
    t1 = page.locator(f'[data-card="{cid}"]').bounding_box()
    assert t1["height"] > t0["height"], f"{t0} -> {t1}"
    page.locator(f'[data-card="{cid}"] .rs').scroll_into_view_if_needed()
    _drag(page, page.locator(f'[data-card="{cid}"] .rs').bounding_box(), 0, -40)
    t2 = page.locator(f'[data-card="{cid}"]').bounding_box()
    assert t2["height"] < t1["height"], f"{t1} -> {t2}"


# ---- family layout-interaction: moves land where they are dropped (PCM-LAYOUT-004)
def _card_top(page, cid):
    return page.evaluate(f"document.querySelector('[data-card={cid}]').offsetTop")


def test_card_dropped_in_open_space_stays_put(open_page, restore_settings):
    page = open_page(app=True)
    page.click("#bEdit")
    y0 = _card_top(page, "power")
    page.evaluate(COUNT_UPDATES)
    _drag(page, page.locator('[data-card="power"] h2 .t').bounding_box(), 0, 250)
    wait_updates(page)            # two completed 1-second updates after the drop
    y1 = _card_top(page, "power")
    assert abs(y1 - (y0 + 250)) <= 15, f"card snapped back: top {y0} -> {y1}"


def test_card_dragged_past_the_edge_stops_at_it(open_page, restore_settings):
    """A move past the screen edge used to be refused outright ("won't let me at all");
    it now stops at the edge."""
    page = open_page(app=True)
    page.click("#bEdit")
    x0 = page.evaluate("document.querySelector('[data-card=issues]').offsetLeft")
    _drag(page, page.locator('[data-card="issues"] h2 .t').bounding_box(), 3000, 0)
    x1, w, avail = page.evaluate("""[document.querySelector('[data-card=issues]').offsetLeft,
        document.querySelector('[data-card=issues]').offsetWidth, screen.availWidth]""")
    assert x1 > x0, "the move was refused"
    assert x1 + w + 2 * 14 <= avail + 10, f"card went past the screen edge: x {x1} + w {w} on {avail}"



def test_fan_rows_show_the_name_only(open_page):
    """The person: the fan name already says what it is; the "· motherboard" / "· video card"
    suffix only cut names off ("Pump Fan · motherbo…")."""
    def fans(route):
        try:
            resp = route.fetch()
        except Exception:
            return
        data = json.loads(resp.text())
        if data:
            data["fans"] = [{"name": "CPU Fan", "hw": "MSI MS-7D19", "rpm": 3180, "pct": None},
                            {"name": "Pump Fan", "hw": "MSI MS-7D19", "rpm": 1620, "pct": None},
                            {"name": "GPU Fan 1", "hw": "NVIDIA GeForce RTX 3090 Ti", "rpm": 0, "pct": 0}]
        route.fulfill(response=resp, body=json.dumps(data))

    page = open_page(app=True, setup=lambda pg: pg.route(BASE + "/api/now", fans))
    page.wait_for_function("document.querySelectorAll('#fans td:first-child').length >= 3", timeout=10000)
    cells = page.evaluate("""[...document.querySelectorAll('#fans td:first-child')].map(td =>
        [td.textContent, td.scrollWidth > td.clientWidth + 1])""")
    assert [c[0] for c in cells] == ["CPU Fan", "Pump Fan", "GPU Fan 1"], cells
    assert not any(c[1] for c in cells), f"fan names cut off: {cells}"



# ---- F21: pump and CPU fan speeds colored against their expected ranges
def test_fan_level_helper(open_page):
    page = open_page()
    r = page.evaluate("""() => {
        const pump = [2000, 2600, 4200, 6000], cpu = [1, 400, 2200, 2800];
        return {kind: ['Pump Fan', 'CPU Fan', 'cpu fan', 'System Fan #1', 'GPU Fan 1'].map(fanKind),
                pump: [0, 1600, 1999, 2000, 2599, 2600, 3270, 4200, 4201, 6000, 6001, null].map(v => fanLevel(v, pump)),
                cpu: [0, 1, 399, 400, 1580, 2200, 2201, 2800, 2801, 3200].map(v => fanLevel(v, cpu))};
    }""")
    assert r["kind"] == ["pump", "cpu_fan", "cpu_fan", None, None]
    assert r["pump"] == ["bad", "bad", "bad", "warn", "warn", "ok", "ok", "ok", "warn", "warn", "bad", None]
    assert r["cpu"] == ["bad", "warn", "warn", "ok", "ok", "ok", "warn", "warn", "bad", "bad"]


def _fans_route(fans, ranges=None):
    def alter(route):
        try:
            resp = route.fetch()
        except Exception:          # the page closed while this request was in flight
            return
        data = json.loads(resp.text())
        if data:
            if route.request.url.endswith("/api/settings"):
                if ranges is not None:
                    data["fan_ranges"] = ranges
            else:
                data["fans"] = fans
        route.fulfill(response=resp, body=json.dumps(data))

    def setup(page):
        page.route(BASE + "/api/now", alter)
        page.route(BASE + "/api/settings", alter)
    return setup


def _fan_colors(page):
    return page.evaluate("""Object.fromEntries([...document.querySelectorAll('#fans tr')].map(tr =>
        [tr.cells[0].textContent.trim(), tr.dataset.level || null]))""")


MB = "MSI MS-7D19"
GPU_FAN = {"name": "GPU Fan 1", "hw": "NVIDIA GeForce RTX 3090 Ti", "rpm": 1200, "pct": 40}


@pytest.mark.parametrize("pump, cpu, want, swapped", [
    (1600, 3200, {"Pump Fan": "bad", "CPU Fan": "bad"}, True),     # the cables on each other's headers
    (3270, 1580, {"Pump Fan": "ok", "CPU Fan": "ok"}, False),      # after the person fixed them
    (0, 1580, {"Pump Fan": "bad", "CPU Fan": "ok"}, False),        # stalled pump
    (2300, 1580, {"Pump Fan": "warn", "CPU Fan": "ok"}, False),    # slow pump
    (3270, 0, {"Pump Fan": "ok", "CPU Fan": "bad"}, False),        # stopped CPU fan
    (0, 3200, {"Pump Fan": "bad", "CPU Fan": "bad"}, False),       # stopped pump: its own event, not "swapped"
])
def test_fan_colors(open_page, pump, cpu, want, swapped):
    """The person: red, yellow and green for the CPU and pump fan numbers "would have told me
    right away" that the pump and radiator fan cables were swapped."""
    fans = [{"name": "CPU Fan", "hw": MB, "rpm": cpu, "pct": None},
            {"name": "Pump Fan", "hw": MB, "rpm": pump, "pct": None}, GPU_FAN]
    page = open_page(app=True, setup=_fans_route(fans))
    page.wait_for_function("document.querySelectorAll('#fans tr').length >= 3", timeout=10000)
    assert _fan_colors(page) == {**want, "GPU Fan 1": None}
    colors = page.evaluate("""Object.fromEntries([...document.querySelectorAll('#fans tr[data-level]')].map(tr =>
        [tr.dataset.level, getComputedStyle(tr.cells[1]).color]))""")
    expect = {"ok": "rgb(63, 185, 80)", "warn": "rgb(210, 153, 34)", "bad": "rgb(248, 81, 73)"}
    for level, color in colors.items():
        assert color == expect[level], f"{level} value shown in {color}"
    tip = page.get_attribute('#fans tr[data-level] td.r', 'title')
    assert tip and tip.startswith("expected "), tip
    assert (page.locator("#fanswap").count() == 1) == swapped
    if swapped:
        assert "CPU_FAN" in page.inner_text("#fanswap") and "PUMP_FAN" in page.inner_text("#fanswap")


def test_fan_colors_follow_saved_ranges(open_page):
    fans = [{"name": "CPU Fan", "hw": MB, "rpm": 1580, "pct": None},
            {"name": "Pump Fan", "hw": MB, "rpm": 3270, "pct": None}]
    ranges = {"pump": [3500, 4000, 5000, 6000], "cpu_fan": [1, 400, 1500, 2800]}
    page = open_page(setup=_fans_route(fans, ranges))
    page.wait_for_function("document.querySelectorAll('#fans tr[data-level]').length === 2", timeout=10000)
    assert _fan_colors(page) == {"CPU Fan": "warn", "Pump Fan": "bad"}
    assert page.get_attribute('#fans tr[data-level=bad] td.r', 'title') == "expected 4,000 to 5,000 RPM"


def test_video_card_vram_tile(open_page):
    """The person: VRAM first in the second row as used/total, room for "24.0/24.0", and no
    duplicate footer line. Checked with the widest values."""
    def full(route):
        try:
            resp = route.fetch()
        except Exception:
            return
        data = json.loads(resp.text())
        if data:
            data["gpu"] = {"name": "NVIDIA GeForce RTX 3090 Ti", "temp": 100, "util": 100, "fan_pct": 100,
                           "mem_used": 24576, "mem_total": 24576, "power": 450, "clock": 2100}
            data["fans"] = [{"name": "GPU Fan 1", "hw": "NVIDIA GeForce RTX 3090 Ti", "rpm": 3500, "pct": 100}]
            data["extra_temps"] = [{"name": "GPU Hot Spot", "hw": "nvidia", "value": 100},
                                   {"name": "GPU Memory Junction", "hw": "nvidia", "value": 100}]
        route.fulfill(response=resp, body=json.dumps(data))

    page = open_page(app=True, setup=lambda pg: pg.route(BASE + "/api/now", full))
    page.wait_for_function("document.querySelectorAll('#gpu .stats').length === 2", timeout=10000)
    labels = page.evaluate("[...document.querySelectorAll('#gpu .stats')[1].querySelectorAll('.lbl')].map(e => e.textContent)")
    assert labels[0].startswith("VRAM"), labels
    vram = page.evaluate("document.querySelectorAll('#gpu .stats')[1].querySelector('.big').textContent")
    assert vram == "24.0/24.0", vram
    clipped = page.evaluate("""[...document.querySelectorAll('#gpu .big')].filter(e =>
        e.scrollWidth > e.clientWidth + 1).map(e => e.textContent)""")
    assert clipped == [], f"values cut off: {clipped}"
    assert "fan duty" not in page.inner_text("#gpu"), "duplicate footer line still shown"
    assert page.locator("#gpu .bar").count() == 1



def test_network_tiles_fit_four_digit_speeds(open_page):
    """PCM-LAYOUT-017: a 1.8 Gb/s line measured "1788", which did not fit the Max down tile
    of a 300 px network card. Every network tile is checked with the widest realistic values
    (a 2.5 Gb link at full speed both ways)."""
    page = open_page(setup=lambda pg: pg.route(BASE + "/api/now", _fast_net()))
    _check_four_digit_net(page)


def test_network_tiles_fit_four_digit_speeds_in_a_crowded_layout(crowded_app):
    """CodeRabbit PR #18: the same four-digit check on a small screen with long lists."""
    page = crowded_app
    page.route(BASE + "/api/now", _fast_net(many_events=True))    # newest route wins
    _check_four_digit_net(page)


def _fast_net(many_events=False):
    """/api/now route: the widest realistic network values (a 2.5 Gb link at full speed both
    ways, speed test 2488.6 / 1788.4 Mb/s), so no test depends on the real line (PCM-ISO-018)."""
    def fast(route):
        try:
            resp = route.fetch()
        except Exception:              # the page closed while this request was in flight
            return
        data = json.loads(resp.text())
        if data:
            data["net"].update(down=312.5e6, up=312.5e6)
            data["net"]["speed"] = dict(data["net"]["speed"], running=False, error=None,
                                        down=2488.6, up=1788.4, at=int(time.time()))
            if many_events:
                data["issues"]["events"] = [{"t": data["t"] - i * 60, "cat": "Power", "sev": "warn",
                                             "msg": f"test event {i}"} for i in range(20)]
        route.fulfill(response=resp, body=json.dumps(data))
    return fast


def _check_four_digit_net(page):
    page.wait_for_function("document.querySelectorAll('#net .big').length === 4 && "
                           "document.querySelector('#net').textContent.includes('2489')", timeout=10000)
    page.wait_for_timeout(500)             # a layout pass with the new numbers
    values = page.evaluate("[...document.querySelectorAll('#net .big')].map(e => e.textContent)")
    assert values == ["2500", "2500", "2489", "1788"], values
    assert page.evaluate("document.querySelector('[data-card=net]').offsetWidth") <= 300
    clipped = page.evaluate("""[...document.querySelectorAll('#net .big')].filter(e =>
        e.scrollWidth > e.clientWidth + 1).map(e => e.textContent)""")
    assert clipped == [], f"values cut off: {clipped}"


def test_card_resized_past_the_edge_keeps_its_place(open_page, restore_settings):
    """CodeRabbit PR #6: widening a card past the screen edge moved the card left. The card
    must stay put and stop growing at the edge."""
    page = open_page(app=True)
    page.click("#bEdit")
    cid = page.evaluate("""[...document.querySelectorAll('[data-card]')].filter(c => c.offsetParent &&
        !c.classList.contains('graph')).sort((a, b) => b.offsetLeft - a.offsetLeft)[0].dataset.card""")
    x0 = page.evaluate(f"document.querySelector('[data-card={cid}]').offsetLeft")
    _drag(page, page.locator(f'[data-card="{cid}"] .rs').bounding_box(), 2000, 0)
    x1, w, avail = page.evaluate(f"""[document.querySelector('[data-card={cid}]').offsetLeft,
        document.querySelector('[data-card={cid}]').offsetWidth, screen.availWidth]""")
    assert x1 == x0, f"resizing moved the {cid} card: x {x0} -> {x1}"
    assert x1 + w + 2 * 14 <= avail + 10, f"{cid} card grew past the screen edge: x {x1} + w {w} on {avail}"


# ---- F17 motherboard card: read once, serial masked until the person asks to see it
BOARD = {"status": "ok", "board_maker": "Micro-Star International Co., Ltd.",
         "board_model": "MPG B560I GAMING EDGE WIFI (MS-7D19) WITH A VERY LONG TEST MODEL NAME THAT MUST WRAP",
         "board_version": "1.0", "serial": "TESTSERIAL0000XYZ9",
         "bios_vendor": "American Megatrends International, LLC.", "bios_version": "1.90",
         "bios_date": "2024-07-06", "system_maker": "Micro-Star International Co., Ltd.",
         "system_model": "MS-7D19", "chassis": "Desktop"}


def _with_board(board):
    def alter(route):
        try:
            resp = route.fetch()
        except Exception:          # the page closed while this request was in flight
            return
        data = json.loads(resp.text())
        if data:
            if board is None:
                data.pop("mobo", None)
            else:
                data["mobo"] = board
        route.fulfill(response=resp, body=json.dumps(data))
    return lambda page: page.route(BASE + "/api/now", alter)


def _next_update(page):
    """Wait (with a deadline) for the page to apply one more /api/now update."""
    before = page.text_content("#status")
    page.wait_for_function(f"document.getElementById('status').textContent !== {json.dumps(before)}",
                           timeout=10000)


@pytest.mark.parametrize("mode", ["browser", "app-window"])
def test_board_card_masks_serial_until_shown(open_page, mode):
    page = open_page(app=MODES[mode][0], setup=_with_board(BOARD))
    card = page.locator('[data-card="mobo"]')
    page.wait_for_function("document.getElementById('mobo').textContent.includes('B560I')", timeout=10000)
    text = card.inner_text()
    for want in ("Micro-Star", "1.0", "American Megatrends", "1.90", "2024-07-06", "MS-7D19", "Desktop"):
        assert want in text, (want, text)
    assert "TESTSERIAL" not in text and "XYZ9" in text      # masked: only the last four show
    _next_update(page)
    assert "TESTSERIAL" not in card.inner_text()             # still masked after an update

    page.click("#bSerial")
    assert "TESTSERIAL0000XYZ9" in card.inner_text()
    _next_update(page)
    assert "TESTSERIAL0000XYZ9" in card.inner_text()         # stays shown across updates
    page.click("#bSerial")
    assert "TESTSERIAL" not in card.inner_text()

    # long values wrap: nothing cut off or scrolling, and the card keeps its width
    assert page.evaluate(NO_OVERFLOW) == []
    assert card.bounding_box()["width"] >= 300

    # keyboard: Enter on Show reveals, and focus stays on the button so Enter again hides it
    page.focus("#bSerial")
    page.keyboard.press("Enter")
    assert "TESTSERIAL0000XYZ9" in card.inner_text()
    assert page.evaluate("document.activeElement.id") == "bSerial"
    page.keyboard.press("Enter")
    assert "TESTSERIAL" not in card.inner_text()

    # left revealed, a reload still starts masked (the choice is never saved)
    page.click("#bSerial")
    assert "TESTSERIAL0000XYZ9" in card.inner_text()
    page.reload()
    wait_live(page, open_page.errors)
    page.wait_for_function("document.getElementById('mobo').textContent.includes('XYZ9')", timeout=10000)
    assert "TESTSERIAL" not in card.inner_text()             # every load starts masked


@pytest.mark.parametrize("board, want", [
    (None, "Reading motherboard details"),                   # an older server: no mobo at all
    ({"status": "loading"}, "Reading motherboard details"),
    ({"status": "error"}, "Windows did not return motherboard details"),
    ({"status": "ok", **{k: None for k in BOARD if k != "status"}}, "Windows reports no motherboard details"),
    ({"status": "partial", **{k: None for k in BOARD if k != "status"}, "failed": ["Win32_BIOS"]},
     "Windows reports no motherboard details"),
])
def test_board_card_states(open_page, board, want):
    page = open_page(setup=_with_board(board))
    page.wait_for_function(f"document.getElementById('mobo').textContent.includes({json.dumps(want)})",
                           timeout=10000)
    assert page.locator("#bSerial").count() == 0


def test_board_card_partial_result_shows_what_was_read(open_page):
    board = {**BOARD, "status": "partial", "bios_vendor": None, "bios_version": None, "bios_date": None,
             "failed": ["Win32_BIOS"]}
    page = open_page(setup=_with_board(board))
    page.wait_for_function("document.getElementById('mobo').textContent.includes('could not be read')",
                           timeout=10000)
    text = page.locator('[data-card="mobo"]').inner_text()
    assert "MS-7D19" in text and "Win32_BIOS" in text
# ---- DESIGN.md F18: three temperature cards, each with its own scale and the same red band
def _c(f):
    return (f - 32) * 5 / 9


# readings in °F the fake sensors report: GPU warm, CPU mid, motherboard cool
FAKE_F = {"gpu": (146, 154), "cpu": (112, 128), "zone": (88, 92)}


def _fake_temps(t):
    """Temperatures (°C, as the server sends them) that wander inside FAKE_F."""
    import math
    out = {}
    for k, (lo, hi) in FAKE_F.items():
        out[k] = _c(lo + (hi - lo) * (0.5 + 0.5 * math.sin(t / 37 + len(k))))
    return out


def _fake_history(route):
    now = time.time()
    ts = [int(now) - 1800 + i * 5 for i in range(360)]           # half an hour, every 5 s
    h = {"t": ts, "gpu": [], "cpu": [], "zone": []}
    for t in ts:
        for k, v in _fake_temps(t).items():
            h[k].append(v)
    route.fulfill(status=200, content_type="application/json", body=json.dumps(h))


def _fake_now(route):
    try:                           # the page may close while this request is in flight
        resp = route.fetch()
        data = json.loads(resp.text())
        if data:
            data["temps"] = _fake_temps(data["temps_t"])
        route.fulfill(response=resp, body=json.dumps(data))
    except Exception:
        pass


BIG_SCREEN = {"width": 1900, "height": 1150}     # room to drag a temperature card wider


@pytest.fixture
def fake_temps_page(server, browser, restore_settings):
    """App window on a large screen, with sensors reading FAKE_F and half an hour of history."""
    _post("/api/settings", {"layout": None, "hidden": []})
    ctx = browser.new_context(viewport=BIG_SCREEN, screen=BIG_SCREEN)
    ctx.add_init_script(FAKE_PYWEBVIEW)
    page = ctx.new_page()
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    # CodeRabbit PR #7 (PCM-PAGE-009): errors tick() catches are only seen via console.error
    page.on("console", lambda m: m.type == "error" and not m.text.startswith(
        "Failed to load resource") and errors.append("console.error: " + m.text))
    page.route(BASE + "/api/history", _fake_history)
    page.route(BASE + "/api/now", _fake_now)
    page.goto(BASE + "/?app=1")
    wait_live(page, errors)
    page.wait_for_function("charts.every(c => c.drawn && c.drawn.n > 100)", timeout=10000)
    yield page
    page.unroute(BASE + "/api/now")
    ctx.close()
    assert not errors, f"script errors on the page: {errors}"


def test_each_temperature_card_has_its_own_scale(fake_temps_page):
    drawn = fake_temps_page.evaluate("Object.fromEntries(charts.map(c => [c.key, c.drawn]))")
    for key, (lo, hi) in FAKE_F.items():
        d = drawn[key]
        assert d["lo"] <= lo and d["hi"] >= hi, f"{key} readings {lo}-{hi} not inside its scale {d}"
        assert d["hi"] - d["lo"] <= 40, f"{key} scale is not fitted to its readings: {d}"
    # the motherboard axis is not stretched up to the 176 °F limit
    assert drawn["zone"]["hi"] < 120 and not drawn["zone"]["limitOnScale"], drawn["zone"]
    assert len({(d["lo"], d["hi"]) for d in drawn.values()}) == 3, f"scales are shared: {drawn}"
    # the scale helper on its own: near the limit, the limit is on the scale
    near = fake_temps_page.evaluate("tempScale([160, 171])")
    assert near["limitOnScale"] and near["hi"] > 176, near
    # CodeRabbit PR #7 (PCM-LAYOUT-010): "within 10 °F" is measured from the reading itself,
    # not from the padded and rounded top of the scale (164 °F pads up to 170 °F)
    far = fake_temps_page.evaluate("[tempScale([150, 164]), tempScale([150, 166])]")
    assert not far[0]["limitOnScale"] and far[0]["hi"] < 176, far[0]
    assert far[1]["limitOnScale"], far[1]


def test_red_band_stays_inside_the_plot_above_the_limit(fake_temps_page):
    """CodeRabbit PR #7 (PCM-LAYOUT-011): readings of 190-200 °F put the 176 °F line below the
    plot; the band must then fill the plot, not paint over the time labels."""
    d = fake_temps_page.evaluate("""() => {
        const c = charts[0], keep = hist[c.key].slice();
        hist[c.key] = hist[c.key].map((v, i) => 190 + (i % 11));
        drawChart(c);
        const d = c.drawn;
        hist[c.key] = keep;
        return d;
    }""")
    assert d["limitOnScale"] and d["lo"] > 176, d
    assert d["bandTop"] <= d["yLim"] <= d["plotBottom"], d


def test_red_band_on_every_temperature_card(fake_temps_page):
    """Each card shades 'above recommended' in the same red, at the top of its plot."""
    pixels = fake_temps_page.evaluate("""() => charts.map(c => {
        const k = c.cv.width / c.cv.clientWidth, d = c.drawn;
        const p = c.ctx.getImageData(Math.round((d.L + 4) * k), Math.round((d.bandTop + 3) * k), 1, 1).data;
        return [c.key, [...p], d.band];
    })""")
    for key, (r, g, b, a), band in pixels:
        assert band, f"{key}: no red band drawn"
        assert r > g + 15 and r > b + 15, f"{key}: top of the plot is not red: {(r, g, b, a)}"
    labels = fake_temps_page.evaluate("Object.fromEntries(charts.map(c => [c.key, c.drawn.bandLabel]))")
    # (2026-11-30, DESIGN.md F22) each band names its own sensor's limit
    assert "176" in labels["gpu"] and "176" in labels["cpu"] and "131" in labels["zone"], labels


def test_no_stochastic_on_the_temperature_cards(fake_temps_page):
    """The person (2026-11-30): "remove stochastic from temp cards" (DESIGN.md F18 change)."""
    page = fake_temps_page
    assert page.evaluate("typeof stochastic === 'undefined' && typeof STOCH_N === 'undefined'")
    assert page.evaluate("charts.map(c => c.drawn.overlays)") == [0, 0, 0]
    assert "Stochastic" not in page.content()


def test_time_shown_follows_the_card_width(fake_temps_page):
    """The person (2026-11-30): "show as much time as resized to for all temps gauges"."""
    page = fake_temps_page
    spp = page.evaluate("SECS_PER_PX")
    assert spp == 6
    for c in page.evaluate("charts.map(c => c.drawn)"):
        assert abs(c["window"] - c["pw"] * spp) <= spp, c
    page.click("#bEdit")
    cid = "temp_gpu"
    before = page.evaluate("charts[0].drawn")
    title0 = page.inner_text(f'[data-card="{cid}"] h2 .win')
    page.locator(f'[data-card="{cid}"] .rs').scroll_into_view_if_needed()
    assert before["pw"] > 450, before            # three cards share the big screen's width
    # narrower: less time shown (dragging wider is limited by the screen, which this tests elsewhere)
    _drag(page, page.locator(f'[data-card="{cid}"] .rs').bounding_box(), -200, 0, release=False)
    after = page.evaluate("charts[0].drawn")       # checked mid-drag: it follows live
    page.mouse.up()
    assert after["pw"] < before["pw"] and after["window"] < before["window"], (before, after)
    assert abs(after["window"] - after["pw"] * spp) <= spp, after
    title1 = page.inner_text(f'[data-card="{cid}"] h2 .win')
    assert title1 != title0 and "LAST" in title1.upper(), (title0, title1)
    page.click("#bEdit")


def test_temperature_card_controls_fit_at_the_smallest_size(open_page, restore_settings):
    """Seen in the real window (2026-11-30): at 300 px the "read every" selector was cut off
    and the reading row wrapped over the chart. At the smallest size every control must show
    whole, on one row each."""
    page = open_page(app=True)
    page.click("#bEdit")
    for cid in TEMP_CARDS:
        page.locator(f'[data-card="{cid}"] .rs').scroll_into_view_if_needed()
        _drag(page, page.locator(f'[data-card="{cid}"] .rs').bounding_box(), -600, -600)
    page.click("#bEdit")
    bad = page.evaluate("""() => [...document.querySelectorAll('.card.graph')].flatMap(c => {
        const box = c.getBoundingClientRect(), out = [], id = c.dataset.card;
        if (box.width > 301 || box.height > 241) out.push(id + ' not at its smallest: ' + box.width + 'x' + box.height);
        for (const e of [c.querySelector('.interval'), c.querySelector('.win'), c.querySelector('.lv b')]) {
          const r = e.getBoundingClientRect();
          if (r.width < 5 || r.left < box.left || r.right > box.right + 0.5 || e.scrollWidth > e.clientWidth + 1)
            out.push(id + ': ' + e.className + ' cut off');
        }
        const lg = c.querySelector('.legend'), cw = c.querySelector('.chartwrap');
        if (lg.offsetHeight > 36) out.push(id + ': reading row wraps (' + lg.offsetHeight + 'px)');
        if (lg.scrollHeight > lg.clientHeight + 1) out.push(id + ': reading row squeezed (' + lg.clientHeight + 'px)');
        if (cw.getBoundingClientRect().top < lg.getBoundingClientRect().bottom - 0.5) out.push(id + ': chart overlaps the reading row');
        return out;
    })""")
    assert bad == [], bad


def test_history_kept_covers_the_widest_card(open_page):
    page = open_page()
    keep, spp = page.evaluate("[HIST_KEEP, SECS_PER_PX]")
    assert keep == _get("/api/settings")["history_seconds"]
    assert keep >= 3840 * spp, "a full-width card on a 4K screen would run out of history"


def test_read_every_selector_is_shared_by_the_temperature_cards(open_page, restore_settings):
    page = open_page()
    assert page.locator(".interval").count() == 3
    with saving(page) as resp:
        page.select_option("[data-card=temp_board] .interval", "10")
    assert resp.value.ok and _get("/api/settings")["interval"] == 10
    assert page.evaluate("[...document.querySelectorAll('.interval')].map(s => s.value)") == ["10"] * 3


def test_each_temperature_card_hides_on_its_own(open_page, restore_settings):
    page = open_page(app=True)
    page.click("#bEdit")
    page.locator('[data-card="temp_board"] .hidebtn').click()
    assert not page.locator('[data-card="temp_board"]').is_visible()
    assert page.locator('[data-card="temp_gpu"]').is_visible() and page.locator('[data-card="temp_cpu"]').is_visible()
    assert "Motherboard temperature" in page.inner_text("#hiddenlist")
    page.click('#hiddenlist [data-id="temp_board"]')
    assert page.locator('[data-card="temp_board"]').is_visible()


# a layout saved before the split, that fits the screen: the one "temps" card was 924 px wide
OLD_LAYOUT = {cid: {"x": i * 308, "y": 0, "w": 300, "h": None} for i, cid in enumerate(
    ("issues", "power", "net"))}
OLD_LAYOUT.update({"cpu": {"x": 0, "y": 400, "w": 300, "h": None}, "gpu": {"x": 308, "y": 400, "w": 300, "h": None},
                   "mem": {"x": 616, "y": 400, "w": 300, "h": None}, "fans": {"x": 924, "y": 0, "w": 300, "h": None},
                   "temps": {"x": 0, "y": 800, "w": 924, "h": 300}})
NO_OVERLAP = """() => {
  const r = [...document.querySelectorAll('[data-card]')].filter(c => c.offsetParent).map(c => [c.dataset.card, c.getBoundingClientRect()]);
  const bad = [];
  for (const [a, p] of r) for (const [b, q] of r)
    if (a < b && p.left < q.right && q.left < p.right && p.top < q.bottom && q.top < p.bottom) bad.push(a + '/' + b);
  return bad;
}"""


def test_old_temps_layout_shows_three_cards_without_overlap(server, browser, restore_settings):
    _post("/api/settings", {"layout": OLD_LAYOUT, "hidden": []})
    assert "temps" not in _get("/api/settings")["layout"]
    ctx = browser.new_context(viewport={"width": 1400, "height": 1000})
    ctx.add_init_script(FAKE_PYWEBVIEW)
    page = ctx.new_page()
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    try:
        page.goto(BASE + "/?app=1")
        wait_live(page, errors)
        for cid in TEMP_CARDS:
            box = page.locator(f'[data-card="{cid}"]').bounding_box()
            assert page.locator(f'[data-card="{cid}"]').is_visible() and box["width"] >= 300 and box["height"] >= 240, (cid, box)
        assert page.evaluate(NO_OVERLAP) == []
    finally:
        ctx.close()
    assert not errors, errors


# ------------------------------------------------ GPU controls card (DESIGN.md F20)
GPU_READY = {
    "available": True, "error": None, "helper_ready": True,
    "limits": {"power_min": 100.0, "power_max": 450.0, "power_default": 450.0, "clock_max": 2100.0},
    "now": {"power_limit": 180.0},
    "conflict": {"gputweak_running": False, "gputweak_autostart": False, "check_failed": False},
    "helper_disabled": False,
    "presets": {
        "silent": {"power_w": 300, "clock_cap": 1700, "fan": {"mode": "curve", "curve": [[60, 30], [85, 100]]}},
        "gaming": {"power_w": 350, "clock_cap": None, "fan": {"mode": "auto"}},
        "performance": {"power_w": 450, "clock_cap": None, "fan": {"mode": "curve", "curve": [[50, 40], [78, 100]]}},
        "default": {"power_w": "default", "clock_cap": None, "fan": {"mode": "auto"}}},
    "request": {"preset": "silent"}, "result": {"ok": True}, "performance_warning": False}
# what the server says on a PC without NVIDIA tools (served, so the tests don't depend on the
# machine they run on: on an NVIDIA PC the real answer has controls, PCM-ISO-013)
GPU_NONE = {"available": False, "error": "no NVIDIA GPU tools on this PC", "limits": None,
            "now": None, "helper_ready": False, "helper_disabled": False,
            "conflict": {"gputweak_running": False, "gputweak_autostart": False, "check_failed": False},
            "presets": GPU_READY["presets"], "request": None, "result": None,
            "performance_warning": False, "fans": None}


def _gpu_routes(state, posts, hold=None):
    """Serve /api/gpu from `state` and record the page's POSTs (the real card is never touched).
    `state` may be a dict holder {"s": state} to change it during a test; `hold`, a list,
    collects POST routes unanswered, for the test to answer later with _answer()."""
    def handle(route):
        req = route.request
        if req.method == "POST":
            if hold is not None:
                return hold.append(route)
            posts.append((req.url.split("/api/")[1], json.loads(req.post_data or "{}")))
            return route.fulfill(status=200, content_type="application/json", body='{"request": {}}')
        st = state["s"] if "s" in state else state
        route.fulfill(status=200, content_type="application/json", body=json.dumps(st))
    return lambda page: page.route(BASE + "/api/gpu**", handle)


def _answer(route):
    route.fulfill(status=200, content_type="application/json", body='{"request": {}}')


def _post_gpu(page, action):
    """Run `action` (a click) and wait for the GPU POST it sends to be answered (PCM-ISO-013)."""
    with page.expect_response(lambda r: "/api/gpu" in r.url and r.request.method == "POST"):
        action()


def test_gpu_card_without_an_nvidia_card_says_so(open_page):
    page = open_page(setup=_gpu_routes(GPU_NONE, []))
    page.wait_for_function("!document.querySelector('#gpuctl .sub').textContent.startsWith('Reading')", timeout=15000)
    assert "NVIDIA" in page.text_content("#gpuctl .sub")
    assert page.locator("#gpresets button").count() == 0
    assert page.locator("#gPower").is_disabled() and page.locator("#gApply").is_disabled()


def test_gpu_presets_and_manual_controls(open_page):
    posts = []
    page = open_page(setup=_gpu_routes(GPU_READY, posts))
    page.wait_for_selector('#gpresets [data-preset="gaming"]:not([disabled])', timeout=15000)
    assert page.text_content("#gpupreset") == "Silent"
    assert page.locator('#gpresets .on').get_attribute("data-preset") == "silent"
    assert page.input_value("#gPower") == "300" and page.text_content("#gClockV") == "1700 MHz"
    assert "180 W" in page.text_content("#gpuctl .sub")
    _post_gpu(page, lambda: page.click('#gpresets [data-preset="gaming"]'))
    assert posts[-1] == ("gpu", {"preset": "gaming"})
    page.fill("#gPower", "320")               # range inputs accept fill and fire input
    page.locator("#gPower").dispatch_event("input")
    assert page.text_content("#gpupreset") == "Custom" and page.is_enabled("#gApply")
    _post_gpu(page, lambda: page.click("#gApply"))
    assert posts[-1] == ("gpu", {"power_w": 320, "clock_cap": 1700,
                                 "fan": GPU_READY["presets"]["silent"]["fan"]})   # Silent's quiet curve
    assert page.input_value("#gFanMode") == "quiet" and not page.is_visible("#gFan")
    page.select_option("#gFanMode", "fixed")
    assert page.is_visible("#gFan")
    page.fill("#gFan", "45")
    page.locator("#gFan").dispatch_event("input")
    _post_gpu(page, lambda: page.click("#gApply"))
    assert posts[-1][1]["fan"] == {"mode": "fixed", "pct": 45}


def test_gpu_card_shows_fan_state_and_heat_override(open_page):
    state = dict(GPU_READY, fans={"mode": "curve", "pct": 100, "hot": True, "error": None,
                                  "coolers": [{"id": 1, "rpm": 2900, "level": 100, "min": 30, "max": 100, "manual": True}]})
    page = open_page(setup=_gpu_routes(state, []))
    page.wait_for_function("document.getElementById('gfans').textContent.includes('rpm')", timeout=15000)
    assert "GPU hot" in page.text_content("#gfans") and "2900 rpm" in page.text_content("#gfans")


def test_power_slider_starts_at_the_cards_current_limit(open_page):
    """PCM-GPU-017: with nothing chosen yet the slider showed the card's 450 W default while
    the card ran at 300 W."""
    state = dict(GPU_READY, request=None, now={"power_limit": 300.0})
    page = open_page(setup=_gpu_routes(state, []))
    page.wait_for_selector('#gpresets [data-preset="gaming"]', timeout=15000)
    assert page.input_value("#gPower") == "300" and page.text_content("#gPowerV") == "300 W"
    page.context.close()
    state = dict(GPU_READY, request={"power_w": "default", "clock_cap": None, "fan": {"mode": "auto"}},
                 now={"power_limit": 300.0})
    page = open_page(setup=_gpu_routes(state, []))
    page.wait_for_selector('#gpresets [data-preset="gaming"]', timeout=15000)
    assert page.input_value("#gPower") == "450"      # a saved "default" still means the default


def test_the_fan_line_shows_the_whole_message(open_page):
    """PCM-GPU-018: the fan error was cut off with an ellipsis."""
    msg = "NVAPI fan control write needs administrator rights (status -137)"
    state = dict(GPU_READY, fans={"mode": "auto", "pct": None, "hot": False, "error": msg, "coolers": []})
    page = open_page(setup=_gpu_routes(state, []))
    page.wait_for_function("document.getElementById('gfans').textContent.includes('status -137')", timeout=15000)
    assert page.evaluate("(() => { const e = document.getElementById('gfans');"
                         " return e.scrollWidth <= e.clientWidth && getComputedStyle(e).whiteSpace !== 'nowrap'; })()")
    assert page.is_visible("text=status -137)")


def test_the_fan_message_fits_a_crowded_layout(crowded_app):
    """CodeRabbit PR #14: on a small screen with long lists the fan line still shows in full."""
    page = crowded_app
    msg = "NVAPI fan control write needs administrator rights (status -137)"
    state = dict(GPU_READY, fans={"mode": "auto", "pct": None, "hot": False, "error": msg, "coolers": []})
    _gpu_routes(state, [])(page)
    page.wait_for_function("document.getElementById('gfans').textContent.includes('status -137')", timeout=15000)
    page.wait_for_timeout(1500)            # a layout pass after the card grew
    hidden = page.evaluate("""() => { const e = document.getElementById('gfans'), c = e.closest('.card');
      const r = e.getBoundingClientRect(), k = c.getBoundingClientRect();
      return e.scrollWidth > e.clientWidth || r.bottom > k.bottom + 0.5 || r.right > k.right + 0.5; }""")
    assert not hidden


def test_the_power_supply_warning_without_card_limits(open_page):
    """CodeRabbit PR #14: a failed card read (no limits) with a recent shut-off still shows the
    warning and its button instead of throwing."""
    page = open_page(setup=_gpu_routes(dict(GPU_NONE, performance_warning=True), []))
    page.wait_for_selector("#gPsu", timeout=15000)
    assert "Full GPU power" in page.text_content("#gmsgs")


def test_the_power_supply_button_keeps_focus_and_reports_a_failed_save(open_page):
    """CodeRabbit PR #14: the card is rebuilt every few seconds, so the button keeps keyboard
    focus (PCM-LAYOUT-014); a save the server refuses is not reported as done."""
    def settings(route):
        if route.request.method == "POST":
            return route.fulfill(status=400, content_type="application/json", body='{"error": "x"}')
        return route.continue_()

    def setup(page):
        _gpu_routes(dict(GPU_READY, performance_warning=True), [])(page)
        page.route(BASE + "/api/settings", settings)
    page = open_page(setup=setup)
    page.wait_for_selector("#gPsu", timeout=15000)
    page.focus("#gPsu")
    page.evaluate("loadGpu()")
    page.wait_for_timeout(500)
    assert page.evaluate("document.activeElement && document.activeElement.id") == "gPsu"
    with page.expect_response(lambda r: "/api/settings" in r.url and r.request.method == "POST"):
        page.click("#gPsu")
    page.wait_for_function("document.getElementById('toast').textContent.includes('Could not save')", timeout=5000)


def test_the_power_supply_button_says_so_when_the_answer_is_lost(open_page):
    """CodeRabbit PR #14 (PCM-GPU-022): with no answer the server may still have saved the
    change, so the page does not claim the warning stays."""
    def settings(route):
        if route.request.method == "POST":
            return route.abort()
        return route.continue_()

    def setup(page):
        _gpu_routes(dict(GPU_READY, performance_warning=True), [])(page)
        page.route(BASE + "/api/settings", settings)
    page = open_page(setup=setup)
    page.wait_for_selector("#gPsu", timeout=15000)
    page.click("#gPsu")
    page.wait_for_function("document.getElementById('toast').textContent.includes('Could not confirm')",
                           timeout=5000)


def test_the_power_supply_button_saves_the_change(open_page):
    """PCM-GPU-019: the shut-off warning offers "I replaced the power supply", which saves the
    time; the real settings are not touched (the POST is answered here)."""
    saved = []

    def settings(route):
        if route.request.method == "POST":
            saved.append(json.loads(route.request.post_data))
            return route.fulfill(status=200, content_type="application/json", body="{}")
        return route.continue_()

    def setup(page):
        _gpu_routes(dict(GPU_READY, performance_warning=True), [])(page)
        page.route(BASE + "/api/settings", settings)
    page = open_page(setup=setup)
    page.wait_for_selector("#gPsu", timeout=15000)
    assert "450 W" in page.text_content("#gmsgs")
    before = time.time()
    with page.expect_response(lambda r: "/api/settings" in r.url and r.request.method == "POST"):
        page.click("#gPsu")
    assert len(saved) == 1 and before - 5 <= saved[0]["psu_replaced_at"] <= time.time() + 5


def test_gpu_tweak_conflict_and_setup_states(open_page):
    posts = []
    state = dict(GPU_READY, conflict={"gputweak_running": False, "gputweak_autostart": True})
    page = open_page(setup=_gpu_routes(state, posts))
    page.wait_for_selector('#gpresets [data-preset="gaming"]', timeout=15000)
    assert "GPU Tweak II" in page.text_content("#gmsgs")
    assert page.locator('#gpresets [data-preset="gaming"]').is_disabled()
    assert page.locator("#gPower").is_disabled()
    page.context.close()
    state = dict(GPU_READY, helper_ready=False, performance_warning=True)
    page = open_page(setup=_gpu_routes(state, posts))
    page.wait_for_selector("#gSetup:visible", timeout=15000)
    assert "administrator" in page.text_content("#gmsgs") and "shut off hard" in page.text_content("#gmsgs")
    _post_gpu(page, lambda: page.click("#gSetup"))
    assert posts[-1] == ("gpu/setup", {})



def test_an_out_of_date_helper_offers_the_update(open_page):
    """PCM-GPU-023: a helper installed before the fan loop moved into it can't drive the fans;
    the card offers the same one-approval setup as "Update GPU controls"."""
    posts = []
    fans = {"mode": "auto", "pct": None, "hot": False, "coolers": [],
            "error": "needs the updated GPU helper: click Update GPU controls and approve the Windows prompt"}
    page = open_page(setup=_gpu_routes(dict(GPU_READY, helper_current=False, fans=fans), posts))
    page.wait_for_selector("#gSetup:visible", timeout=15000)
    assert page.text_content("#gSetup") == "Update GPU controls"
    assert "updated GPU helper" in page.text_content("#gfans")
    assert not page.locator("#gPower").is_disabled()          # power and clock still work
    _post_gpu(page, lambda: page.click("#gSetup"))
    assert posts[-1] == ("gpu/setup", {})
    page.context.close()
    page = open_page(setup=_gpu_routes(dict(GPU_READY, helper_current=True), posts))
    page.wait_for_selector('#gpresets [data-preset="gaming"]', timeout=15000)
    assert not page.is_visible("#gSetup")

def test_a_missing_fan_task_offers_the_update_and_fan_problems_are_shown(open_page):
    """CodeRabbit PR #20: with the helper current but its fan task missing, the card says to
    click Update GPU controls, so that button must be there (setup_needed). A failed
    temperature read and a pause for GPU Tweak II are said, not hidden behind 100 %."""
    posts = []
    fans = {"mode": "auto", "pct": None, "hot": False, "coolers": [], "temp_error": None,
            "error": "needs the updated GPU helper: click Update GPU controls and approve the Windows prompt"}
    page = open_page(setup=_gpu_routes(dict(GPU_READY, helper_current=True, setup_needed=True,
                                            fans=fans), posts))
    page.wait_for_selector("#gSetup:visible", timeout=15000)
    assert page.text_content("#gSetup") == "Update GPU controls"
    _post_gpu(page, lambda: page.click("#gSetup"))
    assert posts[-1] == ("gpu/setup", {})
    page.context.close()
    fans = {"mode": "fixed", "pct": 100, "hot": False, "error": None,
            "coolers": [{"id": 1, "level": 100, "rpm": 2900, "manual": True}],
            "temp_error": "could not read the GPU temperature (ValueError: nvidia-smi exited with 9)"}
    page = open_page(setup=_gpu_routes(dict(GPU_READY, helper_current=True, setup_needed=False,
                                            fans=fans), posts))
    page.wait_for_function("document.querySelector('#gfans').textContent.includes('temperature')",
                           timeout=15000)
    assert page.text_content("#gfans").startswith("Fans at 100 %: could not read the GPU temperature")
    assert not page.is_visible("#gSetup")
    page.context.close()
    fans = {"mode": "suspended", "pct": None, "hot": False, "error": None, "coolers": [],
            "temp_error": None}
    page = open_page(setup=_gpu_routes(dict(GPU_READY, helper_current=True, fans=fans), posts))
    page.wait_for_function("document.querySelector('#gfans').textContent.includes('Paused')",
                           timeout=15000)
    assert "GPU Tweak II" in page.text_content("#gfans")


def test_a_card_that_grows_between_updates_never_overlaps_the_next(server, browser, restore_settings):
    """PCM-LAYOUT-013: content that arrives on its own timer (the GPU controls load every 5 s,
    not with the 1 s update) must re-run the layout, or a manual layout shows the grown card
    on top of the card below it until the next update."""
    _post("/api/settings", {"layout": OLD_LAYOUT, "hidden": []})
    ctx = browser.new_context(viewport={"width": 1400, "height": 1000})
    ctx.add_init_script(FAKE_PYWEBVIEW)
    page = ctx.new_page()
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    served = {"s": GPU_NONE}
    _gpu_routes(served, [])(page)
    try:
        page.goto(BASE + "/?app=1")
        wait_live(page, errors)
        page.wait_for_function("!document.querySelector('#gpuctl .sub').textContent.startsWith('Reading')")
        assert page.evaluate(NO_OVERLAP) == []
        served["s"] = GPU_READY
        # load and check in one go, before the next 1 s update could re-run the layout
        grown, overlap = page.evaluate("""async (check) => {
          const h = document.querySelector('[data-card=gpuctl]').offsetHeight;
          await loadGpu();
          return [document.querySelector('[data-card=gpuctl]').offsetHeight - h, eval(check)()];
        }""", NO_OVERLAP)
        # any growth is enough to cover the next card (on Windows CI the card grows ~36 px)
        assert grown > 0, "the GPU card should have grown with the controls"
        assert overlap == []
    finally:
        ctx.close()
    assert not errors, errors


def test_gpu_read_failure_is_shown_and_logged_then_retried(open_page):
    """PCM-PAGE-010: a failed /api/gpu read left the card on "Reading..." with no trace."""
    served = {"s": GPU_READY}

    def setup(page):
        page.route(BASE + "/api/gpu**", lambda r: r.fulfill(status=500, body="boom") if served["s"] is None
                   else r.fulfill(status=200, content_type="application/json", body=json.dumps(served["s"])))
    page = open_page(setup=setup)
    page.wait_for_selector('#gpresets [data-preset="gaming"]', timeout=15000)
    served["s"] = None
    page.evaluate("loadGpu()")
    page.wait_for_function("document.querySelector('#gpuctl .sub').textContent.startsWith('Could not read')")
    assert "HTTP 500" in page.text_content("#gpuctl .sub")
    logged = [e for e in open_page.errors if "GPU controls read failed" in e]
    assert logged, "the failure must reach the debug log through console.error"
    for e in logged:
        open_page.errors.remove(e)
    served["s"] = GPU_READY
    page.evaluate("loadGpu()")
    page.wait_for_selector('#gpresets [data-preset="gaming"]', timeout=15000)


def test_preset_focus_survives_the_refresh(open_page):
    """PCM-LAYOUT-014: the presets are re-rendered every 5 s; keyboard focus must stay."""
    page = open_page(setup=_gpu_routes(GPU_READY, []))
    page.wait_for_selector('#gpresets [data-preset="gaming"]:not([disabled])', timeout=15000)
    page.focus('#gpresets [data-preset="gaming"]')
    page.evaluate("loadGpu()")
    assert page.evaluate("document.activeElement.dataset.preset") == "gaming"


def test_an_edit_made_while_a_change_is_sent_is_kept(open_page):
    """PCM-GPU-007: moving a slider while the last change was being sent used to be wiped by
    the next refresh, with Apply greyed out."""
    hold, posts = [], []
    page = open_page(setup=_gpu_routes(GPU_READY, posts, hold))
    page.wait_for_selector('#gpresets [data-preset="gaming"]:not([disabled])', timeout=15000)
    page.fill("#gPower", "320")
    page.locator("#gPower").dispatch_event("input")
    page.click("#gApply")                      # its answer is held back
    for _ in range(50):
        if hold:
            break
        page.wait_for_timeout(100)
    assert hold, "the Apply request never arrived"
    page.fill("#gPower", "280")
    page.locator("#gPower").dispatch_event("input")
    with page.expect_response(lambda r: "/api/gpu" in r.url and r.request.method == "POST"):
        _answer(hold.pop())
    page.evaluate("loadGpu()")                 # the refresh that used to overwrite the edit
    assert page.input_value("#gPower") == "280" and page.is_enabled("#gApply")
    assert page.text_content("#gpupreset") == "Custom"


def test_gpu_card_explains_a_failed_check_and_a_disabled_task(open_page):
    """PCM-READ-005 and PCM-GPU-003 on the card: controls locked, with the reason."""
    state = dict(GPU_READY, conflict=dict(GPU_READY["conflict"], check_failed=True))
    page = open_page(setup=_gpu_routes(state, []))
    page.wait_for_selector('#gpresets [data-preset="gaming"]', timeout=15000)
    assert "Could not check" in page.text_content("#gmsgs")
    assert page.locator('#gpresets [data-preset="gaming"]').is_disabled()
    page.context.close()
    state = dict(GPU_READY, helper_ready=False, helper_disabled=True)
    page = open_page(setup=_gpu_routes(state, []))
    page.wait_for_selector('#gpresets [data-preset="gaming"]', timeout=15000)
    assert "turned off in Task Scheduler" in page.text_content("#gmsgs")
    assert not page.is_visible("#gSetup") and page.locator("#gPower").is_disabled()
# ---- F22: target temperatures, green at or below target, yellow to the limit, red above
def test_temp_level_helper(open_page):
    page = open_page()
    r = page.evaluate("""() => ({
        gpu: [null, 100, 167, 167.1, 176, 176.1].map(v => tempLevel(v, 'gpu')),
        cpu: [157, 158, 159, 176, 177].map(v => tempLevel(v, 'cpu')),
        zone: [90, 113, 114, 131, 132].map(v => tempLevel(v, 'zone'))})""")
    assert r["gpu"] == [None, "ok", "ok", "warn", "warn", "bad"]
    assert r["cpu"] == ["ok", "ok", "warn", "warn", "bad"]
    assert r["zone"] == ["ok", "ok", "warn", "warn", "bad"]


def _temps_f(gpu, cpu, zone, targets=None):
    """Routes: the latest readings (°F) and the history all at these values; optional targets."""
    vals = {"gpu": _c(gpu), "cpu": _c(cpu), "zone": _c(zone)}

    def now(route):
        try:
            resp = route.fetch()
            data = json.loads(resp.text())
            if data:
                data["temps"] = dict(vals)
                if data.get("gpu"):
                    data["gpu"]["temp"] = vals["gpu"]
            route.fulfill(response=resp, body=json.dumps(data))
        except Exception:
            pass

    def history(route):
        ts = [int(time.time()) - 600 + i * 5 for i in range(120)]
        route.fulfill(status=200, content_type="application/json",
                      body=json.dumps({"t": ts, **{k: [v] * len(ts) for k, v in vals.items()}}))

    def settings(route):
        try:
            resp = route.fetch()
            data = json.loads(resp.text())
            if targets is not None:
                data["temp_targets"] = targets
            route.fulfill(response=resp, body=json.dumps(data))
        except Exception:
            pass

    def setup(page):
        page.route(BASE + "/api/now", now)
        page.route(BASE + "/api/history", history)
        page.route(BASE + "/api/settings", settings)
    return setup


GREEN, YELLOW, RED = "rgb(63, 185, 80)", "rgb(210, 153, 34)", "rgb(248, 81, 73)"


def _legend_colors(page):
    return page.evaluate("""Object.fromEntries(charts.map(c => {
        const b = c.legend.querySelector('.lv b');
        return [c.key, [getComputedStyle(b).color, b.title]];
    }))""")


def test_temperature_colors_follow_targets(open_page):
    """The person: red, yellow and green "with target temp for GPU and for motherboard"."""
    page = open_page(app=True, setup=_temps_f(160, 170, 140))
    page.wait_for_function("charts.every(c => c.drawn && c.drawn.n > 10)", timeout=10000)
    legend = _legend_colors(page)
    assert legend["gpu"][0] == GREEN and legend["cpu"][0] == YELLOW and legend["zone"][0] == RED, legend
    assert legend["gpu"][1] == "target 167 °F, limit 176 °F", legend
    assert legend["zone"][1] == "target 113 °F, limit 131 °F", legend
    cpu_temp = page.evaluate("""(() => { const s = [...document.querySelectorAll('#cpu .stat')]
        .find(e => e.querySelector('.lbl').textContent.startsWith('Temp')).querySelector('.big');
        return [getComputedStyle(s).color, s.title]; })()""")
    assert cpu_temp == [YELLOW, "target 158 °F, limit 176 °F"], cpu_temp
    if page.evaluate("!!document.querySelector('#gpu .stat')"):        # no GPU on the CI runner
        gpu_temp = page.evaluate("""getComputedStyle([...document.querySelectorAll('#gpu .stat')]
            .find(e => e.querySelector('.lbl').textContent.startsWith('Temp')).querySelector('.big')).color""")
        assert gpu_temp == GREEN, gpu_temp


def test_band_and_target_line_follow_each_sensor(open_page):
    page = open_page(app=True, setup=_temps_f(170, 150, 125))
    page.wait_for_function("charts.every(c => c.drawn && c.drawn.n > 10)", timeout=10000)
    drawn = page.evaluate("Object.fromEntries(charts.map(c => [c.key, c.drawn]))")
    assert [drawn[k]["limit"] for k in ("gpu", "cpu", "zone")] == [176, 176, 131], drawn
    # GPU at 170 and board at 125 are within 10 °F of their limits: the limit is on the scale
    assert drawn["gpu"]["limitOnScale"] and drawn["zone"]["limitOnScale"], drawn
    assert drawn["zone"]["hi"] > 131 and drawn["zone"]["hi"] < 176, drawn["zone"]
    # the target line is drawn only where the target is inside the scale
    for k, d in drawn.items():
        on = d["lo"] <= d["target"] <= d["hi"]
        assert (d["targetY"] is not None) == on, (k, d)
        if on:
            assert d["bandTop"] <= d["targetY"] <= d["plotBottom"], (k, d)
    # GPU 170: target 167 is on its 165-185 scale. Board 125: its scale starts at 120, above 113.
    assert drawn["gpu"]["targetY"] is not None and drawn["zone"]["targetY"] is None, drawn


def test_temp_targets_from_settings(open_page):
    targets = {"gpu": [150, 165], "cpu": [140, 150], "zone": [130, 150]}
    page = open_page(setup=_temps_f(160, 170, 140, targets))
    page.wait_for_function("charts.every(c => c.drawn && c.drawn.n > 10)", timeout=10000)
    legend = _legend_colors(page)
    assert legend["gpu"][0] == YELLOW and legend["cpu"][0] == RED and legend["zone"][0] == YELLOW, legend
    assert page.evaluate("charts.map(c => c.drawn.limit)") == [165, 150, 150]


def test_target_line_stays_visible_on_a_grid_row(open_page):
    """CodeRabbit PR #9 (PCM-LAYOUT-012): a CPU at 154 °F gives a 150-160 scale with a grid row
    at 158 °F, the CPU target. The grid was drawn after the target line and covered it."""
    page = open_page(app=True, setup=_temps_f(150, 154, 100))
    page.wait_for_function("charts.every(c => c.drawn && c.drawn.n > 10)", timeout=10000)
    d = page.evaluate("charts.find(c => c.key === 'cpu').drawn")
    assert (d["lo"], d["hi"], d["target"]) == (150, 160, 158), d
    r, g, b, a = page.evaluate("""(() => { const c = charts.find(c => c.key === 'cpu'), k = c.cv.width / c.cv.clientWidth;
        return [...c.ctx.getImageData(Math.round((c.drawn.L + 2) * k), Math.floor(c.drawn.targetY * k), 1, 1).data]; })()""")
    assert g > r + 40 and g > b + 40, f"target line not visible on its grid row: {(r, g, b, a)}"

# ---- F21: UPS battery voltage, self-test and AVR boost on the Power card
@pytest.mark.parametrize("boost", [False, True])
def test_power_card_shows_ups_battery_and_self_test(open_page, boost):
    ups = {"at": 1.0, "input_v": 106, "output_v": 119, "load_pct": 21, "watts": 218,
           "max_watts": 1000, "nominal_v": 120, "low_v": 100, "high_v": 139, "runtime_s": 2275,
           "on_mains": True, "discharging": False, "battery_v": 27.3, "battery_nominal_v": 24.0,
           "charging": False, "fully_charged": True, "boost": boost, "overload": False,
           "test": 6, "va": 222}

    def alter(route):
        resp = route.fetch()
        data = json.loads(resp.text())
        if data:
            data["power"]["ups"] = ups
        route.fulfill(response=resp, body=json.dumps(data))

    page = open_page(setup=lambda p: p.route(BASE + "/api/now", alter))
    page.wait_for_function("document.getElementById('power').innerText.includes('27.3 V')",
                           timeout=10000)
    text = page.inner_text("#power")
    assert "Battery 27.3 V" in text and "self-test: never run" in text
    assert ("AVR boost on" in text) is boost


@pytest.mark.parametrize("volts, level", [(25.8, "warn"), (25.9, "ok")])
def test_power_card_colours_a_weak_charged_battery(open_page, volts, level):
    """Review PR #16 r4743857528: same rule as the power_battery_v issue (PCM-POWER-002)."""
    ups = {"at": 1.0, "input_v": 119, "output_v": 119, "load_pct": 21, "watts": 218,
           "max_watts": 1000, "nominal_v": 120, "low_v": 100, "high_v": 139, "runtime_s": 2275,
           "on_mains": True, "discharging": False, "battery_v": volts, "battery_nominal_v": 24.0,
           "charging": False, "fully_charged": True, "boost": False, "overload": False,
           "test": 1, "va": 222}

    def alter(route):
        resp = route.fetch()
        data = json.loads(resp.text())
        if data:
            data["power"]["ups"] = ups
        route.fulfill(response=resp, body=json.dumps(data))

    page = open_page(setup=lambda p: p.route(BASE + "/api/now", alter))
    page.wait_for_selector("#power [data-bat]", timeout=10000)
    assert page.get_attribute("#power [data-bat]", "data-bat") == level

# ---- DESIGN.md F24: Lighting card
RGB_READY = {"available": True, "error": None, "name": "MSI MPG B560I GAMING EDGE WIFI (MS-7D19)",
             "mode": "Rainbow wave",
             "modes": [{"name": "Direct", "color": True, "speed": False, "brightness": False},
                       {"name": "Static", "color": True, "speed": False, "brightness": True},
                       {"name": "Rainbow wave", "color": False, "speed": True, "brightness": True}],
             "zones": [{"name": "JRGB1", "leds": 1, "resizable": False, "min": 1, "max": 1},
                       {"name": "JRAINBOW1", "leds": 0, "resizable": True, "min": 0, "max": 200}],
             "choice": {}}


def _rgb_routes(state, posts):
    def handle(route):
        req = route.request
        if req.method == "POST":
            body = json.loads(req.post_data or "{}")
            posts.append(body)
            return route.fulfill(status=200, content_type="application/json",
                                 body=json.dumps({"choice": {**state.get("choice", {}), **body}}))
        route.fulfill(status=200, content_type="application/json", body=json.dumps(state))
    return lambda page: page.route(BASE + "/api/rgb**", handle)


def _post_rgb(page, action):
    with page.expect_response(lambda r: "/api/rgb" in r.url and r.request.method == "POST"):
        action()


def test_lighting_card_says_when_openrgb_is_not_running(open_page):
    page = open_page()            # the real server, pointed at a port nothing listens on
    page.wait_for_function("!document.querySelector('#rgb .sub').textContent.startsWith('Reading')",
                           timeout=15000)
    assert "OpenRGB isn't running" in page.text_content("#rgb .sub")
    assert not page.locator("#rgbctl").is_visible() and not page.locator("#rOff").is_visible()


def test_lighting_controls_send_the_choice(open_page):
    posts = []
    page = open_page(setup=_rgb_routes(json.loads(json.dumps(RGB_READY)), posts))
    page.wait_for_selector("#rgbctl", state="visible", timeout=15000)
    assert page.text_content("#rgbmode") == "Rainbow wave"
    assert page.input_value("#rMode") == "Rainbow wave"
    assert not page.locator("#rColor").is_visible(), "Rainbow wave picks its own colors"
    assert page.input_value("#rBright") == "50"
    assert "0 LEDs" in page.text_content("#rmsgs")
    _post_rgb(page, lambda: page.select_option("#rMode", "Static"))
    assert posts[-1] == {"mode": "Static", "off": False}
    assert page.locator("#rColor").is_visible() and not page.locator("#rSpeed").is_visible()
    _post_rgb(page, lambda: page.click('#rSwatches [data-color="#ff0000"]'))
    assert posts[-1] == {"color": "#ff0000", "off": False}
    _post_rgb(page, lambda: page.fill("#rLeds", "40") or page.press("#rLeds", "Enter"))
    assert posts[-1] == {"zone_sizes": {"JRAINBOW1": 40}}
    _post_rgb(page, lambda: page.click("#rOff"))
    assert posts[-1] == {"off": True}


def test_lighting_count_aid_lights_leds_then_saves_the_count(open_page):
    posts = []
    page = open_page(setup=_rgb_routes(json.loads(json.dumps(RGB_READY)), posts))
    page.wait_for_selector("#rCount", state="visible", timeout=15000)
    _post_rgb(page, lambda: page.click("#rCount"))
    assert posts[-1] == {"test_leds": 0}
    assert page.locator("#rCountN").is_visible() and not page.locator("#rgbctl").is_visible()
    _post_rgb(page, lambda: page.eval_on_selector(
        "#rCountN", "e => { e.value = 36; e.dispatchEvent(new Event('change')); }"))
    assert posts[-1] == {"test_leds": 36}
    _post_rgb(page, lambda: page.click("#rCountDone"))
    assert posts[-1] == {"zone_sizes": {"JRAINBOW1": 36}}
    assert page.locator("#rgbctl").is_visible()


def test_every_card_has_exactly_one_resize_grip(open_page):
    """PCM-LAYOUT-016: card content reused the grip's class name (.rs), so layout code and
    tests found four "grips" on the Lighting card. Classes the layout owns stay unique."""
    page = open_page(app=True)
    counts = page.evaluate("""[...document.querySelectorAll('.card')].map(c =>
        [c.dataset.card, c.querySelectorAll('.rs').length])""")
    assert all(n == 1 for _, n in counts), counts
