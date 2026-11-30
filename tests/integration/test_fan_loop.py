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
    assert watchdog_due(None, now, coolers_manual=True)
    assert watchdog_due({"t": "x"}, now, coolers_manual=True)


def test_helper_watchdog_restores_auto_only_when_the_server_stopped(tmp_path):
    import gpu_helper
    beat = tmp_path / "fan_heartbeat.json"
    api = FakeNvapi()
    api.levels.append(60)                               # fans manual
    beat.write_text(json.dumps({"t": 1000.0}))
    assert not gpu_helper.watchdog(lambda: api, str(beat), now=1010.0)
    assert api.levels == [60]
    assert gpu_helper.watchdog(lambda: api, str(beat), now=1020.0)
    assert api.levels == [60, None]
    assert not gpu_helper.watchdog(lambda: api, str(beat), now=5000.0)   # already auto
