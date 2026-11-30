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


def test_now_returns_latest_snapshot(api, srv):
    srv.latest.update({"t": 1, "cpu": {"usage": 5}})
    status, ctype, body = api("GET", "/api/now")
    assert status == 200 and ctype == "application/json"
    assert json.loads(body) == {"t": 1, "cpu": {"usage": 5}}


def test_history_drops_rows_older_than_an_hour(api, srv):
    now = time.time()
    srv.history.extend([(now - 4000, 1, 2, 3), (now - 10, 40, 50, 30)])
    h = json.loads(api("GET", "/api/history")[2])
    assert h == {"t": [now - 10], "gpu": [40], "cpu": [50], "zone": [30]}


def test_settings_get_includes_choices(api):
    s = json.loads(api("GET", "/api/settings")[2])
    assert s["intervals"] == [1, 2, 5, 10, 30, 60] and s["list_max"] == 20
    assert s["interval"] == 1 and s["top_procs"] == 5
    assert s["fan_ranges"] == {"pump": [2000, 2600, 4200, 6000], "cpu_fan": [1, 400, 2200, 2800]}


def test_settings_post_fan_ranges(api, srv):
    hdr = {"Content-Type": "application/json", "Origin": "http://127.0.0.1:8765"}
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
                                                          "Origin": "http://127.0.0.1:8765"})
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
    assert api("POST", "/api/speedtest", "", {"Origin": "http://localhost:8765"})[0] == 200
    assert srv.speed_now.is_set()


def test_negative_content_length_is_refused(api, srv):
    """CodeRabbit PR #2: read(-1) reads to the end of the stream, so a negative length
    bypassed the body-size cap (and held the request open)."""
    for path in ("/api/log", "/api/settings"):
        status = api("POST", path, "{}", {"Content-Length": "-1"})[0]
        assert status == 400, path
