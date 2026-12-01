"""Integration tests (DESIGN.md F24): /api/rgb over a real socket against a fake OpenRGB
SDK server."""
import http.client
import json
import socket
import struct
import threading
import time
from http.server import ThreadingHTTPServer

import pytest

import rgb_control as r
from tests.rgb_fake import FakeOpenRGB


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


@pytest.fixture
def rgb_api(srv, tmp_path, monkeypatch):
    fake = FakeOpenRGB()
    svc = r.RgbService(str(tmp_path / "rgb_choice.json"), port=fake.port, timeout=1.0)
    monkeypatch.setattr(srv, "rgb", svc)
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), srv.Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    port = httpd.server_address[1]

    def call(method, path, body=None, origin=f"http://127.0.0.1:{srv.PORT}"):
        c = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
        data = body if isinstance(body, (bytes, type(None))) else json.dumps(body).encode()
        c.request(method, path, body=data, headers={"Origin": origin} if origin else {})
        resp = c.getresponse()
        out = resp.read()
        c.close()
        return resp.status, (json.loads(out) if out[:1] in (b"{", b"[") else out)
    yield call, fake, svc
    httpd.shutdown()
    httpd.server_close()
    fake.close()


def test_get_reads_the_board_from_openrgb(rgb_api):
    call, fake, svc = rgb_api
    status, st = call("GET", "/api/rgb")
    assert status == 200 and st["available"] and st["error"] is None
    assert st["name"].startswith("MSI MPG B560I")
    assert st["mode"] == "Rainbow wave"
    assert [z["name"] for z in st["zones"]] == ["JRGB1", "JRAINBOW1"]
    assert st["choice"] == {}
    assert fake.writes() == [], "reading must not change the lights"


def test_post_sends_resize_mode_and_colors_in_order_and_never_saves(rgb_api):
    call, fake, svc = rgb_api
    status, out = call("POST", "/api/rgb", {"mode": "Direct", "color": "#c86400",
                                            "brightness": 50, "zone_sizes": {"JRAINBOW1": 4}})
    assert status == 200, out
    w = fake.writes(3)
    assert [p[1] for p in w] == [r.RESIZEZONE, r.UPDATEMODE, r.UPDATELEDS]
    assert struct.unpack("<ii", w[0][2]) == (1, 4)
    assert struct.unpack("<i", w[1][2][4:8])[0] == 0            # Direct
    leds = w[2][2]
    assert struct.unpack("<H", leds[4:6])[0] == 5               # 1 + 4 LEDs
    assert leds[6:10] == bytes([100, 50, 0, 0])                 # half brightness
    assert all(p[1] != r.SAVEMODE for p in fake.packets)
    assert json.load(open(svc.choice_file))["color"] == "#c86400"


def test_partial_change_keeps_the_rest_of_the_saved_choice(rgb_api):
    call, fake, svc = rgb_api
    assert call("POST", "/api/rgb", {"mode": "Static", "color": "#00ff00"})[0] == 200
    status, out = call("POST", "/api/rgb", {"brightness": 100})
    assert status == 200
    assert out["choice"] == {"mode": "Static", "color": "#00ff00", "brightness": 100,
                             "off": False}
    status, st = call("GET", "/api/rgb")
    assert st["choice"]["mode"] == "Static"


@pytest.mark.parametrize("body", [
    {"mode": "Disco"}, {"brightness": True}, {"colour": "#fff"}, [1, 2], None,
    {"zone_sizes": {"JRGB1": 3}},
])
def test_bad_input_is_400_and_sends_nothing(rgb_api, body):
    call, fake, svc = rgb_api
    status, _ = call("POST", "/api/rgb", body)
    assert status == 400
    assert fake.writes() == []
    assert svc.load_choice() == {}


def test_bad_json_and_bad_length_are_400(rgb_api):
    call, fake, svc = rgb_api
    assert call("POST", "/api/rgb", b"{not json")[0] == 400
    assert fake.writes() == []


def test_other_origin_is_forbidden(rgb_api):
    call, fake, svc = rgb_api
    status, _ = call("POST", "/api/rgb", {"off": True}, origin="http://evil.example")
    assert status == 403 and fake.writes() == []


def test_openrgb_down_is_reported_quickly_not_crashed(srv, monkeypatch, tmp_path):
    svc = r.RgbService(str(tmp_path / "c.json"), port=free_port(), timeout=0.5)
    t0 = time.monotonic()
    st = svc.status()
    assert not st["available"] and "not running" in st["error"]
    assert svc.change({"off": True})[0] == 503
    assert time.monotonic() - t0 < 3
    assert svc.load_choice() == {}


