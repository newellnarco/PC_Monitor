"""Unit tests for gpu_control.py (DESIGN.md F20): validation, presets, fan curve and
heat override, nvidia-smi commands, GPU Tweak II detection."""
import pytest

import gpu_control as g

LIM = {"power_min": 100.0, "power_max": 450.0, "power_default": 450.0, "clock_max": 2100.0}


def manual(**kw):
    return dict({"power_w": 300, "clock_cap": None, "fan": {"mode": "auto"}}, **kw)


# ------------------------------------------------------------------ validation
def test_presets_are_valid_and_inside_the_cards_limits():
    for name in g.PRESET_ORDER:
        s = g.validate({"preset": name}, LIM)
        assert s["preset"] == name
        assert s["power_w"] == "default" or LIM["power_min"] <= s["power_w"] <= LIM["power_max"]
    assert set(g.PRESET_ORDER) == set(g.PRESETS)


def test_a_preset_outside_a_narrower_card_is_refused():
    small = dict(LIM, power_max=320.0, power_default=320.0)
    with pytest.raises(g.Invalid):
        g.validate({"preset": "gaming"}, small)        # 350 W > 320 W
    assert g.validate({"preset": "default"}, small)["power_w"] == "default"


def test_manual_values_are_accepted_and_rounded():
    s = g.validate(manual(power_w=350.4, clock_cap=1800), LIM)
    assert (s["power_w"], s["clock_cap"], s["preset"]) == (350, 1800, None)


@pytest.mark.parametrize("bad", [
    manual(power_w=99), manual(power_w=451), manual(power_w="300"), manual(power_w=True),
    manual(power_w=None), manual(power_w=float("nan")), manual(clock_cap=999),
    manual(clock_cap=2101), manual(clock_cap="max"), dict(manual(), extra=1),
    {"clock_cap": None}, {"preset": "turbo"}, {"preset": []}, {"preset": {}}, {"preset": None}, {"preset": "silent", "power_w": 300}, [], "x",
    manual(fan={"mode": "fixed", "pct": 29}), manual(fan={"mode": "fixed", "pct": 101}),
    manual(fan={"mode": "fixed"}), manual(fan={"mode": "max"}), manual(fan="auto"),
    manual(fan={"mode": "auto", "speed": 50}),
    manual(fan={"mode": "curve", "curve": [[50, 40]]}),
    manual(fan={"mode": "curve", "curve": [[50, 40], [50, 60]]}),     # temps not rising
    manual(fan={"mode": "curve", "curve": [[50, 60], [60, 40]]}),     # % falling
    manual(fan={"mode": "curve", "curve": [[30, 40], [60, 60]]}),     # below 40 C
    manual(fan={"mode": "curve", "curve": [[50, 20], [60, 60]]}),     # below the floor
    manual(fan={"mode": "curve", "curve": [[50, 40, 1], [60, 60]]}),
])
def test_bad_requests_are_refused_not_guessed(bad):
    with pytest.raises(g.Invalid):
        g.validate(bad, LIM)


def test_unreadable_or_implausible_limits_refuse_everything():
    for lim in ({}, dict(LIM, power_max="x"), dict(LIM, power_min=0),
                dict(LIM, power_default=500.0), dict(LIM, clock_max=900)):
        with pytest.raises(g.Invalid):
            g.validate({"preset": "default"}, lim)


# ------------------------------------------------------------------ fans
CURVE = [[50, 40], [60, 60], [70, 80], [78, 100]]


def test_curve_is_flat_outside_and_straight_between_points():
    assert [g.curve_pct(CURVE, t) for t in (20, 50, 55, 60, 74, 78, 95)] == [40, 40, 50, 60, 90, 100, 100]


def test_fan_targets_and_floor():
    assert g.fan_target({"mode": "auto"}, 60, False) == (None, False)
    assert g.fan_target({"mode": "fixed", "pct": 30}, 60, False) == (30, False)
    assert g.fan_target({"mode": "fixed", "pct": 10}, 60, False) == (g.FAN_FLOOR, False)
    assert g.fan_target({"mode": "curve", "curve": CURVE}, 55, False) == (50, False)


def test_heat_override_with_hysteresis_beats_every_mode():
    for fan in ({"mode": "auto"}, {"mode": "fixed", "pct": 30}, {"mode": "curve", "curve": CURVE}):
        assert g.fan_target(fan, 80, False) == (100, True)
        assert g.fan_target(fan, 76, True) == (100, True)       # still hot until below 75
        assert g.fan_target(fan, 74, True)[1] is False
        assert g.fan_target(fan, 79, False)[1] is False


def test_no_temperature_reading_fails_safe():
    assert g.fan_target({"mode": "fixed", "pct": 30}, None, False) == (100, False)
    assert g.fan_target({"mode": "auto"}, None, False) == (None, False)
    assert g.fan_target({"mode": "auto"}, None, True) == (100, True)


# ------------------------------------------------------------------ nvidia-smi
def test_exact_nvidia_smi_commands():
    s = g.validate(manual(power_w=350, clock_cap=1700), LIM)
    assert g.nvsmi_commands(s, LIM) == [["nvidia-smi", "-pl", "350"],
                                        ["nvidia-smi", "-lgc", "210,1700"]]
    d = g.validate({"preset": "default"}, LIM)
    assert g.nvsmi_commands(d, LIM) == [["nvidia-smi", "-pl", "450"], ["nvidia-smi", "-rgc"]]


# ------------------------------------------------------------------ conflicts and warnings
def test_gputweak_detection():
    assert g.gputweak_conflict(["python.exe", "GPUTweakII.exe"], False) == {
        "gputweak_running": True, "gputweak_autostart": False}
    assert g.gputweak_conflict(["python.exe", None], True) == {
        "gputweak_running": False, "gputweak_autostart": True}


def test_performance_warning_only_for_a_recent_hard_shut_off():
    now = 1_000_000_000.0
    hard = {"end": now - 86400, "msg": "PC hard shut off (power cut, reset or freeze). Last readings: x"}
    assert g.performance_warning([hard], now)
    assert not g.performance_warning([dict(hard, end=now - 31 * 86400)], now)
    assert not g.performance_warning([{"end": now, "msg": "mains low"}, {"bad": 1}, "x"], now)


# ------------------------------------------------------------------ elevated task setup
def _setup_script():
    import pathlib
    return (pathlib.Path(__file__).resolve().parents[2] / "gpu_setup.ps1").read_text(encoding="utf-8")


def test_the_elevated_helper_runs_isolated_from_admin_only_python():
    """PCM-GPU-005: the task's Python must ignore user site-packages and PYTHON* variables
    (-I), and setup refuses a Python folder that non-administrators can change. The ACL
    check itself was run on the Office PC (C:\\Python314 passes, per-user Pythons fail)."""
    s = _setup_script()
    assert s.count("-Argument ('-I \"{0}\"") == 2          # apply and watchdog
    check, register = s.index("Test-AdminOnlyFolder (Split-Path $Pythonw)"), s.index("Register-ScheduledTask")
    assert check < register, "the folder check must run before any task is registered"


def test_a_change_asked_for_while_the_helper_runs_is_queued_not_dropped():
    """PCM-GPU-006: IgnoreNew dropped a second change until the next logon."""
    s = _setup_script()
    apply_part = s[s.index("$set = "):s.index("-TaskName 'PC Monitor GPU' ")]
    assert "-MultipleInstances Queue" in apply_part and "IgnoreNew" not in apply_part
