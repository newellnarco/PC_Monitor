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
        self.query_rc = 0             # non-zero: the task listing itself fails
        self.query_out = None         # replaces the listing's output (exit 0)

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
            assert args == ["schtasks", "/Query", "/FO", "CSV", "/NH"], args
            if self.query_rc:
                rc = self.query_rc
            elif self.query_out is not None:
                out = self.query_out
            else:
                rows = {"Microsoft\\Windows\\Defrag\\ScheduledDefrag": "Ready", **self.tasks}
                out = "\n".join(f'"\\{n}","N/A","{st}"' for n, st in rows.items())   # Windows always has tasks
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
class QueryTimesOut(FakeSystem):
    """The task listing times out (a hung Task Scheduler service)."""

    def __call__(self, args, timeout=20):
        if args[:2] == ["schtasks", "/Query"]:
            self.calls.append(args)
            raise subprocess.TimeoutExpired(args, timeout)
        return super().__call__(args, timeout)


def test_a_failed_gputweak_task_query_blocks_changes_and_is_reported(gpu_api):
    """PCM-READ-005: "could not check" is not "no GPU Tweak II task"."""
    call, fake, svc = gpu_api
    svc.run = QueryTimesOut()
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


def test_overlapping_saves_are_published_and_started_one_at_a_time(gpu_api):
    """PCM-GPU-004: the server is threaded; each save publishes its request and starts the
    helper before the next save may publish. (What a queued helper later reads is the newest
    saved request: latest wins, PCM-GPU-004 correction.)"""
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


def test_a_listing_that_fails_blocks_changes(gpu_api):
    """PCM-READ-005 follow-up (CodeRabbit): a listing that returns an error is "could not
    check", not "GPU Tweak II has no task" and not "the helper task is missing"."""
    call, fake, svc = gpu_api
    fake.query_rc = 1
    st = call("GET", "/api/gpu")[1]
    assert st["conflict"]["check_failed"] and st["helper_disabled"] is False
    status, out = call("POST", "/api/gpu", {"preset": "gaming"})
    assert status == 409 and "could not check" in out["error"]
    assert not any(c[:2] == ["schtasks", "/Run"] for c in fake.calls)


def test_the_helper_refuses_when_it_cannot_list_tasks(tmp_path):
    """PCM-GPU-001 follow-up (CodeRabbit): the helper can't tell whether GPU Tweak II starts
    at logon, so it changes nothing."""
    fake = FakeSystem(tasks={"PC Monitor GPU": "Ready"})
    fake.query_rc = 1
    res = gpu_helper.apply({"preset": "performance"}, run=fake)
    assert not res["ok"] and "could not check" in res["error"]
    assert not any(c[0] == "nvidia-smi" and c[1] in ("-pl", "-lgc", "-rgc") for c in fake.calls)


class RunFailsWhileHelperReads(RunFails):
    """While the server is starting the task, a helper already running tries to read the
    request (CodeRabbit, PCM-GPU-002 follow-up)."""

    def __init__(self, svc, seen, **kw):
        super().__init__(**kw)
        self.svc, self.seen, self.reader = svc, seen, None

    def __call__(self, args, timeout=20):
        if args[:2] == ["schtasks", "/Run"]:
            self.reader = threading.Thread(target=gpu_helper.apply_file, args=(
                self.svc.request_file, self.svc.result_file, FakeSystem()))
            self.reader.start()
            time.sleep(0.2)               # the reader would see the new request here
        return super().__call__(args, timeout)


def test_a_running_helper_never_reads_a_choice_whose_start_failed(gpu_api, monkeypatch):
    call, fake, svc = gpu_api
    assert call("POST", "/api/gpu", {"preset": "gaming"})[0] == 200
    seen = []
    monkeypatch.setattr(gpu_helper, "apply", lambda req, run: seen.append(req) or {"ok": True})
    svc.run = RunFailsWhileHelperReads(svc, seen)
    assert call("POST", "/api/gpu", {"preset": "performance"})[0] == 500
    svc.run.reader.join(15)
    assert seen == [{"preset": "gaming"}]


@pytest.mark.parametrize("output", ["", "INFO: something unexpected\n"])
def test_an_empty_listing_blocks_changes_in_the_server_and_the_helper(gpu_api, output):
    """PCM-READ-007 (CodeRabbit): exit code 0 with no tasks in it proves nothing."""
    call, fake, svc = gpu_api
    fake.query_out = output
    status, out = call("POST", "/api/gpu", {"preset": "gaming"})
    assert status == 409 and "could not check" in out["error"]
    helper_fake = FakeSystem()
    helper_fake.query_out = output
    res = gpu_helper.apply({"preset": "performance"}, run=helper_fake)
    assert not res["ok"] and "could not check" in res["error"]
    assert not any(c[0] == "nvidia-smi" and c[1] in ("-pl", "-lgc", "-rgc") for c in helper_fake.calls)


class RunFailsWhileFansRead(RunFails):
    """While the server starts the task, the fan loop asks which fan setting to follow."""

    def __init__(self, svc, fan_setting, **kw):
        super().__init__(**kw)
        self.svc, self.fan_setting, self.seen = svc, fan_setting, []

    def __call__(self, args, timeout=20):
        if args[:2] == ["schtasks", "/Run"]:
            t = threading.Thread(target=lambda: self.seen.append(self.fan_setting()))
            t.start()
            t.join(5)
        return super().__call__(args, timeout)


