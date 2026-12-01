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


def test_performance_warning_ignores_shut_offs_before_the_power_supply_change():
    """PCM-GPU-019: the person replaced the power supply; shut-offs before that say nothing
    about the new one, and one after it brings the warning back."""
    now = 1_000_000_000.0
    hard = {"end": now - 3600, "msg": "PC hard shut off (power cut, reset or freeze). Last readings: x"}
    assert g.performance_warning([hard], now, since=None)
    assert not g.performance_warning([hard], now, since=now - 600)
    assert g.performance_warning([hard, dict(hard, end=now - 60)], now, since=now - 600)


def test_a_privilege_failure_says_administrator():
    """PCM-GPU-018: NVAPI status -137 (NVAPI_INVALID_USER_PRIVILEGE) is shown in plain words;
    other failures keep the generic text."""
    import gpu_fans
    with pytest.raises(gpu_fans.NvapiError, match="needs administrator rights"):
        gpu_fans.Nvapi._check(-137, "fan control write")
    with pytest.raises(gpu_fans.NvapiError, match=r"fan control write failed \(status -5\)"):
        gpu_fans.Nvapi._check(-5, "fan control write")
    gpu_fans.Nvapi._check(0, "fan control write")


# ------------------------------------------------------------------ elevated task setup
def _setup_script():
    import pathlib
    return (pathlib.Path(__file__).resolve().parents[2] / "gpu_setup.ps1").read_text(encoding="utf-8")


def test_setup_stops_every_task_using_the_private_python_before_replacing_it():
    """CodeRabbit PR #20: Windows won't delete a running pythonw.exe, so the fan loop (and the
    other tasks on the private Python copy) must be turned off and stopped before
    Copy-PrivatePython, turned back on afterwards, and the loop started only at the end."""
    s = _setup_script()
    copy = s.index("Copy-PrivatePython $src $runtime")
    assert "$runtimeTasks = 'PC Monitor GPU fans', 'PC Monitor GPU watchdog', 'PC Monitor GPU'" in s
    assert s.index("Disable-ScheduledTask -TaskName $t") < copy
    assert s.index("Stop-ScheduledTask -TaskName $t") < copy
    assert s.index("Disable-ScheduledTask") < s.index("try {")          # before any file is copied
    fin = s.index("} finally {")
    assert fin < s.index("Enable-ScheduledTask -TaskName $t")
    assert s.rindex("Register-ScheduledTask -TaskName 'PC Monitor GPU fans'") < \
        s.index("Start-ScheduledTask -TaskName 'PC Monitor GPU fans'")
    assert s.count("Start-ScheduledTask") == 1 and s.index("Start-ScheduledTask") > fin


def test_the_elevated_helper_runs_isolated_from_admin_only_python():
    """PCM-GPU-005: the task's Python must ignore user site-packages and PYTHON* variables
    (-I), and setup refuses a Python folder that non-administrators can change. The ACL
    check itself was run on the Office PC (C:\\Python314 passes, per-user Pythons fail)."""
    s = _setup_script()
    tasks = s.count("Register-ScheduledTask -TaskName")      # apply, watchdog, fans (PCM-GPU-023)
    assert tasks == 3 and s.count("-Argument ('{0} \"{1}\" ") == tasks and s.count("-f $py, ") == tasks
    assert "$py = '-I -S -B -X \"pycache_prefix={0}\"' -f $cache" in s
    check, register = s.index("Test-AdminOnlyTree $dest"), s.index("Register-ScheduledTask")
    assert check < register, "the folder check must run before any task is registered"


def test_a_change_asked_for_while_the_helper_runs_is_queued_not_dropped():
    """PCM-GPU-006: IgnoreNew dropped a second change until the next logon."""
    s = _setup_script()
    apply_part = s[s.index("$set = "):s.index("-TaskName 'PC Monitor GPU' ")]
    assert "-MultipleInstances Queue" in apply_part and "IgnoreNew" not in apply_part


# ------------------------------------------------------------ CodeRabbit follow-ups, PR #11
def test_the_request_lock_is_exclusive_and_times_out(tmp_path):
    """PCM-GPU-002 follow-up: the server and the helper share this lock."""
    import time
    lock = str(tmp_path / "d" / "gpu_request.lock")
    with g.file_lock(lock):
        t = time.monotonic()
        with pytest.raises(TimeoutError):
            with g.file_lock(lock, timeout=0.2):
                pass
        assert time.monotonic() - t >= 0.2
    with g.file_lock(lock, timeout=0.2):          # released after the first holder
        pass


def test_the_request_lock_opens_a_file_it_may_only_read(tmp_path):
    """The elevated helper may create the lock file first; the server, not elevated, can
    then only read it. Locking must still work."""
    import os
    import stat
    lock = tmp_path / "gpu_request.lock"
    lock.write_bytes(b"")
    os.chmod(lock, stat.S_IREAD)
    try:
        with g.file_lock(str(lock), timeout=0.2):
            pass
    finally:
        os.chmod(lock, stat.S_IREAD | stat.S_IWRITE)


