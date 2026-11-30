"""Integration tests (DESIGN.md F20): /api/gpu over a real socket, with a fake card,
fake scheduled tasks and the real elevated helper's apply() on the fake card."""
import http.client
import json
import os
import subprocess
import threading
import time
from http.server import ThreadingHTTPServer

import pytest

import gpu_helper
from gpu_service import GpuService

CARD = "180.00, 100.00, 450.00, 450.00, 2100"


class FakeSystem:
    """Stands in for nvidia-smi and schtasks; records every command."""

    def __init__(self, tasks=None, card=CARD, running=("python.exe",)):
        self.calls, self.card, self.running = [], card, list(running)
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
        elif args[0] == "tasklist":
            out = "\n".join(f'"{n}","1234","Console","1","10,000 K"' for n in self.running)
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
    assert st["conflict"] == {"gputweak_running": False, "gputweak_autostart": False,
                              "check_failed": False}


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


# ------------------------------------------------------------ CodeRabbit review of PR #11
class TimeoutOn(FakeSystem):
    """schtasks times out for the named task (a hung Task Scheduler service)."""

    def __init__(self, name, **kw):
        super().__init__(**kw)
        self.name = name

    def __call__(self, args, timeout=20):
        if args[:2] == ["schtasks", "/Query"] and args[3] == self.name:
            self.calls.append(args)
            raise subprocess.TimeoutExpired(args, timeout)
        return super().__call__(args, timeout)


def test_a_failed_gputweak_task_query_blocks_changes_and_is_reported(gpu_api):
    """PCM-READ-002: "could not check" is not "no GPU Tweak II task"."""
    call, fake, svc = gpu_api
    svc.run = TimeoutOn("GPU Tweak II")
    st = call("GET", "/api/gpu")[1]
    assert st["conflict"]["check_failed"] and not st["conflict"]["gputweak_autostart"]
    status, out = call("POST", "/api/gpu", {"preset": "gaming"})
    assert status == 409 and "could not check" in out["error"]
    assert not any(c[:2] == ["schtasks", "/Run"] for c in svc.run.calls)


def test_a_disabled_helper_task_is_not_ready(gpu_api):
    """PCM-GPU-003: a Disabled task never runs, so the controls must not look usable."""
    call, fake, svc = gpu_api
    fake.tasks["PC Monitor GPU"] = "Disabled"
    st = call("GET", "/api/gpu")[1]
    assert st["helper_ready"] is False and st["helper_disabled"] is True
    assert call("POST", "/api/gpu", {"preset": "gaming"})[0] == 409
    assert fake.tasks["PC Monitor GPU"] == "Disabled"            # never re-enabled by us


class RunFails(FakeSystem):
    def __call__(self, args, timeout=20):
        if args[:2] == ["schtasks", "/Run"]:
            self.calls.append(args)
            return subprocess.CompletedProcess(args, 1, "", "ERROR: access denied")
        return super().__call__(args, timeout)


def test_a_helper_that_cannot_start_leaves_the_previous_choice(gpu_api):
    """PCM-GPU-002: a refused change must not be applied at the next logon."""
    call, fake, svc = gpu_api
    assert call("POST", "/api/gpu", {"preset": "gaming"})[0] == 200
    svc.run = RunFails()
    assert call("POST", "/api/gpu", {"preset": "performance"})[0] == 500
    assert json.load(open(svc.request_file)) == {"preset": "gaming"}


def test_a_first_choice_that_cannot_start_leaves_no_request(gpu_api, tmp_path):
    call, fake, svc = gpu_api
    svc.run = RunFails()
    assert call("POST", "/api/gpu", {"preset": "performance"})[0] == 500
    assert not os.path.exists(svc.request_file)
    assert not [f for f in os.listdir(os.path.dirname(svc.request_file)) if f.endswith(".tmp")]


class SlowRun(FakeSystem):
    """Records, at each helper start, the request the helper would read."""

    def __init__(self, svc_ref, **kw):
        super().__init__(**kw)
        self.svc_ref, self.seen = svc_ref, []

    def __call__(self, args, timeout=20):
        if args[:2] == ["schtasks", "/Run"]:
            self.calls.append(args)
            time.sleep(0.05)              # another save would land here without the lock
            self.seen.append(json.load(open(self.svc_ref[0].request_file)))
            return subprocess.CompletedProcess(args, 0, "", "")
        return super().__call__(args, timeout)


def test_overlapping_saves_each_start_the_helper_on_their_own_request(gpu_api):
    """PCM-GPU-004: the server is threaded; saves are published and started one at a time."""
    call, fake, svc = gpu_api
    ref = [svc]
    svc.run = SlowRun(ref)
    names = ["silent", "gaming", "performance", "default"] * 2
    results = {}

    def post(i, name):
        results[i] = call("POST", "/api/gpu", {"preset": name})

    ts = [threading.Thread(target=post, args=(i, n)) for i, n in enumerate(names)]
    for t in ts:
        t.start()
    for t in ts:
        t.join(10)
    assert all(r[0] == 200 for r in results.values()), results
    assert sorted(s["preset"] for s in svc.run.seen) == sorted(names)


def test_the_helper_itself_refuses_while_gputweak_runs_or_starts_at_logon(tmp_path):
    """PCM-GPU-001: at logon the helper runs without the server's check, so it checks too."""
    for fake in (FakeSystem(running=["explorer.exe", "GPUTweakII.exe"]),
                 FakeSystem(tasks={"PC Monitor GPU": "Ready", "GPU Tweak II": "Ready"})):
        res = gpu_helper.apply({"preset": "performance"}, run=fake)
        assert not res["ok"] and "GPU Tweak II" in res["error"]
        assert not any(c[0] == "nvidia-smi" and c[1] in ("-pl", "-lgc", "-rgc") for c in fake.calls)
    ok = FakeSystem(tasks={"PC Monitor GPU": "Ready", "GPU Tweak II": "Disabled"})
    assert gpu_helper.apply({"preset": "gaming"}, run=ok)["ok"]


@pytest.mark.parametrize("content, error", [("null", "body must be an object"),
                                             ("{not json", "request unreadable")])
def test_the_helper_records_a_null_or_broken_request(tmp_path, content, error):
    """PCM-INPUT-003: JSON null used to crash the helper before it wrote a result."""
    req, res = tmp_path / "gpu_request.json", tmp_path / "gpu_result.json"
    req.write_text(content)
    fake = FakeSystem()
    assert gpu_helper.apply_file(str(req), str(res), run=fake) == 1
    out = json.load(open(res))
    assert not out["ok"] and error in out["error"]
    assert not any(c[0] == "nvidia-smi" and c[1] in ("-pl", "-lgc", "-rgc") for c in fake.calls)


def test_the_helper_with_no_request_changes_nothing(tmp_path):
    fake = FakeSystem()
    assert gpu_helper.apply_file(str(tmp_path / "none.json"), str(tmp_path / "r.json"), run=fake) == 0
    assert fake.calls == [] and not (tmp_path / "r.json").exists()
