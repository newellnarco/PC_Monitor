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
# Everything the app runs from its folder: every root .py module (server.py imports
# the others) and the page. Listing files by hand missed new modules (PCM-ISO-008).
APP_FILES = sorted(n for n in os.listdir(ROOT) if n.endswith((".py", ".ps1")) or n == "index.html")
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


def _port_busy(port):
    import socket
    with socket.socket() as s:
        return s.connect_ex(("127.0.0.1", port)) == 0


def _stop_all(folder, proc):
    """Stop the app and the server it started, whether startup worked or not."""
    for p in find_previous(str(folder), os.getpid()):
        try:
            p.kill()
        except Exception:
            pass
    if proc.poll() is None:
        proc.kill()
    proc.wait(10)


def _startup_report(folder, proc):
    log = folder / "debug.log"
    out = proc.stdout.read().decode(errors="replace") if proc.poll() is not None and proc.stdout else ""
    text = log.read_text(encoding="utf-8", errors="replace")[-3000:] if log.exists() else "(none)"
    return "\n--- app output ---\n" + out[-3000:] + "\n--- debug.log ---\n" + text


@pytest.fixture(scope="module")
def app_window(tmp_path_factory):
    busy = [p for p in (PORT, CDP) if _port_busy(p)]
    if busy:            # another server would be reused and its data tested instead
        msg = f"ports {busy} are already in use; stop whatever holds them and rerun"
        if os.environ.get("CI"):
            pytest.fail(msg)
        pytest.skip(msg)
    folder = tmp_path_factory.mktemp("appwin")
    for name in APP_FILES:
        shutil.copy(os.path.join(ROOT, name), folder)
    with open(folder / "settings.json", "w", encoding="utf-8") as f:
        # off screen, so a local run doesn't put a window on the person's desktop
        json.dump({"interval": 1, "hidden": [], "layout": WIDE_LAYOUT, "top_procs": 5, "events_shown": 5,
                   "window": {"x": -4000, "y": 40, "width": 1000, "height": 700}}, f)
    env = {**os.environ, "PC_MONITOR_PORT": str(PORT),
           "PC_MONITOR_DEBUG_PORT": str(CDP)}
    proc = subprocess.Popen([sys.executable, "app.py"], cwd=folder, env=env,
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    try:
        end = time.time() + 60
        while not _cdp_up():
            if proc.poll() is not None:
                pytest.fail(f"app.py exited early with code {proc.returncode}" + _startup_report(folder, proc))
            if time.time() > end:
                proc.kill()
                proc.wait(10)
                pytest.fail("the app window did not open (no DevTools target within 60 s)"
                            + _startup_report(folder, proc))
            time.sleep(0.5)
        yield folder
    finally:
        _stop_all(folder, proc)


@pytest.fixture
def page(app_window):
    from playwright.sync_api import sync_playwright
    with sync_playwright() as p:
        # The DevTools target can be listed before Playwright sees it as a page (CI, PCM-ISO-007),
        # so look for it again, with a deadline, instead of once.
        b, pg, end = None, None, time.time() + 20
        while pg is None:
            b = p.chromium.connect_over_cdp(f"http://127.0.0.1:{CDP}")
            pg = next((pg for ctx in b.contexts for pg in ctx.pages if f":{PORT}/" in pg.url), None)
            if pg is None:
                urls = [pg.url for ctx in b.contexts for pg in ctx.pages]
                b.close()
                if time.time() > end:
                    pytest.fail(f"no page for port {PORT} over DevTools within 20 s; pages: {urls}")
                time.sleep(0.5)
        pg.wait_for_function(LIVE, timeout=30000)
        pg.wait_for_function("!!api()", timeout=15000)       # the real pywebview bridge is ready
        # the window has fitted its cards once the board's size stops changing
        pg.wait_for_function("""() => { const b = document.getElementById('board');
            const k = b.offsetWidth + 'x' + b.offsetHeight, same = window.__lastBoard === k;
            window.__lastBoard = k; return same && b.offsetWidth > 0; }""", polling=500, timeout=15000)
        yield pg
        b.close()

# Counts the page's completed updates (each one rewrites the status line), so a test can wait
# for real layout passes instead of a timer (CodeRabbit PR #6).
COUNT_UPDATES = """() => { window.__updates = 0;
  new MutationObserver(() => window.__updates++).observe(document.getElementById('status'),
    {childList: true, characterData: true, subtree: true}); }"""


def wait_updates(page, n=2, timeout=10000):
    page.wait_for_function(f"window.__updates >= {n}", timeout=timeout)



def _drag(page, box, dx, dy, release=True):
    x, y = box["x"] + box["width"] / 2, box["y"] + box["height"] / 2
    page.mouse.move(x, y)
    page.mouse.down()
    page.mouse.move(x + dx, y + dy, steps=10)
    if release:
        page.mouse.up()


def _handle(page, sel):
    """Scroll a drag handle to the middle of the window and return its box. Scrolling only "if
    needed" left a card's resize corner on the window's bottom edge, under the window's own
    resize grip, so the drag resized nothing (PCM-ISO-020: full PC runs only, where the window
    was 944 x 616)."""
    page.locator(sel).evaluate("e => e.scrollIntoView({block: 'center', inline: 'center'})")
    box = page.locator(sel).bounding_box()
    hit = page.evaluate("([x, y, s]) => { const e = document.elementFromPoint(x, y); "
                        "return e === document.querySelector(s) ? 'ok' : (e ? e.id || e.className : 'none'); }",
                        [box["x"] + box["width"] / 2, box["y"] + box["height"] / 2, sel])
    assert hit == "ok", f"{sel} is covered by {hit!r}, so a drag would miss it"
    return box


def test_real_window_cards_fit_the_screen(page):
    width, avail = page.evaluate("[document.getElementById('board').offsetWidth + 2 * PAD, screen.availWidth]")
    assert width <= avail, f"cards are {width}px wide on a {avail}px screen"


TEMP_CARDS = ("temp_gpu", "temp_cpu", "temp_board")      # DESIGN.md F18 (was one "temps" card)


def test_real_window_shows_three_temperature_cards(page):
    """The saved layout above is the person's real one from before the split (it has "temps")."""
    for cid in TEMP_CARDS:
        card = page.locator(f'[data-card="{cid}"]')
        box = card.bounding_box()
        assert card.is_visible() and box["width"] >= 299.5 and box["height"] >= 200, (cid, box)
    page.wait_for_function("charts.every(c => c.drawn && c.drawn.band)", timeout=15000)
    # seen here first (2026-11-30): the reading row was squeezed under the chart, cutting off "read every"
    bad = page.evaluate("""() => [...document.querySelectorAll('.card.graph')].flatMap(c => {
        const lg = c.querySelector('.legend'), s = c.querySelector('.interval').getBoundingClientRect(),
              cw = c.querySelector('.chartwrap').getBoundingClientRect(), box = c.getBoundingClientRect(), out = [];
        if (lg.scrollHeight > lg.clientHeight + 1) out.push(c.dataset.card + ': reading row squeezed');
        if (s.bottom > cw.top + 0.5 || s.right > box.right + 0.5) out.push(c.dataset.card + ': selector cut off');
        return out; })""")
    assert bad == [], bad
    assert page.evaluate("charts.map(c => c.key)") == ["gpu", "cpu", "zone"]
    assert page.evaluate("typeof stochastic === 'undefined' && charts.every(c => c.drawn.overlays === 0)")


def test_real_window_resizes_and_cards_move(page):
    page.click("#bEdit")
    try:
        for cid in TEMP_CARDS:            # (2026-11-30) each of the three graph cards
            temps = page.locator(f'[data-card="{cid}"]')
            handle = _handle(page, f'[data-card="{cid}"] .rs')
            before = temps.bounding_box()
            # shrink it, or grow it if it is already at its minimum height (on a short screen)
            dy = 60 if before["height"] <= 241 else -60
            _drag(page, handle, 0, dy)
            assert temps.bounding_box()["height"] != before["height"], f"{cid} resize did nothing"
        for cid in ("power", "net", "fans"):                 # shrinking is limited by the content
            _drag(page, _handle(page, f'[data-card="{cid}"] .rs'), -200, -200)
        overflow = page.evaluate("""() => [...document.querySelectorAll('[data-card]')].filter(c => c.offsetParent)
            .filter(c => c.scrollWidth > c.clientWidth + 1 || c.scrollHeight > c.clientHeight + 1).map(c => c.dataset.card)""")
        assert overflow == [], f"cards smaller than their content: {overflow}"

        page.locator('[data-card="power"] h2 .t').scroll_into_view_if_needed()
        card = page.locator('[data-card="power"]')
        start = card.bounding_box()
        _drag(page, page.locator('[data-card="power"] h2 .t').bounding_box(), 60, 120, release=False)
        moved = card.bounding_box()
        page.mouse.up()
        assert (moved["x"], moved["y"]) != (start["x"], start["y"]), "card move did nothing"

        # the window may already be at its smallest (cards need the width) or largest (the
        # screen) size, so try wider, then narrower: at least one must change its width
        changes = []
        for dx in (80, -80):
            g0 = page.evaluate("api().geometry()")
            page.evaluate("window.scrollTo(0, 0)")
            _drag(page, page.locator("#gripC").bounding_box(), dx, 0)
            g1, end = g0, time.time() + 3          # wait (with a deadline) for the resize to land
            while time.time() < end:
                g1 = page.evaluate("api().geometry()")
                if g1["width"] != g0["width"]:
                    break
                time.sleep(0.1)
            changes.append((g0["width"], g1["width"]))
        assert any(a != b for a, b in changes), f"window width never changed: {changes}"
    finally:
        page.click("#bEdit")


def test_real_window_dropped_card_stays_put(page):
    """PCM-LAYOUT-004: a card dropped in open space slid back ("snaps back")."""
    page.click("#bEdit")
    try:
        page.evaluate("window.scrollTo(0, 0)")
        card = page.locator('[data-card="power"]')
        start = card.bounding_box()
        page.evaluate(COUNT_UPDATES)
        _drag(page, page.locator('[data-card="power"] h2 .t').bounding_box(), 0, 250)
        # two 1-second updates re-run the layout; the card must still be where it was dropped
        wait_updates(page)            # two completed 1-second updates after the drop
        end = card.bounding_box()
        assert abs(end["y"] - (start["y"] + 250)) <= 15, f"card snapped back: {start} -> {end}"
    finally:
        page.click("#bEdit")


def test_real_window_resize_corners_are_reachable_at_the_bottom(page):
    """PCM-ISO-020 family guard: scrolled all the way down, no card's resize corner sits under
    the window's own resize grips, so a person can always resize the lowest cards."""
    page.click("#bEdit")
    try:
        page.evaluate("window.scrollTo(0, document.documentElement.scrollHeight)")
        covered = page.evaluate("""() => [...document.querySelectorAll('[data-card]')].filter(c => c.offsetParent)
            .map(c => [c.dataset.card, c.querySelector('.rs').getBoundingClientRect()])
            .filter(([, r]) => r.bottom > 0 && r.top < innerHeight && r.right > 0 && r.left < innerWidth)
            .map(([id, r]) => [id, document.elementFromPoint(          // the visible part's center
              (Math.max(r.left, 0) + Math.min(r.right, innerWidth)) / 2,
              (Math.max(r.top, 0) + Math.min(r.bottom, innerHeight)) / 2)])
            .filter(([id, e]) => !e || !e.classList.contains('rs') || e.closest('[data-card]').dataset.card !== id)
            .map(([id, e]) => id + ' under ' + (e ? e.id || e.className : 'nothing'))""")
        assert covered == [], covered
    finally:
        page.click("#bEdit")
