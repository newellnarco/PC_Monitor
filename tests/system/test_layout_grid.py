"""F26 system tests (docs/design/grid-layout-themes.md): cards on one snap grid with even
gaps, no jumping while content changes, resizes that land on the same sizes, the font size
setting, and the light and dark themes. Same server and browser fixtures as test_dashboard.py."""
import pytest

import test_dashboard as td
from test_dashboard import (BASE, CARDS, FAKE_PYWEBVIEW, NO_OVERFLOW, NO_OVERLAP, OLD_LAYOUT, TEMP_CARDS,
                            _drag, _fast_net, _get, _post, saving, wait_live)

# the same fixtures as test_dashboard.py (this module gets its own server)
server, browser, open_page, restore_settings = td.server, td.browser, td.open_page, td.restore_settings

COL, ROW, GAP = 102, 19, 6          # grid pitch across and down, and the gap (F26)

BOXES = """() => Object.fromEntries([...document.querySelectorAll('[data-card]')].filter(c => c.offsetParent)
  .map(c => [c.dataset.card, {x: c.offsetLeft, y: c.offsetTop, w: c.offsetWidth, h: c.offsetHeight}]))"""

# records every card's box after each completed update (each update rewrites the status line)
RECORD = """() => { window.__boxes = [];
  new MutationObserver(() => window.__boxes.push((%s)())).observe(document.getElementById('status'),
    {childList: true, characterData: true, subtree: true}); }""" % BOXES


def off_grid(boxes):
    return {cid: b for cid, b in boxes.items()
            if b["x"] % COL or b["y"] % ROW or (b["w"] + GAP) % COL or (b["h"] + GAP) % ROW}


def gap_errors(boxes):
    """Side by side: the nearest card to the right that shares some height is exactly one gap
    away. Stacked in one column (same left edge and width): exactly one gap down."""
    bad = []
    for a, p in boxes.items():
        right = [(q["x"] - (p["x"] + p["w"]), b) for b, q in boxes.items() if b != a
                 and q["x"] >= p["x"] + p["w"] and q["y"] < p["y"] + p["h"] and p["y"] < q["y"] + q["h"]]
        if right and min(right)[0] != GAP:
            bad.append(f"{a} -> {min(right)[1]}: {min(right)[0]} px across")
        below = [(q["y"] - (p["y"] + p["h"]), b) for b, q in boxes.items() if b != a
                 and q["x"] == p["x"] and q["w"] == p["w"] and q["y"] >= p["y"] + p["h"]]
        if below and min(below)[0] != GAP:
            bad.append(f"{a} -> {min(below)[1]}: {min(below)[0]} px down")
    return bad


def _settle(page, n=3):
    page.evaluate(RECORD)
    page.wait_for_function(f"window.__boxes.length >= {n}", timeout=15000)


@pytest.mark.parametrize("app", [False, True], ids=["browser", "app-window"])
def test_every_card_sits_on_the_grid(open_page, restore_settings, app):
    _post("/api/settings", {"layout": None, "hidden": []})
    page = open_page(app=app)
    _settle(page)
    boxes = page.evaluate(BOXES)
    assert set(boxes) == set(CARDS)
    assert off_grid(boxes) == {}, off_grid(boxes)
    assert page.evaluate(NO_OVERLAP) == []


def test_neighbouring_cards_are_one_gap_apart(open_page, restore_settings):
    _post("/api/settings", {"layout": None, "hidden": []})
    page = open_page(app=True)
    _settle(page)
    boxes = page.evaluate(BOXES)
    assert gap_errors(boxes) == [], gap_errors(boxes)
    # the three temperature cards share a row, each the same size
    temps = [boxes[c] for c in TEMP_CARDS]
    assert len({(b["w"], b["h"], b["y"]) for b in temps}) == 1, temps


def _changing_content(state):
    """/api/now route: the Events and Memory lists switch between short and long on every update."""
    import json

    def alter(route):
        try:
            resp = route.fetch()
        except Exception:          # the page closed while this request was in flight
            return
        data = json.loads(resp.text())
        if data:
            state["n"] += 1
            long = state["n"] % 2 == 0
            data["issues"].update(active=[], recent=[])     # only this route changes the lists
            data["issues"]["events"] = [{"t": data["t"] - i * 60, "cat": "Power", "sev": "warn",
                                         "msg": f"test event {i}"} for i in range(8 if long else 0)]
            if data.get("mem"):
                procs = [{"name": f"proc{i}.exe", "bytes": (900 - i) * 2 ** 20, "count": 1} for i in range(10)]
                data["mem"]["procs"] = procs if long else procs[:2]
        route.fulfill(response=resp, body=json.dumps(data))
    return alter


