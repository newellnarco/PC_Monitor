"""Unit tests for rgb_control.py (DESIGN.md F24)."""
import struct

import pytest

import rgb_control as r
from tests.rgb_fake import FakeOpenRGB, board, pack_controller


@pytest.mark.parametrize("version", [0, 1, 2, 3, 4])
def test_controller_data_round_trips_in_every_protocol_version(version):
    b = board(rainbow_leds=3)
    got = r.parse_controller(pack_controller(b, version), version)
    assert got["name"] == b["name"] and got["active_mode"] == 2
    assert [m["name"] for m in got["modes"]] == ["Direct", "Static", "Rainbow wave", "Breathing"]
    assert [(z["name"], z["leds_min"], z["leds_max"], z["leds_count"]) for z in got["zones"]] == \
        [("JRGB1", 1, 1, 1), ("JRAINBOW1", 0, 200, 3)]
    assert len(got["leds"]) == 4 and got["colors"] == [(0, 0, 0)] * 4
    if version >= 3:
        assert got["modes"][1]["brightness_max"] == 10


def test_truncated_controller_data_is_an_error_not_a_crash():
    data = pack_controller(board())
    with pytest.raises(r.OpenRGBError):
        r.parse_controller(data[:-3], 4)


def test_colors():
    assert r.hex_to_rgb("#12abEF") == (0x12, 0xAB, 0xEF)
    assert r.rgb_to_hex((1, 2, 255)) == "#0102ff"
    assert r.unpack_color(struct.unpack("<I", r.pack_color((9, 8, 7)))[0]) == (9, 8, 7)
    assert r.scale((200, 100, 0), 50) == (100, 50, 0)
    for bad in ("12abef", "#12abe", "#12abeg", 0x12ABEF, None, "#12abef0"):
        with pytest.raises(ValueError):
            r.hex_to_rgb(bad)


def test_save_to_flash_and_unknown_packets_are_never_sent():
    assert r.SAVEMODE not in r.ALLOWED_PACKETS
    fake = FakeOpenRGB()
    try:
        c = r.Client(port=fake.port).connect()
        for pkt in (r.SAVEMODE, 1053, 9999):
            with pytest.raises(r.OpenRGBError):
                c.send(0, pkt, b"")
        c.close()
        assert all(p[1] != r.SAVEMODE for p in fake.packets)
    finally:
        fake.close()


def test_client_reads_controllers_and_skips_notices():
    fake = FakeOpenRGB(version=5)
    try:
        c = r.Client(port=fake.port).connect()
        assert c.version == 4                     # never above what we parse
        cs = c.controllers()
        c.close()
        assert [x["type"] for x in cs] == [0, 2]
        assert r.pick_board(cs) == 0
    finally:
        fake.close()


def test_closed_port_is_a_clear_error():
    s = __import__("socket").socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    with pytest.raises(r.OpenRGBError, match="not running"):
        r.Client(port=port, timeout=0.5).connect()


def test_describe_lists_what_the_page_needs():
    d = r.describe(board())
    assert d["mode"] == "Rainbow wave"
    assert d["modes"][0] == {"name": "Direct", "color": True, "speed": False, "brightness": False}
    assert d["modes"][2] == {"name": "Rainbow wave", "color": False, "speed": True,
                             "brightness": True}
    assert d["zones"][1] == {"name": "JRAINBOW1", "leds": 0, "resizable": True, "min": 0,
                             "max": 200}
    assert not d["zones"][0]["resizable"]


@pytest.mark.parametrize("body", [
    [], "x", {"colour": "#ffffff"}, {"mode": "Disco"}, {"mode": 1},
    {"brightness": True}, {"brightness": 101}, {"brightness": -1}, {"brightness": 5.5},
    {"speed": "fast"}, {"off": 1}, {"color": "red"},
    {"zone_sizes": []}, {"zone_sizes": {"JRGB1": 2}}, {"zone_sizes": {"JRAINBOW1": 201}},
    {"zone_sizes": {"JRAINBOW1": True}}, {"zone_sizes": {"NOPE": 4}},
])
def test_validation_refuses_bad_input(body):
    with pytest.raises(ValueError):
        r.validate(body, board())


def test_validation_accepts_a_full_choice():
    got = r.validate({"mode": "Static", "color": "#ff8000", "brightness": 40, "speed": 0,
                      "zone_sizes": {"JRAINBOW1": 12}, "off": False}, board())
    assert got == {"mode": "Static", "color": (255, 128, 0), "brightness": 40, "speed": 0,
                   "zone_sizes": {"JRAINBOW1": 12}, "off": False}


def test_plan_direct_scales_the_color_and_covers_every_led():
    steps = r.plan({"mode": "Direct", "color": (200, 100, 0), "brightness": 50,
                    "zone_sizes": {"JRAINBOW1": 8}}, board())
    assert steps[0] == ("resize", 1, 8)
    assert steps[1][0] == "mode" and steps[1][1] == 0
    assert steps[2] == ("leds", [(100, 50, 0)] * 9)


def test_plan_static_uses_the_modes_own_brightness():
    steps = r.plan({"mode": "Static", "color": (10, 20, 30), "brightness": 50}, board())
    kind, idx, m = steps[0]
    assert (kind, idx, m["brightness"]) == ("mode", 1, 5)
    assert steps[1] == ("leds", [(10, 20, 30)])


