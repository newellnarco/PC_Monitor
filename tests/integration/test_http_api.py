"""Integration tests: server.py's HTTP handler over a real socket."""
import http.client
import json
import threading
import time
from http.server import ThreadingHTTPServer

import pytest


@pytest.fixture
def api(srv):
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), srv.Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    port = httpd.server_address[1]

    def call(method, path, body=None, headers=None):
        c = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        c.request(method, path, body=body, headers=headers or {})
        r = c.getresponse()
        data = r.read()
        c.close()
        return r.status, r.getheader("Content-Type"), data
    yield call
    httpd.shutdown()
    httpd.server_close()


def test_index_page_served(api):
    for path in ("/", "/index.html", "/?app=1"):
        status, ctype, body = api("GET", path)
        assert status == 200 and ctype.startswith("text/html")
        assert b'id="status"' in body


def test_unknown_path_is_404(api):
    assert api("GET", "/nope")[0] == 404


@pytest.mark.parametrize("path", ["/api/gpu", "/api/rgb"])
def test_the_removed_hardware_control_routes_are_gone(api, path):
    """PCM-GPU-025: the GPU controls and Lighting APIs were removed (owner, 2026-12-01)."""
    assert api("GET", path)[0] == 404
    assert api("POST", path, b"{\"preset\": \"gaming\"}")[0] == 403


def test_now_returns_latest_snapshot(api, srv):
    srv.latest.update({"t": 1, "cpu": {"usage": 5}})
    status, ctype, body = api("GET", "/api/now")
    assert status == 200 and ctype == "application/json"
    assert json.loads(body) == {"t": 1, "cpu": {"usage": 5}}


def test_history_drops_rows_older_than_the_history_kept(api, srv):
    # (2026-11-30, DESIGN.md F18) history is kept for HISTORY_SECONDS (8 h), not one hour
    now = time.time()
    keep = srv.HISTORY_SECONDS
    assert keep == 8 * 3600 and srv.history.maxlen >= keep
    srv.history.extend([(now - keep - 400, 1, 2, 3), (now - 4000, 4, 5, 6), (now - 10, 40, 50, 30)])
    h = json.loads(api("GET", "/api/history")[2])
    assert h == {"t": [now - 4000, now - 10], "gpu": [4, 40], "cpu": [5, 50], "zone": [6, 30]}


def test_settings_get_includes_choices(api, srv):
    s = json.loads(api("GET", "/api/settings")[2])
    assert s["intervals"] == [1, 2, 5, 10, 30, 60] and s["list_max"] == 20
    assert s["history_seconds"] == srv.HISTORY_SECONDS
    assert s["interval"] == 1 and s["top_procs"] == 5
    assert s["fan_ranges"] == {"pump": [2000, 2600, 4200, 6000], "cpu_fan": [1, 400, 2200, 2800]}
    assert s["temp_targets"] == {"gpu": [167, 176], "cpu": [158, 176], "zone": [113, 131]}


def test_settings_round_trip_theme_and_font_scale(api, srv):
    """F26: the page saves the theme and font size at once and gets them back on reload."""
    s = json.loads(api("GET", "/api/settings")[2])
    assert (s["theme"], s["font_scale"]) == ("dark", 100)
    assert s["font_scales"] == [70, 80, 90, 100, 110, 120, 130]
    hdr = {"Content-Type": "application/json", "Origin": f"http://{srv.HOST}:{srv.PORT}"}
    status, _, data = api("POST", "/api/settings", json.dumps({"theme": "light", "font_scale": 90}), hdr)
    assert status == 200
    assert (json.loads(data)["theme"], json.loads(data)["font_scale"]) == ("light", 90)
    s = json.loads(api("GET", "/api/settings")[2])
    assert (s["theme"], s["font_scale"]) == ("light", 90)
    with open(srv.SETTINGS_FILE, encoding="utf-8") as f:
        saved = json.load(f)
    assert (saved["theme"], saved["font_scale"]) == ("light", 90)


