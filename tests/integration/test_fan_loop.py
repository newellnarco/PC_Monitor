"""Integration tests (DESIGN.md F20 step 2): the fan loop against a fake NVAPI. The real
NVAPI needs an NVIDIA card; its calls are checked on the Office PC at switch-over."""
import json
import threading

import pytest

import gpu_control as g
from gpu_fans import FanLoop, watchdog_due

CURVE = {"mode": "curve", "curve": [[50, 40], [60, 60], [70, 80], [78, 100]]}


class FakeNvapi:
    def __init__(self, fail_after=None, start_manual=False, writes_fail=False, status_fails=0):
        self.levels, self.calls, self.fail_after = [], 0, fail_after
        self.start_manual, self.writes_fail, self.status_fails = start_manual, writes_fail, status_fails

    def set_level(self, pct):
        self.calls += 1
        if self.writes_fail:                     # a non-elevated process (PCM-GPU-018)
            raise OSError("NVAPI fan control write needs administrator rights (status -137)")
        if self.fail_after is not None and self.calls > self.fail_after and pct is not None:
            raise OSError("NVAPI fan control write failed (status -5)")
        self.levels.append(pct)

    def status(self):
        if self.status_fails > 0:
            self.status_fails -= 1
            raise OSError("NVAPI fan status failed (status -6)")
        last = self.levels[-1] if self.levels else (50 if self.start_manual else None)
        return [{"id": i, "rpm": 0, "level": last or 0, "min": 30, "max": 100,
                 "manual": last is not None} for i in (1, 2)]


@pytest.fixture
def make(tmp_path):
    def mk(setting, temps, api=None):
        api = api or FakeNvapi()
        it = iter(temps)
        loop = FanLoop(lambda: api, lambda: setting, lambda: next(it),
                       str(tmp_path / "fan_heartbeat.json"), sleep=lambda s: None)
        return loop, api
    return mk


def test_curve_follows_temperature_and_beats(make, tmp_path):
    loop, api = make(CURVE, [45, 55, 74])
    assert [loop.step() for _ in range(3)] == [40, 50, 90]
    assert api.levels == [40, 50, 90]
    assert json.load(open(tmp_path / "fan_heartbeat.json"))["t"] > 0
    assert loop.state["coolers"][0]["manual"]


def test_auto_setting_writes_auto_once_then_only_when_needed(make):
    loop, api = make({"mode": "auto"}, [40, 60, 81, 77, 74])
    out = [loop.step() for _ in range(5)]
    assert out == [None, None, 100, 100, None]          # heat override, then back to auto
    # fans already on auto get no write on the first pass (PCM-GPU-018); after the heat
    # override they are put back on auto once
    assert api.levels == [100, 100, None]


def test_fans_already_on_auto_are_left_alone(make):
    """PCM-GPU-018: on the Office PC the server (not elevated) wrote "auto" on its first pass,
    NVAPI refused (status -137) and the card showed a fan error with nothing chosen."""
    api = FakeNvapi(writes_fail=True)
    loop, _ = make({"mode": "auto"}, [40, 45, 50], api)
    assert [loop.step() for _ in range(3)] == [None, None, None]
    assert api.calls == 0 and loop.state["error"] is None


def test_fans_left_manual_are_put_back_on_auto(make):
    """An earlier server killed while driving the fans: the first pass still restores auto."""
    api = FakeNvapi(start_manual=True)
    loop, _ = make({"mode": "auto"}, [40, 45], api)
    loop.step()
    loop.step()
    assert api.levels == [None]


def test_fans_left_manual_are_restored_after_reads_recover(make):
    """CodeRabbit PR #14: three failed reads end in restore_auto, which writes nothing while the
    fan state is unknown. It must stay unknown, so the first read that works still finds the
    manual fans and puts them on auto."""
    api = FakeNvapi(start_manual=True, status_fails=3)
    loop, _ = make({"mode": "auto"}, iter(lambda: 40, None), api)
    sleeps = []

    def sleep(s):
        sleeps.append(s)
        if api.levels or len(sleeps) > 20:      # bounded, so a regression fails, not hangs
            loop.stop_event.set()
    loop.sleep = sleep
    loop.run()
    assert 30 in sleeps and api.levels == [None]


def test_fixed_level_has_a_floor(make):
    loop, api = make({"mode": "fixed", "pct": 10}, [40])
    assert loop.step() == g.FAN_FLOOR


def test_missing_temperature_runs_manual_fans_at_full_speed(make):
    loop, api = make({"mode": "fixed", "pct": 40}, [None])
    assert loop.step() == 100