def test_plan_rainbow_sets_speed_and_sends_no_colors():
    steps = r.plan({"mode": "Rainbow wave", "speed": 100, "brightness": 100}, board())
    assert len(steps) == 1
    m = steps[0][2]
    assert (m["speed"], m["brightness"]) == (2, 10)


def test_plan_off_is_black_whatever_else_was_asked():
    steps = r.plan({"off": True, "mode": "Rainbow wave", "color": (255, 255, 255)},
                   board(rainbow_leds=4))
    assert steps[0][1] == 0                        # Direct
    assert steps[1] == ("leds", [(0, 0, 0)] * 5)


def test_default_brightness_is_half():
    assert r.DEFAULT_BRIGHTNESS == 50
    steps = r.plan({"mode": "Direct", "color": (200, 200, 200)}, board())
    assert steps[1] == ("leds", [(100, 100, 100)])


def test_count_aid_lights_only_the_first_n_argb_leds():
    steps = r.plan(r.validate({"test_leds": 3}, board()), board())
    assert steps[0] == ("resize", 1, 200)
    assert steps[1][0] == "mode" and steps[1][1] == 0
    colors = steps[2][1]
    assert len(colors) == 1 + 200
    assert colors[0] == (0, 0, 0)                           # JRGB1 off
    assert colors[1:4] == [(128, 128, 128)] * 3 and set(colors[4:]) == {(0, 0, 0)}


@pytest.mark.parametrize("n", [-1, 201, True, "5"])
def test_count_aid_refuses_bad_counts(n):
    with pytest.raises(ValueError):
        r.validate({"test_leds": n}, board())


def test_connect_gives_up_fast_when_openrgb_is_missing(monkeypatch):
    """PCM-READ-010: on Windows a connect to a closed port waits ~2 s before failing, which
    held every lighting read (and the page's read timed out on a busy PC). The connect
    itself must use the short CONNECT_TIMEOUT, whatever the read timeout is."""
    seen = []

    def fake_connect(addr, timeout=None):
        seen.append(timeout)
        raise TimeoutError("timed out")
    monkeypatch.setattr(r.socket, "create_connection", fake_connect)
    for svc in (r.RgbService(None), r.RgbService(None, timeout=5.0)):
        assert not svc.status()["available"]
    assert seen and all(t <= 0.5 for t in seen), seen


def test_color_mode_is_one_the_modes_flags_allow():
    """PCM-READ-011: the board reports Static with flags "per-LED" but color mode "random".
    OpenRGB 1.1 drops an UPDATEMODE like that, so the plan must send an allowed one."""
    def m(flags, cm):
        return {"flags": flags, "color_mode": cm}
    assert r.fit_color_mode(m(0x130, r.COLOR_MODE_RANDOM)) == r.COLOR_MODE_PER_LED
    assert r.fit_color_mode(m(0x191, r.COLOR_MODE_RANDOM)) == r.COLOR_MODE_RANDOM
    assert r.fit_color_mode(m(0x1B1, r.COLOR_MODE_PER_LED)) == r.COLOR_MODE_PER_LED
    assert r.fit_color_mode(m(0x40, r.COLOR_MODE_PER_LED)) == r.COLOR_MODE_MODE_SPECIFIC
    assert r.fit_color_mode(m(0x10, r.COLOR_MODE_RANDOM)) == r.COLOR_MODE_NONE
    assert not r.color_mode_allowed(0x20, r.COLOR_MODE_NONE)
    assert r.color_mode_allowed(0x00, r.COLOR_MODE_NONE)


@pytest.mark.parametrize("choice", [
    {"mode": "Static", "color": (0, 255, 64), "brightness": 100},
    {"off": True},
    {"test_leds": 3},
])
def test_every_planned_mode_fits_its_flags_on_the_real_board(choice):
    """Family guard (PCM-READ-011): whatever the card asks for, every mode step sent to the
    board as it really reports itself has a color mode its flags allow."""
    b = board(active=0, static_color_mode=r.COLOR_MODE_RANDOM)
    for name in [x["name"] for x in b["modes"]]:
        for ch in ({**choice, "mode": name} if "test_leds" not in choice else choice,):
            steps = r.plan(ch, b)
            for step in steps:
                if step[0] == "mode":
                    assert r.color_mode_allowed(step[2]["flags"], step[2]["color_mode"]), \
                        (name, step[2])


def test_static_on_the_real_board_sends_its_color():
    b = board(active=0, static_color_mode=r.COLOR_MODE_RANDOM)
    steps = r.plan({"mode": "Static", "color": (0, 255, 64), "brightness": 100}, b)
    assert steps[0][0] == "mode" and steps[0][2]["color_mode"] == r.COLOR_MODE_PER_LED
    assert steps[1] == ("leds", [(0, 255, 64)])


def test_check_applied_spots_a_dropped_change():
    b = board(active=0)
    steps = r.plan({"mode": "Static", "color": (1, 2, 3), "brightness": 100}, b)
    with pytest.raises(r.NotAppliedError, match="still on Direct"):
        r.check_applied(steps, b)
    b2 = board(active=1)
    with pytest.raises(r.NotAppliedError, match="colors"):
        r.check_applied(steps, b2)
    b2["colors"] = [(1, 2, 3)]
    r.check_applied(steps, b2)


def test_fixture_speeds_sit_inside_their_ranges_like_the_real_report():
    """The real board reports Static and Direct with speed 0 in a 0..0 range."""
    for m in board()["modes"]:
        lo, hi = sorted((m["speed_min"], m["speed_max"]))
        assert lo <= m["speed"] <= hi, m["name"]