def test_saved_choice_is_applied_again_when_openrgb_comes_back(tmp_path):
    port = free_port()
    svc = r.RgbService(str(tmp_path / "c.json"), port=port, timeout=0.5)
    (tmp_path / "c.json").write_text(json.dumps({"mode": "Static", "color": "#0000ff"}))
    assert svc.watch_once() is False                  # OpenRGB not running yet
    fake = FakeOpenRGB()
    try:
        svc.port = fake.port
        assert svc.watch_once() is True               # came back: applied
        assert [p[1] for p in fake.writes(2)] == [r.UPDATEMODE, r.UPDATELEDS]
        assert svc.watch_once() is False              # still up: not applied again
        time.sleep(0.2)
        assert len(fake.writes()) == 2
    finally:
        fake.close()


def test_nothing_saved_means_nothing_applied_on_reconnect(tmp_path):
    fake = FakeOpenRGB()
    try:
        svc = r.RgbService(str(tmp_path / "c.json"), port=fake.port, timeout=0.5)
        assert svc.watch_once() is False
        assert fake.writes() == []
    finally:
        fake.close()


def test_no_motherboard_in_openrgb_is_reported(tmp_path):
    from tests.rgb_fake import gpu
    fake = FakeOpenRGB(controllers=[gpu()])
    try:
        svc = r.RgbService(str(tmp_path / "c.json"), port=fake.port, timeout=0.5)
        st = svc.status()
        assert not st["available"] and "no motherboard" in st["error"]
        assert svc.change({"off": True})[0] == 503 and fake.writes() == []
    finally:
        fake.close()


def test_count_aid_is_applied_but_never_saved(rgb_api):
    call, fake, svc = rgb_api
    assert call("POST", "/api/rgb", {"mode": "Static", "color": "#0000ff"})[0] == 200
    status, out = call("POST", "/api/rgb", {"test_leds": 10, "mode": "Static"})
    assert status == 200 and out == {"test_leds": 10}
    w = fake.writes(5)
    assert [p[1] for p in w[2:]] == [r.RESIZEZONE, r.UPDATEMODE, r.UPDATELEDS]
    assert svc.load_choice() == {"mode": "Static", "color": "#0000ff", "off": False}


def test_static_reaches_the_real_board_whose_static_reports_random(tmp_path):
    """PCM-READ-011: on the Office PC every Static change was dropped by OpenRGB while
    /api/rgb said 200. Against a fake that drops a color mode the flags don't allow, the
    change must now land (read back) and the reply must be honest."""
    from tests.rgb_fake import board, gpu
    b = board(active=2, static_color_mode=r.COLOR_MODE_RANDOM)
    fake = FakeOpenRGB(controllers=[b, gpu()])
    try:
        svc = r.RgbService(str(tmp_path / "c.json"), port=fake.port, timeout=1.0)
        code, out = svc.change({"mode": "Static", "color": "#00ff40", "brightness": 100})
        assert code == 200, out
        assert b["active_mode"] == 1 and b["colors"] == [(0, 255, 64)]
        assert svc.status()["mode"] == "Static"
    finally:
        fake.close()


@pytest.mark.parametrize("dropped", [r.UPDATEMODE, r.UPDATELEDS, r.RESIZEZONE])
def test_a_change_the_board_does_not_take_is_an_error_and_not_saved(tmp_path, dropped):
    """Family guard (PCM-READ-011): OpenRGB answers no write, so a dropped write must be
    found by reading the board back, reported as an error, and not saved as the choice."""
    fake = FakeOpenRGB(ignore={dropped})
    try:
        svc = r.RgbService(str(tmp_path / "c.json"), port=fake.port, timeout=1.0)
        code, out = svc.change({"mode": "Static", "color": "#00ff40", "brightness": 100,
                                "zone_sizes": {"JRAINBOW1": 4}})
        assert code == 502, out
        assert "did not" in out["error"]
        assert svc.load_choice() == {}
    finally:
        fake.close()


def test_a_dropped_change_to_the_current_mode_is_an_error_and_not_saved(tmp_path):
    """PCM-READ-011 follow-up (PR #19 review): the board is already on Rainbow wave, so a
    dropped UPDATEMODE leaves the active mode as asked; its brightness and speed must still
    be checked."""
    fake = FakeOpenRGB(ignore={r.UPDATEMODE})
    try:
        svc = r.RgbService(str(tmp_path / "c.json"), port=fake.port, timeout=1.0)
        code, out = svc.change({"mode": "Rainbow wave", "brightness": 50, "speed": 100})
        assert code == 502, out
        assert "Rainbow wave" in out["error"]
        assert svc.load_choice() == {}
    finally:
        fake.close()


def test_fake_drops_a_mode_whose_speed_is_out_of_its_range(tmp_path):
    """The fake refuses what OpenRGB refuses: a speed outside the mode's range."""
    fake = FakeOpenRGB()
    try:
        c = r.Client(port=fake.port).connect()
        b = c.controller(0)
        m = dict(b["modes"][1])                     # Static: speed range 0..0
        m["speed"] = 1
        c.update_mode(0, 1, m)
        assert c.controller(0)["active_mode"] == 2  # still Rainbow wave
        c.close()
    finally:
        fake.close()