def test_stopping_puts_fans_back_on_auto(make):
    loop, api = make(CURVE, iter(lambda: 60, None))
    loop.sleep = lambda s: loop.stop_event.set()
    t = threading.Thread(target=loop.run)
    t.start()
    t.join(5)
    assert not t.is_alive()
    assert api.levels[-1] is None and api.levels[0] == 60


def test_three_failures_in_a_row_put_fans_on_auto(make):
    api = FakeNvapi(fail_after=1)
    loop, _ = make(CURVE, iter(lambda: 60, None), api)
    sleeps = []

    def sleep(s):
        sleeps.append(s)
        if len(sleeps) >= 6:
            loop.stop_event.set()
    loop.sleep = sleep
    loop.run()
    assert api.levels[0] == 60 and None in api.levels   # restored after the failures
    assert loop.state["error"] and 30 in sleeps


def test_watchdog_rules():
    now = 1000.0
    assert not watchdog_due({"t": now - 60}, now, coolers_manual=False)
    assert not watchdog_due({"t": now - 5}, now, coolers_manual=True)
    assert watchdog_due({"t": now - 16}, now, coolers_manual=True)
    assert watchdog_due({"t": now - 16, "manual": True}, now, coolers_manual=True)
    # PCM-GPU-024: fans PC Monitor never drove, or already handed back, are someone else's
    assert not watchdog_due(None, now, coolers_manual=True)
    assert not watchdog_due({"t": "x"}, now, coolers_manual=True)
    assert not watchdog_due({"t": now - 600, "manual": False}, now, coolers_manual=True)


def test_helper_watchdog_restores_auto_only_when_the_server_stopped(tmp_path):
    import gpu_helper
    beat = tmp_path / "fan_heartbeat.json"
    api = FakeNvapi()
    api.levels.append(60)                               # fans manual
    beat.write_text(json.dumps({"t": 1000.0}))
    assert not gpu_helper.watchdog(lambda: api, str(beat), now=1010.0, run=Sys())
    assert api.levels == [60]
    assert gpu_helper.watchdog(lambda: api, str(beat), now=1020.0, run=Sys())
    assert api.levels == [60, None]
    assert not gpu_helper.watchdog(lambda: api, str(beat), now=5000.0, run=Sys())   # already auto


@pytest.mark.parametrize("case", ["no heartbeat", "handed back", "gpu tweak", "tweak unknown"])
def test_the_watchdog_never_takes_the_fans_from_another_program(tmp_path, case):
    """PCM-GPU-024: with no fan loop running, the watchdog put GPU Tweak II's manual fan speed
    back on driver auto every minute. It may only undo a manual speed PC Monitor left."""
    import gpu_helper
    beat = tmp_path / "fan_heartbeat.json"
    if case != "no heartbeat":
        beat.write_text(json.dumps({"t": 1000.0, "manual": case != "handed back"}))
    sys = {"gpu tweak": Sys(running=("GPUTweakII.exe",)), "tweak unknown": Sys(rc=1)}.get(case, Sys())
    api = FakeNvapi()
    api.levels.append(53)                               # GPU Tweak II's manual 53 %
    for t in (5000.0, 5060.0):
        assert not gpu_helper.watchdog(lambda: api, str(beat), now=t, run=sys)
    assert api.levels == [53]


def test_the_watchdog_hands_back_once_then_leaves_a_later_manual_speed_alone(tmp_path):
    import gpu_helper
    beat = tmp_path / "fan_heartbeat.json"
    beat.write_text(json.dumps({"t": 1000.0, "manual": True}))
    api = FakeNvapi()
    api.levels.append(60)
    assert gpu_helper.watchdog(lambda: api, str(beat), now=1100.0, run=Sys())
    api.levels.append(53)                               # the person then sets a speed elsewhere
    assert not gpu_helper.watchdog(lambda: api, str(beat), now=1200.0, run=Sys())
    assert api.levels == [60, None, 53]


def test_the_loop_marks_the_fans_handed_back_when_it_returns_them_to_auto(make, tmp_path):
    loop, api = make({"mode": "fixed", "pct": 70}, [50, 50])
    loop.step()
    assert json.load(open(tmp_path / "fan_heartbeat.json"))["manual"] is True
    loop.setting = lambda: {"mode": "auto"}
    loop.step()
    assert json.load(open(tmp_path / "fan_heartbeat.json"))["manual"] is False


# ---- PCM-GPU-023: the loop runs in the elevated helper and publishes its state
import subprocess  # noqa: E402

import gpu_helper  # noqa: E402


