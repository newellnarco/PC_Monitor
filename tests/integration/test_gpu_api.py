"""Integration tests (DESIGN.md F20): /api/gpu over a real socket, with a fake card,
fake scheduled tasks and the real elevated helper's apply() on the fake card."""
import http.client
import json
import subprocess
import threading
from http.server import ThreadingHTTPServer

import pytest

import gpu_helper
from gpu_service import GpuService

CARD = "180.00, 100.00, 450.00, 450.00, 2100"


class FakeSystem:
    """Stands in for nvidia-smi and schtasks; records every command."""

    def __init__(self, tasks=None, card=CARD):
        self.calls, self.card = [], card
        self.tasks = {"PC Monitor GPU": "Ready"} if tasks is None else tasks

    def __call__(self, args, timeout=20):
        self.calls.append(args)
        out, rc = "", 0
        if args[0] == "nvidia-smi":
            if any(a.startswith("--query-gpu=") for a in args):
                if self.card is None:
                    raise FileNotFoundError("nvidia-smi")
                fields = args[1].split("=", 1)[1].split(",")
                vals = dict(zip(["power.limit", "power.min_limit", "power.max_limit",
                                 "power.default_limit", "clocks.max.graphics"],
                                [x.strip() for x in self.card.split(",")]))
                out = ", ".join(vals[f] for f in fields)
        elif args[:2] == ["schtasks", "/Query"]:
            name = args[3]
            if name in self.tasks:
                out = f'"\\{name}","N/A","{self.tasks[name]}"'
            else:
                rc = 1
        return subprocess.CompletedProcess(args, rc, out, "")


@pytest.fixture
def gpu_api(srv, tmp_path, monkeypatch):
    helper = tmp_path / "gpu_helper.py"
    helper.write_text("# installed copy")
    fake = FakeSystem()
    svc = GpuService(data_dir=str(tmp_path / "data"), helper=str(helper), run=fake,
                     processes=lambda: ["python.exe"])
    monkeypatch.setattr(srv, "gpu", svc)
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), srv.Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    port = httpd.server_address[1]

    def call(method, path, body=None, origin=f"http://127.0.0.1:{srv.PORT}"):
        c = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        data = body if isinstance(body, (bytes, type(None))) else json.dumps(body).encode()
        c.request(method, path, body=data, headers={"Origin": origin} if origin else {})
        r = c.getresponse()
        out = r.read()
        c.close()
        return r.status, (json.loads(out) if out[:1] in (b"{", b"[") else out)
    yield call, fake, svc
    httpd.shutdown()
    httpd.server_close()


def test_get_reports_limits_presets_and_readiness(gpu_api):
    call, fake, svc = gpu_api
    status, st = call("GET", "/api/gpu")
    assert status == 200 and st["available"] and st["helper_ready"]
    assert st["limits"] == {"power_min": 100.0, "power_max": 450.0, "power_default": 450.0,
                            "clock_max": 2100.0}
    assert st["now"] == {"power_limit": 180.0}
    assert list(st["presets"]) == ["silent", "gaming", "performance", "default"]
    assert st["conflict"] == {"gputweak_running": False, "gputweak_autostart": False}


def test_no_nvidia_gpu_is_reported_not_crashed(gpu_api):
    call, fake, svc = gpu_api
    fake.card = None
    status, st = call("GET", "/api/gpu")
    assert status == 200 and not st["available"] and "NVIDIA" in st["error"]
    assert call("POST", "/api/gpu", {"preset": "gaming"})[0] == 409


def test_preset_saves_the_request_and_starts_the_helper_task(gpu_api):
    call, fake, svc = gpu_api
    status, out = call("POST", "/api/gpu", {"preset": "gaming"})
    assert status == 200 and out == {"request": {"preset": "gaming"}}
    assert json.load(open(svc.request_file)) == {"preset": "gaming"}
    assert ["schtasks", "/Run", "/TN", "PC Monitor GPU"] in fake.calls
    assert not any(c[0] == "nvidia-smi" and c[1] in ("-pl", "-lgc", "-rgc") for c in fake.calls), \
        "the server itself must never change the GPU (it is not elevated)"


def test_the_helper_applies_the_saved_request_with_exact_commands(gpu_api):
    call, fake, svc = gpu_api
    call("POST", "/api/gpu", {"power_w": 320, "clock_cap": 1800, "fan": {"mode": "auto"}})
    res = gpu_helper.apply(json.load(open(svc.request_file)), run=fake)
    assert res["ok"] and res["applied"]["power_w"] == 320
    assert ["nvidia-smi", "-pl", "320"] in fake.calls
    assert ["nvidia-smi", "-lgc", "210,1800"] in fake.calls


def test_the_helper_revalidates_a_tampered_request(gpu_api):
    call, fake, svc = gpu_api
    res = gpu_helper.apply({"power_w": 900, "clock_cap": None}, run=fake)
    assert not res["ok"] and "power limit" in res["error"]
    assert not any(c[:2] == ["nvidia-smi", "-pl"] for c in fake.calls)


@pytest.mark.parametrize("body", [b"not json", {"power_w": 50}, {"preset": "turbo"}, [1]])
def test_bad_bodies_get_400_and_nothing_runs(gpu_api, body):
    call, fake, svc = gpu_api
    assert call("POST", "/api/gpu", body)[0] == 400
    assert not any(c[:2] == ["schtasks", "/Run"] for c in fake.calls)


def test_other_origins_are_forbidden(gpu_api):
    call, fake, svc = gpu_api
    for path in ("/api/gpu", "/api/gpu/setup"):
        assert call("POST", path, {"preset": "gaming"}, origin="http://evil.example")[0] == 403
    assert fake.calls == []


def test_gputweak_running_or_starting_at_logon_blocks_changes(gpu_api):
    call, fake, svc = gpu_api
    svc.processes = lambda: ["GPUTweakII.exe"]
    assert call("POST", "/api/gpu", {"preset": "gaming"})[0] == 409
    svc.processes = lambda: []
    fake.tasks["GPU Tweak II"] = "Ready"
    status, out = call("POST", "/api/gpu", {"preset": "gaming"})
    assert status == 409 and "GPU Tweak II" in out["error"]
    fake.tasks["GPU Tweak II"] = "Disabled"
    assert call("POST", "/api/gpu", {"preset": "gaming"})[0] == 200


def test_changes_wait_for_setup(gpu_api):
    call, fake, svc = gpu_api
    del fake.tasks["PC Monitor GPU"]
    assert call("GET", "/api/gpu")[1]["helper_ready"] is False
    status, out = call("POST", "/api/gpu", {"preset": "gaming"})
    assert status == 409 and "not enabled" in out["error"]