def test_settings_post_temp_targets(api, srv):
    hdr = {"Content-Type": "application/json", "Origin": f"http://{srv.HOST}:{srv.PORT}"}
    body = json.dumps({"temp_targets": {"zone": [104, 122], "gpu": [180, 170]}})
    status, _, data = api("POST", "/api/settings", body, hdr)
    assert status == 200
    want = {"gpu": [167, 176], "cpu": [158, 176], "zone": [104, 122]}
    assert json.loads(data)["temp_targets"] == want
    with open(srv.SETTINGS_FILE, encoding="utf-8") as f:
        assert json.load(f)["temp_targets"] == want


def test_settings_post_fan_ranges(api, srv):
    hdr = {"Content-Type": "application/json", "Origin": f"http://{srv.HOST}:{srv.PORT}"}
    body = json.dumps({"fan_ranges": {"pump": [1500, 2500, 4000, 5000], "cpu_fan": [1, 2, 3]}})
    status, _, data = api("POST", "/api/settings", body, hdr)
    assert status == 200
    want = {"pump": [1500, 2500, 4000, 5000], "cpu_fan": [1, 400, 2200, 2800]}
    assert json.loads(data)["fan_ranges"] == want
    assert json.loads(api("GET", "/api/settings")[2])["fan_ranges"] == want
    with open(srv.SETTINGS_FILE, encoding="utf-8") as f:
        assert json.load(f)["fan_ranges"] == want


def test_settings_post_validates_and_persists(api, srv):
    body = json.dumps({"interval": 5, "top_procs": 99, "hidden": ["gpu"]})
    status, _, data = api("POST", "/api/settings", body, {"Content-Type": "application/json",
                                                          "Origin": f"http://{srv.HOST}:{srv.PORT}"})
    assert status == 200
    saved = json.loads(data)
    assert saved["interval"] == 5 and saved["top_procs"] == 5 and saved["hidden"] == ["gpu"]
    with open(srv.SETTINGS_FILE, encoding="utf-8") as f:
        assert json.load(f)["interval"] == 5


def test_settings_post_rejects_bad_json(api):
    assert api("POST", "/api/settings", "{nope")[0] == 400


def test_post_from_other_origin_is_forbidden(api, srv):
    status = api("POST", "/api/settings", json.dumps({"interval": 60}),
                  {"Origin": "http://evil.example"})[0]
    assert status == 403 and srv.settings["interval"] == 1
    assert api("POST", "/api/speedtest", "", {"Origin": "http://evil.example"})[0] == 403
    assert api("POST", "/api/other", "")[0] == 403


def test_speedtest_post_triggers_a_run(api, srv):
    assert api("POST", "/api/speedtest", "", {"Origin": f"http://localhost:{srv.PORT}"})[0] == 200
    assert srv.speed_now.is_set()


def test_negative_content_length_is_refused(api, srv):
    """CodeRabbit PR #2: read(-1) reads to the end of the stream, so a negative length
    bypassed the body-size cap (and held the request open)."""
    for path in ("/api/log", "/api/settings"):
        status = api("POST", path, "{}", {"Content-Length": "-1"})[0]
        assert status == 400, path


def test_a_settings_save_that_fails_changes_nothing(api, srv, tmp_path, monkeypatch):
    """CodeRabbit PR #14 (PCM-INPUT-004): settings were changed in memory before the file
    write; when the write failed the page said "not saved" while the change was live."""
    hdr = {"Content-Type": "application/json", "Origin": f"http://{srv.HOST}:{srv.PORT}"}
    monkeypatch.setattr(srv, "SETTINGS_FILE", str(tmp_path))       # a folder: open() fails
    before = json.loads(json.dumps(srv.settings))
    body = json.dumps({"psu_replaced_at": time.time() - 5, "events_shown": 9})
    status, _, _ = api("POST", "/api/settings", body, hdr)
    assert status == 400
    assert srv.settings == before