def test_the_fans_never_follow_a_choice_whose_start_failed(gpu_api):
    """PCM-GPU-012 (CodeRabbit): the fan loop read the request without the lock. Since
    PCM-GPU-023 the loop runs in the elevated helper and reads it with fan_setting_reader."""
    call, fake, svc = gpu_api
    fan_setting = gpu_helper.fan_setting_reader(svc.request_file, svc.lock_file, run=FakeSystem())
    assert call("POST", "/api/gpu", {"preset": "silent"})[0] == 200
    silent = fan_setting()
    assert silent and silent["mode"] == "curve"
    svc.run = RunFailsWhileFansRead(svc, fan_setting)
    assert call("POST", "/api/gpu", {"preset": "performance"})[0] == 500
    assert svc.run.seen == [silent]
    assert fan_setting() == silent


# ---- PCM-GPU-023: the elevated helper drives the fans; the server only shows them
def _installed(tmp_path, same=True):
    """An installed helper folder with copies of the app's helper files."""
    import gpu_service
    inst = tmp_path / "Program Files" / "PC Monitor"
    inst.mkdir(parents=True)
    app = os.path.dirname(os.path.abspath(gpu_service.__file__))
    for n in gpu_service.HELPER_FILES:
        data = open(os.path.join(app, n), "rb").read()
        (inst / n).write_bytes(data if same or n != "gpu_fans.py" else data + b"# old\n")
    return str(inst / "gpu_helper.py")


def _svc(tmp_path, tasks, same=True, clock=None):
    fake = FakeSystem(tasks=tasks)
    svc = GpuService(data_dir=str(tmp_path / "data"), helper=_installed(tmp_path, same), run=fake,
                     processes=lambda: ["python.exe"], read_coolers=lambda: [{"id": 1, "rpm": 0}],
                     clock=clock or time.time)
    svc.fans = True
    return svc, fake


FANS_READY = {"PC Monitor GPU": "Ready", "PC Monitor GPU fans": "Running"}


def test_the_helper_is_current_only_when_its_files_match_the_app(tmp_path):
    assert _svc(tmp_path / "a", FANS_READY)[0].helper_current()
    assert not _svc(tmp_path / "b", FANS_READY, same=False)[0].helper_current()


def test_the_card_shows_the_helpers_fresh_fan_state(tmp_path):
    svc, _ = _svc(tmp_path, FANS_READY)
    os.makedirs(os.path.dirname(svc.fan_state_file), exist_ok=True)
    with open(svc.fan_state_file, "w") as f:
        json.dump({"t": time.time(), "mode": "fixed", "pct": 100, "hot": False, "error": None,
                   "coolers": [{"id": 1, "rpm": 1500}]}, f)
    st = svc.state()
    assert st["helper_current"] and st["fans"]["pct"] == 100 and st["fans"]["error"] is None


@pytest.mark.parametrize("tasks,same,error", [
    ({"PC Monitor GPU": "Ready"}, True, "Update GPU controls"),       # helper from before the fan task
    (FANS_READY, False, "Update GPU controls"),                        # helper files out of date
    ({"PC Monitor GPU": "Ready", "PC Monitor GPU fans": "Disabled"}, True, "turned off"),
    (FANS_READY, True, "Starting"),                                    # task there, loop not publishing
])
def test_a_stale_fan_state_says_why_nothing_drives_the_fans(tmp_path, tasks, same, error):
    svc, _ = _svc(tmp_path, tasks, same)
    fans = svc.state()["fans"]
    assert error in fans["error"] and fans["mode"] == "auto" and fans["coolers"] == [{"id": 1, "rpm": 0}]


@pytest.mark.parametrize("tasks,same,needed", [
    ({"PC Monitor GPU": "Ready"}, True, True),          # helper current, fan task missing
    (FANS_READY, False, True),                          # helper files out of date
    (FANS_READY, True, False),
    ({"PC Monitor GPU": "Ready", "PC Monitor GPU fans": "Disabled"}, True, False),
])
def test_setup_is_offered_exactly_when_the_card_says_to_update(tmp_path, tasks, same, needed):
    """CodeRabbit PR #20: the message "click Update GPU controls" and the button agree."""
    svc, _ = _svc(tmp_path, tasks, same)
    st = svc.state()
    assert st["setup_needed"] is needed
    assert ("Update GPU controls" in (st["fans"]["error"] or "")) is needed


def test_the_fan_task_is_started_at_most_once_a_minute(tmp_path):
    now = [1000.0]
    svc, fake = _svc(tmp_path, FANS_READY, clock=lambda: now[0])
    starts = lambda: sum(c[:4] == ["schtasks", "/Run", "/TN", "PC Monitor GPU fans"] for c in fake.calls)  # noqa: E731
    for t in (1000, 1010, 1059):
        now[0] = t
        svc.state()
    assert starts() == 1
    now[0] = 1061
    svc.state()
    assert starts() == 2


def test_a_saved_change_starts_the_fan_task_right_away(gpu_api):
    call, fake, svc = gpu_api
    svc.fans = True
    assert call("POST", "/api/gpu", {"preset": "silent"})[0] == 200
    assert ["schtasks", "/Run", "/TN", "PC Monitor GPU fans"] in fake.calls


def test_the_server_never_writes_to_the_fans():
    """PCM-GPU-018 family: only the elevated helper may write to the fans. The server and the
    service it uses must not create a fan loop or call a fan write."""
    import gpu_service
    import server
    for mod in (server, gpu_service):
        src = open(mod.__file__, encoding="utf-8").read()
        assert "set_level" not in src and "FanLoop" not in src and "restore_auto" not in src, mod.__name__