def test_cards_stay_put_while_content_changes(open_page, restore_settings):
    """The owner: "everything jumps around". With lists growing and shrinking every second, no
    card changes column, and once the long lists have been shown nothing moves at all."""
    _post("/api/settings", {"layout": None, "hidden": [], "events_shown": 8, "top_procs": 10})
    page = open_page(app=True, setup=lambda pg: pg.route(BASE + "/api/now", _changing_content({"n": 0})))
    page.evaluate(RECORD)
    page.wait_for_function("window.__boxes.length >= 12", timeout=30000)
    seen = page.evaluate("window.__boxes")
    cols = [{cid: b["x"] for cid, b in s.items()} for s in seen]
    assert all(c == cols[0] for c in cols), f"a card changed column: {cols[0]} -> {[c for c in cols if c != cols[0]][:1]}"
    settled = seen[4:]                    # by now each list has been long at least twice
    moved = [(i, cid) for i, s in enumerate(settled) for cid in s if s[cid] != settled[0][cid]]
    assert moved == [], f"cards moved after the layout settled: {moved[:6]} {[s['issues'] for s in seen]}"
    assert off_grid(settled[-1]) == {}


def test_resizes_land_on_the_same_sizes(open_page, restore_settings):
    """The owner: resizing "doesn't always allow the same size as other tiles that should be"."""
    _post("/api/settings", {"layout": None, "hidden": []})
    page = open_page(app=True)
    page.click("#bEdit")
    for cid, dx in (("issues", 95), ("power", 110)):
        page.locator(f'[data-card="{cid}"] .rs').scroll_into_view_if_needed()
        _drag(page, page.locator(f'[data-card="{cid}"] .rs').bounding_box(), dx, 0)
    boxes = page.evaluate(BOXES)
    assert boxes["issues"]["w"] == boxes["power"]["w"] == 4 * COL - GAP, (boxes["issues"], boxes["power"])
    for cid, dy in (("temp_gpu", 38), ("temp_cpu", 44)):
        page.locator(f'[data-card="{cid}"] .rs').scroll_into_view_if_needed()
        h0 = page.evaluate(BOXES)[cid]["h"]
        _drag(page, page.locator(f'[data-card="{cid}"] .rs').bounding_box(), 0, dy)
        assert page.evaluate(BOXES)[cid]["h"] == h0 + 2 * ROW, (cid, h0, page.evaluate(BOXES)[cid])
    # a temperature card made as wide as two cards lines up with them exactly
    page.locator('[data-card="temp_gpu"] .rs').scroll_into_view_if_needed()     # the leftmost one
    w0 = page.evaluate(BOXES)["temp_gpu"]["w"]
    _drag(page, page.locator('[data-card="temp_gpu"] .rs').bounding_box(), 600 - w0, 0)
    boxes = page.evaluate(BOXES)
    assert boxes["temp_gpu"]["w"] == 2 * 300 + GAP, boxes["temp_gpu"]
    assert off_grid(boxes) == {} and page.evaluate(NO_OVERLAP) == []


def test_moved_card_lands_on_the_grid(open_page, restore_settings):
    _post("/api/settings", {"layout": None, "hidden": []})
    page = open_page(app=True)
    page.click("#bEdit")
    _drag(page, page.locator('[data-card="power"] h2 .t').bounding_box(), 37, 263)
    page.wait_for_timeout(300)
    boxes = page.evaluate(BOXES)
    assert off_grid(boxes) == {}, off_grid(boxes)
    assert page.evaluate(NO_OVERLAP) == []


def test_old_pixel_layout_is_snapped_to_the_grid(server, browser, restore_settings):
    """A layout saved with the old 8 px gaps and 10 px snapping shows up on the grid."""
    _post("/api/settings", {"layout": OLD_LAYOUT, "hidden": []})
    ctx = browser.new_context(viewport={"width": 1400, "height": 1000})
    ctx.add_init_script(FAKE_PYWEBVIEW)
    page = ctx.new_page()
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    try:
        page.goto(BASE + "/?app=1")
        wait_live(page, errors)
        _settle(page)
        boxes = page.evaluate(BOXES)
        assert off_grid(boxes) == {}, off_grid(boxes)
        assert page.evaluate(NO_OVERLAP) == []
        assert all(b["w"] >= 300 for b in boxes.values())
    finally:
        ctx.close()
    assert not errors, errors


@pytest.mark.parametrize("app", [False, True], ids=["browser", "app-window"])
def test_font_size_buttons_scale_text_and_save(open_page, restore_settings, app):
    _post("/api/settings", {"layout": None, "hidden": [], "font_scale": 100})
    page = open_page(app=app)
    assert page.evaluate("getComputedStyle(document.body).fontSize") == "14px"
    with saving(page) as resp:
        page.click("#bFontDown")
    assert resp.value.ok and _get("/api/settings")["font_scale"] == 90
    assert page.evaluate("parseFloat(getComputedStyle(document.body).fontSize)") == pytest.approx(12.6, abs=0.05)
    big0 = page.evaluate("parseFloat(getComputedStyle(document.querySelector('#cpu .big')).fontSize)")
    assert big0 == pytest.approx(26 * 0.9, abs=0.05)
    assert "90" in page.get_attribute("#bFontDown", "title")
    page.reload()
    wait_live(page, [])
    page.wait_for_function("parseFloat(getComputedStyle(document.body).fontSize) < 13", timeout=10000)
    for _ in range(2):
        with saving(page):
            page.click("#bFontUp")
    assert _get("/api/settings")["font_scale"] == 110
    assert page.evaluate("parseFloat(getComputedStyle(document.body).fontSize)") == pytest.approx(15.4, abs=0.05)
    _settle(page)
    assert off_grid(page.evaluate(BOXES)) == {}