def test_each_pass_publishes_the_state_for_the_server(tmp_path):
    api = FakeNvapi()
    state = tmp_path / "fan_state.json"
    loop = FanLoop(lambda: api, lambda: {"mode": "fixed", "pct": 70}, lambda: 50,
                   str(tmp_path / "hb.json"), sleep=lambda s: None, state_file=str(state))
    loop.run_once()
    got = json.load(open(state))
    assert (got["mode"], got["pct"], got["error"]) == ("fixed", 70, None) and got["t"] > 0
    api.writes_fail = True                          # a failed pass is published too
    loop.run_once()
    assert "administrator" in json.load(open(state))["error"]


class Sys:
    def __init__(self, running=("python.exe",), temp="55", rc=0):
        self.running, self.temp, self.rc, self.calls = list(running), temp, rc, []

    def __call__(self, args, timeout=20):
        self.calls.append(args[0])
        if args[0] == "tasklist":
            out = "\n".join(f'"{n}","1","Console","1","1 K"' for n in self.running)
            return subprocess.CompletedProcess(args, self.rc, out, "")
        return subprocess.CompletedProcess(args, self.rc, self.temp + "\n", "")


@pytest.fixture
def reader(tmp_path):
    req = tmp_path / "gpu_request.json"

    def mk(content, sys=None, clock=lambda: 0.0):
        if content is not None:
            req.write_text(content if isinstance(content, str) else json.dumps(content))
        return gpu_helper.fan_setting_reader(str(req), str(tmp_path / "gpu_request.lock"),
                                             run=sys or Sys(), clock=clock)
    return mk


def test_the_helper_follows_the_saved_fan_choice(reader):
    assert reader({"preset": "performance"})()["mode"] == "curve"
    assert reader({"power_w": 300, "clock_cap": None, "fan": {"mode": "fixed", "pct": 80}})() == \
        {"mode": "fixed", "pct": 80}


@pytest.mark.parametrize("content", [None, "not json", {"fan": {"mode": "fixed", "pct": 900}}])
def test_the_helper_leaves_the_fans_to_the_driver_without_a_valid_choice(reader, content):
    assert reader(content)() is None


@pytest.mark.parametrize("sys", [Sys(running=("GPUTweakII.exe",)), Sys(rc=1)])
def test_the_helper_leaves_the_fans_alone_while_gpu_tweak_runs_or_cant_be_checked(reader, sys):
    assert reader({"preset": "performance"}, sys=sys)() == gpu_helper.SUSPENDED


@pytest.mark.parametrize("start_manual", [False, True])
def test_a_suspended_loop_writes_nothing_even_when_the_gpu_is_hot(make, start_manual):
    """CodeRabbit PR #20: while GPU Tweak II owns the fans (or that can't be checked) the
    heat override must not write 100 % every pass; fans we left manual go back to auto once."""
    api = FakeNvapi(start_manual=start_manual)
    loop, _ = make(gpu_helper.SUSPENDED, [85, 90, 95], api)
    assert [loop.step() for _ in range(3)] == [None, None, None]
    assert api.levels == ([None] if start_manual else [])
    assert loop.state["mode"] == "suspended" and not loop.state["hot"]


def test_a_failed_temperature_read_is_published_with_the_full_speed_fail_safe(tmp_path):
    """CodeRabbit PR #20 (read-status): the loop runs the fans at 100 % without a reading and
    the state says why; the note clears once a read works."""
    sys, now = Sys(temp="bad"), [0.0]
    temp = gpu_helper.smi_temp(run=sys, clock=lambda: now[0])
    state = tmp_path / "fan_state.json"
    loop = FanLoop(lambda: FakeNvapi(), lambda: {"mode": "fixed", "pct": 50}, temp,
                   str(tmp_path / "hb.json"), sleep=lambda s: None, state_file=str(state))
    loop.run_once()
    got = json.load(open(state))
    assert got["pct"] == 100 and got["error"] is None
    assert got["temp_error"].startswith("could not read the GPU temperature (ValueError")
    now[0], sys.temp = 5.0, "60"
    loop.run_once()
    got = json.load(open(state))
    assert (got["pct"], got["temp_error"]) == (50, None)


def test_gpu_tweak_is_checked_every_10_seconds_not_every_pass(reader):
    sys, now = Sys(), [0.0]
    setting = reader({"preset": "performance"}, sys=sys, clock=lambda: now[0])
    for t in (0, 1, 5, 9.9, 10, 11):
        now[0] = t
        setting()
    assert sys.calls.count("tasklist") == 2


def test_the_helper_reads_the_gpu_temperature_at_most_every_2_seconds():
    sys, now = Sys(temp="61"), [0.0]
    temp = gpu_helper.smi_temp(run=sys, clock=lambda: now[0])
    assert [temp() for _ in range(3)] == [61.0] * 3 and sys.calls.count("nvidia-smi") == 1
    now[0] = 2.0
    sys.temp = "bad"
    assert temp() is None                      # a failed read gives no temperature
    assert "could not read the GPU temperature" in temp.error
