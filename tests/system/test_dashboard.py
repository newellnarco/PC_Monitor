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
CARDS = ("issues", "power", "net", "cpu", "gpu", "mem", "fans", "mobo", "temps")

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
                            ("interval", "hidden", "layout", "top_procs", "events_shown", "fan_ranges")})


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
    temps = page.locator('[data-card="temps"]')
    t0 = temps.bounding_box()
    page.locator('[data-card="temps"] .rs').scroll_into_view_if_needed()     # the window scrolls here
    t0 = temps.bounding_box()
    _drag(page, page.locator('[data-card="temps"] .rs').bounding_box(), 0, 60)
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
        corner = page.locator('[data-card="temps"] .rs')
        page.click("#bEdit")
        box = corner.bounding_box()
        assert box["x"] + box["width"] <= page.evaluate("innerWidth"), f"graph resize corner off screen: {box}"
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
TINY["temps"] = {"x": 0, "y": 400, "w": 150, "h": 60}


def test_cards_never_get_smaller_than_their_content(open_page, restore_settings):
    page = open_page(app=True)
    page.click("#bEdit")
    for cid in CARDS:
        _drag(page, page.locator(f'[data-card="{cid}"] .rs').bounding_box(), -250, -250)
    page.wait_for_function(NO_OVERFLOW.replace('return bad;', 'return bad.length === 0;'), timeout=10000)
    assert page.evaluate(NO_OVERFLOW) == []
    widths = page.evaluate("[...document.querySelectorAll('[data-card]')].map(c => c.offsetWidth)")
    assert min(widths) >= 300, widths
    assert page.locator('[data-card="temps"]').bounding_box()["height"] >= 240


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


def test_graph_card_resizes(open_page, restore_settings):
    """The person couldn't resize the temperature card: its resize corner was under the graph."""
    page = open_page(app=True)
    page.click("#bEdit")
    corner = page.locator('[data-card="temps"] .rs').bounding_box()
    hit = page.evaluate("([x, y]) => document.elementFromPoint(x, y).className", [corner["x"] + 8, corner["y"] + 8])
    assert hit == "rs", f"the resize corner is covered by {hit!r}"
    t0 = page.locator('[data-card="temps"]').bounding_box()
    _drag(page, corner, 0, -60)
    t1 = page.locator('[data-card="temps"]').bounding_box()
    assert t1["height"] < t0["height"], f"{t0} -> {t1}"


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



# ---- F18: pump and CPU fan speeds colored against their expected ranges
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



def test_card_resized_past_the_edge_keeps_its_place(open_page, restore_settings):
    """CodeRabbit PR #6: widening a card past the screen edge moved the card left. The card
    must stay put and stop growing at the edge."""
    page = open_page(app=True)
    page.click("#bEdit")
    cid = page.evaluate("""[...document.querySelectorAll('[data-card]')].filter(c => c.offsetParent &&
        c.dataset.card !== 'temps').sort((a, b) => b.offsetLeft - a.offsetLeft)[0].dataset.card""")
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