def test_a_settings_write_that_fails_midway_keeps_the_old_file(api, srv, monkeypatch):
    """CodeRabbit PR #14 (PCM-DATA-004): the file was opened in write mode, so a write that
    failed partway left a half file and the next start fell back to defaults."""
    hdr = {"Content-Type": "application/json", "Origin": f"http://{srv.HOST}:{srv.PORT}"}
    with open(srv.SETTINGS_FILE, "w", encoding="utf-8") as f:
        json.dump(srv.settings, f, indent=2)
    with open(srv.SETTINGS_FILE, encoding="utf-8") as f:
        on_disk = f.read()
    real_dump = json.dump

    def half_dump(obj, f, **kw):
        f.write('{"interval": ')                   # the disk fills partway through
        raise OSError("no space left on device")
    monkeypatch.setattr(srv.json, "dump", half_dump)
    status, _, _ = api("POST", "/api/settings", json.dumps({"events_shown": 9}), hdr)
    monkeypatch.setattr(srv.json, "dump", real_dump)
    assert status == 400
    with open(srv.SETTINGS_FILE, encoding="utf-8") as f:
        assert f.read() == on_disk


def test_a_power_supply_time_is_never_stored_in_the_future(srv):
    """CodeRabbit PR #14: a time up to 60 s ahead is accepted but stored as now, so a shut-off
    right after the click still counts."""
    srv.apply_settings({"psu_replaced_at": time.time() + 30})
    assert srv.settings["psu_replaced_at"] <= time.time()
@pytest.mark.parametrize("path", ["/api/settings", "/api/gpu", "/api/gpu/setup", "/api/rgb",
                                  "/api/speedtest", "/api/log", "/api/other"])
def test_refused_post_reads_the_body_before_answering(srv, path):
    """PCM-INPUT-006: a 403 sent without reading the body makes Windows reset the
    connection, so the page (and test_other_origins_are_forbidden) saw a reset, not 403.
    Checked on the handler directly: every byte of the body must be consumed."""
    import io
    body = json.dumps({"preset": "gaming", "pad": "x" * 5000}).encode()
    h = srv.Handler.__new__(srv.Handler)
    h.path = path
    h.headers = {"Origin": "http://evil.example", "Content-Length": str(len(body))}
    h.rfile = io.BytesIO(body)
    sent = []
    h._send = lambda b, ctype, code=200: sent.append(code)
    h.do_POST()
    assert sent == [403]
    assert h.rfile.tell() == len(body), "body left unread"


# PCM-PAGE-012: on the Office PC the last part of a reply was sometimes lost when the server
# closed the connection right after sending it. The server now waits for the client to close.
def _raw_get(port, path="/"):
    import socket
    s = socket.create_connection(("127.0.0.1", port), timeout=5)
    s.sendall(f"GET {path} HTTP/1.0\r\nHost: 127.0.0.1\r\n\r\n".encode())
    head = b""
    while b"\r\n\r\n" not in head:
        head += s.recv(65536)
    head, _, body = head.partition(b"\r\n\r\n")
    length = int([h for h in head.split(b"\r\n") if h.lower().startswith(b"content-length:")][0]
                 .split(b":")[1])
    while len(body) < length:
        body += s.recv(65536)
    return s, body


def test_the_server_waits_for_the_client_to_close_after_a_reply(srv):
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), srv.Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    try:
        for path in ("/", "/api/settings", "/nope"):
            s, body = _raw_get(httpd.server_address[1], path)
            s.settimeout(0.5)
            try:                                  # whole body read; the server must not close yet
                early = s.recv(1)
            except TimeoutError:
                early = None
            finally:
                s.close()
            assert early is None, f"{path}: server closed right after the reply ({early!r})"
            assert body
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_a_client_that_never_closes_frees_the_server_thread(srv, monkeypatch):
    monkeypatch.setattr(srv.Handler, "CLOSE_WAIT", 0.3)
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), srv.Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    try:
        s, _ = _raw_get(httpd.server_address[1], "/api/settings")
        s.settimeout(3)
        t0 = time.time()
        assert s.recv(1) == b""                   # the server closes after CLOSE_WAIT
        assert time.time() - t0 < 2
        s.close()
    finally:
        httpd.shutdown()
        httpd.server_close()