def test_task_states_reads_the_full_listing():
    """PCM-READ-005 follow-up: one listing tells "absent" from "could not ask"."""
    listing = ('"\\PC Monitor GPU","N/A","Ready"\n'
               '"\\GPU Tweak II","12/1/2026 9:00:00 AM","Disabled"\n'
               '"\\Microsoft\\Windows\\X","N/A","Running"\n'
               '"\\PC Monitor GPU","N/A","Running"\n'      # second trigger row: first wins
               'Folder: \\\n'
               '\n')
    st = g.task_states(listing)
    assert st["\\PC Monitor GPU"] == "Ready" and st["\\GPU Tweak II"] == "Disabled"
    assert "\\PC Monitor GPU watchdog" not in st


@pytest.mark.parametrize("out", ["", "\n", "Folder: \\\n", "INFO: no tasks\n", 'not,"csv'])
def test_an_empty_or_unreadable_listing_is_not_proof_of_absence(out):
    """PCM-READ-007 (CodeRabbit): exit 0 with no task rows is a failed listing."""
    assert g.task_states(out) is None


def _helper_python_flags(prefix):
    """The flags gpu_setup.ps1 starts the helper's Python with, for this cache prefix."""
    import re
    import shlex
    fmt = re.search(r"\$py = '([^']*)' -f \$cache", _setup_script()).group(1)
    return shlex.split(fmt.replace("{0}", str(prefix)))


@pytest.mark.parametrize("flags_from_setup", [True, False])
def test_the_helper_python_ignores_planted_cache_files(tmp_path, flags_from_setup):
    """PCM-GPU-011 (CodeRabbit): a cache file next to the code can belong to the person, who
    can rewrite it; -B only stops writing them. With setup's flags Python never reads one.
    The control (plain -I -B) shows the planted cache would otherwise run."""
    import py_compile
    import subprocess
    import sys
    code = tmp_path / "code"
    code.mkdir()
    (code / "mod.py").write_text("print('planted')")
    py_compile.compile(str(code / "mod.py"), doraise=True,
                       invalidation_mode=py_compile.PycInvalidationMode.UNCHECKED_HASH)
    (code / "mod.py").write_text("print('source')")
    flags = _helper_python_flags(tmp_path / "admin_cache") if flags_from_setup else ["-I", "-B"]
    out = subprocess.run([sys.executable, *flags, "-c",
                          f"import sys; sys.path.insert(0, {str(code)!r}); import mod"],
                         capture_output=True, text=True, timeout=30)
    assert out.stdout.strip() == ("source" if flags_from_setup else "planted"), out


def test_the_helper_starts_with_setups_python_flags(tmp_path):
    """The helper (and gpu_control, gpu_fans) must load with -I -S: standard library only."""
    import subprocess
    import sys
    root = __import__("pathlib").Path(__file__).resolve().parents[2]
    out = subprocess.run([sys.executable, *_helper_python_flags(tmp_path / "c"), "-c",
                          f"import sys; sys.argv = ['x']; sys.path.insert(0, {str(root)!r}); "
                          "import gpu_helper, gpu_fans; sys.exit(gpu_helper.main(['x']))"],
                         capture_output=True, text=True, timeout=30)
    assert out.returncode == 2 and "Traceback" not in out.stderr, out   # 2: usage, printed


def test_the_helper_runs_from_a_checked_private_copy_of_python():
    """PCM-GPU-013 (CodeRabbit): a virtual environment's real standard library lives
    elsewhere, and the original install can change after setup. Setup refuses a venv, checks
    the source, copies it under Program Files, empties the cache folder, protects and checks
    everything under Program Files\\PC Monitor (PCM-GPU-015), and the tasks run the copy."""
    s = _setup_script()
    order = [s.index(x) for x in ("Test-PlainPython $src", "Test-AdminOnlyTree $src",
                                  "Copy-PrivatePython $src $runtime",
                                  "$Pythonw = Join-Path $runtime 'pythonw.exe'",
                                  "New-EmptyFolder $cache", "Protect-AdminOnly $dest",
                                  "Test-AdminOnlyTree $dest",
                                  "New-ScheduledTaskAction -Execute $Pythonw")]
    assert order == sorted(order), order


# PCM-GPU-023: the server and the elevated fan loop read the fan choice the same way
@pytest.mark.parametrize("req,mode", [
    ({"preset": "silent"}, "curve"), ({"preset": "gaming"}, "auto"),
    ({"power_w": 300, "clock_cap": None, "fan": {"mode": "fixed", "pct": 70}}, "fixed"),
])
def test_fan_from_request_reads_presets_and_manual_fans(req, mode):
    assert g.fan_from_request(req)["mode"] == mode


@pytest.mark.parametrize("req", [None, [], "x", {"preset": "nope"}, {"preset": 3},
                                 {"fan": {"mode": "fixed", "pct": 500}}, {"fan": "loud"}])
def test_fan_from_request_gives_driver_auto_for_anything_invalid(req):
    assert g.fan_from_request(req) is None