@pytest.mark.parametrize("scale", [70, 130])
def test_no_card_clips_at_the_smallest_and_largest_font(open_page, restore_settings, scale):
    _post("/api/settings", {"layout": None, "hidden": [], "font_scale": scale})
    page = open_page(app=True, setup=lambda pg: pg.route(BASE + "/api/now", _fast_net()))
    page.wait_for_function("document.querySelector('#net').textContent.includes('2489')", timeout=10000)
    _settle(page)
    assert page.evaluate(NO_OVERFLOW) == []
    clipped = page.evaluate("""[...document.querySelectorAll('.big')].filter(e =>
        e.offsetParent && e.scrollWidth > e.clientWidth + 1).map(e => e.textContent)""")
    assert clipped == [], clipped
    boxes = page.evaluate(BOXES)
    assert off_grid(boxes) == {} and page.evaluate(NO_OVERLAP) == []
    # the smallest card width follows the font so numbers never clip (300 px up to 100 %)
    assert min(b["w"] for b in boxes.values()) == (300 if scale <= 100 else 402), boxes


THEME_BG = """() => { const c = s => s.match(/\\d+/g).slice(0, 3).map(Number);
  return {body: c(getComputedStyle(document.body).backgroundColor),
          card: c(getComputedStyle(document.querySelector('[data-card=cpu]')).backgroundColor)}; }"""


def _lum(rgb):
    def ch(v):
        v /= 255
        return v / 12.92 if v <= 0.03928 else ((v + 0.055) / 1.055) ** 2.4
    r, g, b = (ch(v) for v in rgb)
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


@pytest.mark.parametrize("app", [False, True], ids=["browser", "app-window"])
def test_theme_toggle_switches_and_saves(open_page, restore_settings, app):
    _post("/api/settings", {"theme": "dark"})
    page = open_page(app=app)
    assert page.evaluate("document.documentElement.dataset.theme") == "dark"
    dark = page.evaluate(THEME_BG)
    assert _lum(dark["body"]) < 0.05 and _lum(dark["card"]) < 0.05, dark
    with saving(page) as resp:
        page.click("#bTheme")
    assert resp.value.ok and _get("/api/settings")["theme"] == "light"
    assert page.evaluate("document.documentElement.dataset.theme") == "light"
    light = page.evaluate(THEME_BG)
    assert _lum(light["body"]) > 0.7 and _lum(light["card"]) > 0.8, light
    # the charts draw with the theme's colours
    page.wait_for_function("charts.every(c => !c.drawn || c.drawn.colors.grid === cssVar('--grid'))", timeout=5000)
    page.reload()
    wait_live(page, [])
    assert page.evaluate("document.documentElement.dataset.theme") == "light"
    with saving(page):
        page.click("#bTheme")
    assert _get("/api/settings")["theme"] == "dark"
    assert page.evaluate("document.documentElement.dataset.theme") == "dark"


def test_both_themes_define_every_colour_and_keep_contrast(open_page):
    page = open_page()
    got = page.evaluate("""() => {
      const out = {}, root = document.documentElement, keep = root.dataset.theme;
      for (const t of ['dark', 'light']) {
        root.dataset.theme = t;
        out[t] = Object.fromEntries(THEME_VARS.map(v => [v, getComputedStyle(root).getPropertyValue(v).trim()]));
        const rgb = e => getComputedStyle(e).color.match(/\\d+/g).slice(0, 3).map(Number);
        const probe = document.createElement('span'); document.body.appendChild(probe);
        for (const v of ['--text', '--dim', '--card', '--bg', '--ok', '--warn', '--bad']) {
          probe.style.color = `var(${v})`; out[t]['rgb' + v] = rgb(probe);
        }
        probe.remove();
      }
      root.dataset.theme = keep;
      return out;
    }""")
    assert len(got["dark"]) > 10
    for t in ("dark", "light"):
        empty = [v for v, val in got[t].items() if not val]
        assert empty == [], (t, empty)
        card = _lum(got[t]["rgb--card"])
        for v in ("--text", "--dim"):
            fg = _lum(got[t]["rgb" + v])
            ratio = (max(fg, card) + 0.05) / (min(fg, card) + 0.05)
            assert ratio >= 4.5, (t, v, round(ratio, 2))
        for v in ("--ok", "--warn", "--bad"):     # status colours readable on the card
            fg = _lum(got[t]["rgb" + v])
            ratio = (max(fg, card) + 0.05) / (min(fg, card) + 0.05)
            assert ratio >= 3, (t, v, round(ratio, 2))
    for v in ("--bg", "--card", "--text"):
        assert got["dark"][v] != got["light"][v], v
    # the dark theme's status colours are unchanged (existing colour tests rely on them)
    assert got["dark"]["rgb--ok"] == [63, 185, 80] and got["dark"]["rgb--bad"] == [248, 81, 73]
