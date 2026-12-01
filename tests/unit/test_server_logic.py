"""Unit tests for server.py's pure logic: settings validation, sensor parsing,
issue tracking and the permanent power log."""
import json
import os

import pytest


# ------------------------------------------------------------ apply_settings
def test_interval_accepts_only_known_values(srv):
    srv.apply_settings({"interval": 10})
    assert srv.settings["interval"] == 10
    srv.apply_settings({"interval": 7})
    srv.apply_settings({"interval": "5"})
    assert srv.settings["interval"] == 10


def test_list_lengths_must_be_ints_in_range(srv):
    srv.apply_settings({"top_procs": 20, "events_shown": 1})
    assert (srv.settings["top_procs"], srv.settings["events_shown"]) == (20, 1)
    for bad in (0, 21, 5.0, "5", True, None):
        srv.apply_settings({"top_procs": bad, "events_shown": bad})
    assert (srv.settings["top_procs"], srv.settings["events_shown"]) == (20, 1)


def test_hidden_cards_filtered_to_known_ids_in_card_order(srv):
    # (2026-11-30) the graph card is now three cards, see DESIGN.md F18
    srv.apply_settings({"hidden": ["temp_board", "bogus", "cpu"]})
    assert srv.settings["hidden"] == ["cpu", "temp_board"]
    srv.apply_settings({"hidden": "cpu"})          # not a list: ignored
    assert srv.settings["hidden"] == ["cpu", "temp_board"]


# ---- DESIGN.md F18: settings saved before the temperature graph became three cards
TEMP_CARDS = ["temp_gpu", "temp_cpu", "temp_board"]


def test_old_hidden_temps_card_hides_all_three(srv):
    srv.apply_settings({"hidden": ["temps", "gpu"]})
    assert srv.settings["hidden"] == ["gpu"] + TEMP_CARDS


def test_old_wide_temps_layout_splits_side_by_side(srv):
    srv.apply_settings({"layout": {"cpu": {"x": 0, "y": 0, "w": 300, "h": None},
                                   "temps": {"x": 0, "y": 348, "w": 1840, "h": 402}}})
    lay = srv.settings["layout"]
    assert "temps" not in lay and lay["cpu"] == {"x": 0, "y": 0, "w": 300, "h": None}
    boxes = [lay[c] for c in TEMP_CARDS]
    assert all(b["y"] == 348 and b["h"] == 402 and b["w"] >= 300 for b in boxes), boxes
    assert boxes[0]["x"] == 0 and boxes[-1]["x"] + boxes[-1]["w"] <= 1840
    for a, b in zip(boxes, boxes[1:]):               # left to right, one gap apart, no overlap
        assert b["x"] == a["x"] + a["w"] + 8


def test_old_narrow_temps_layout_stacks(srv):
    srv.apply_settings({"layout": {"temps": {"x": 308, "y": 500, "w": 616, "h": None}}})
    boxes = [srv.settings["layout"][c] for c in TEMP_CARDS]
    assert all(b["x"] == 308 and b["w"] == 616 and b["h"] is None for b in boxes), boxes
    assert boxes[0]["y"] == 500 and boxes[0]["y"] < boxes[1]["y"] < boxes[2]["y"]


def test_new_temperature_cards_win_over_old_temps(srv):
    new = {"temp_cpu": {"x": 0, "y": 0, "w": 400, "h": 300}}
    srv.apply_settings({"layout": {**new, "temps": {"x": 0, "y": 0, "w": 1840, "h": 402}},
                        "hidden": ["temps", "temp_gpu"]})
    assert srv.settings["layout"] == new
    assert srv.settings["hidden"] == ["temp_gpu"]      # the new list wins over the old id


def test_layout_is_sanitised_and_can_be_reset(srv):
    srv.apply_settings({"layout": {
        "cpu": {"x": 10.7, "y": 20, "w": 300, "h": 250.2},
        "gpu": {"x": 0, "y": 0, "w": 300},            # no height: auto
        "mem": {"x": "1", "y": 0, "w": 300},          # bad type: dropped
        "nope": {"x": 0, "y": 0, "w": 300},           # unknown card: dropped
    }})
    assert srv.settings["layout"] == {
        "cpu": {"x": 10, "y": 20, "w": 300, "h": 250},
        "gpu": {"x": 0, "y": 0, "w": 300, "h": None}}
    srv.apply_settings({"layout": None})
    assert srv.settings["layout"] is None
    srv.apply_settings({"layout": {"bad": 1}})        # nothing valid -> automatic
    assert srv.settings["layout"] is None


def test_window_geometry_needs_all_int_fields(srv):
    srv.apply_settings({"window": {"x": 1, "y": 2, "width": 800, "height": 600, "extra": 9}})
    assert srv.settings["window"] == {"x": 1, "y": 2, "width": 800, "height": 600}
    srv.apply_settings({"window": {"x": 1, "y": 2, "width": 800}})
    assert srv.settings["window"]["height"] == 600


def test_unrelated_keys_leave_settings_alone(srv):
    before = dict(srv.settings)
    srv.apply_settings({"something": 1})
    assert srv.settings == before


# ------------------------------------------------------------ fan_ranges (F21)
def test_fan_ranges_default(srv):
    assert srv.FAN_RANGES == {"pump": [2000, 2600, 4200, 6000], "cpu_fan": [1, 400, 2200, 2800]}
    assert srv.settings["fan_ranges"] == srv.FAN_RANGES


def test_fan_ranges_accept_valid_lists(srv):
    srv.apply_settings({"fan_ranges": {"pump": [1500, 2500, 4000, 5000], "cpu_fan": [0, 0, 3000, 3000]}})
    assert srv.settings["fan_ranges"] == {"pump": [1500, 2500, 4000, 5000], "cpu_fan": [0, 0, 3000, 3000]}


def test_fan_ranges_reject_bad_lists(srv):
    before = json.loads(json.dumps(srv.settings["fan_ranges"]))
    for bad in ([1, 2, 3], [1, 2, 3, 4, 5], [True, 2, 3, 4], [1.0, 2, 3, 4], ["1", 2, 3, 4],
                [-1, 2, 3, 4], [1, 2, 3, 20001], [1, 3, 2, 4], "1,2,3,4", None, {"a": 1}):
        srv.apply_settings({"fan_ranges": {"pump": bad, "cpu_fan": bad}})
    for bad in ("x", [1, 2, 3, 4], None, 5):
        srv.apply_settings({"fan_ranges": bad})
    assert srv.settings["fan_ranges"] == before
    srv.apply_settings({"fan_ranges": {"gpu": [1, 2, 3, 4]}})     # unknown kind: ignored
    assert srv.settings["fan_ranges"] == before


def test_fan_ranges_one_kind_at_a_time(srv):
    srv.apply_settings({"fan_ranges": {"pump": [1000, 2000, 3000, 4000]}})
    assert srv.settings["fan_ranges"] == {"pump": [1000, 2000, 3000, 4000], "cpu_fan": [1, 400, 2200, 2800]}
    assert srv.FAN_RANGES["pump"] == [2000, 2600, 4200, 6000], "the defaults must not change"


def _fans(pump, cpu):
    out = [{"name": "System Fan #1", "rpm": 900}]
    if pump is not None:
        out.append({"name": "Pump Fan", "rpm": pump})
    if cpu is not None:
        out.append({"name": "CPU Fan", "rpm": cpu})
    return out


@pytest.mark.parametrize("pump, cpu, swapped", [
    (1623, 3183, True),        # the readings before the cables were swapped back
    (3269, 1581, False),       # after
    (None, 3183, False),       # no pump sensor
    (1623, None, False),
    (0, 3183, False),          # a stopped pump has its own event, not "swapped"
    (2599, 2201, True),        # just past both yellow edges
    (2600, 2201, False),
    (2599, 2200, False),
])
def test_fans_look_swapped(srv, pump, cpu, swapped):
    assert srv.fans_look_swapped(_fans(pump, cpu)) is swapped


def test_fans_swapped_follows_saved_ranges(srv):
    srv.apply_settings({"fan_ranges": {"cpu_fan": [1, 400, 3500, 4000]}})
    assert not srv.fans_look_swapped(_fans(1623, 3183))


def test_swapped_issue_raised_only_when_swapped(srv):
    found = {}
    srv.add_fan_issues(found, _fans(1623, 3183))
    cat, sev, msg, hold = found["fans_swapped"]
    assert (cat, sev, hold) == ("CPU", "warn", 5)
    assert "swapped" in msg and "CPU_FAN" in msg and "PUMP_FAN" in msg
    found = {}
    srv.add_fan_issues(found, _fans(3269, 1581))
    assert found == {}


# ------------------------------------------------------------ temp_targets (F22)
def test_temp_targets_default(srv):
    assert srv.TEMP_TARGETS == {"gpu": [167, 176], "cpu": [158, 176], "zone": [113, 131]}
    assert srv.settings["temp_targets"] == srv.TEMP_TARGETS


def test_temp_targets_accept_valid(srv):
    srv.apply_settings({"temp_targets": {"gpu": [150, 170], "cpu": [32, 250], "zone": [120, 120]}})
    assert srv.settings["temp_targets"] == {"gpu": [150, 170], "cpu": [32, 250], "zone": [120, 120]}


def test_temp_targets_reject_bad(srv):
    before = json.loads(json.dumps(srv.settings["temp_targets"]))
    for bad in ([150], [150, 160, 170], [True, 160], [150.0, 160], ["150", 160], [31, 160],
                [150, 251], [170, 160], "150,160", None, {"t": 1}):
        srv.apply_settings({"temp_targets": {"gpu": bad, "cpu": bad, "zone": bad}})
    for bad in ("x", [150, 160], None, 5):
        srv.apply_settings({"temp_targets": bad})
    srv.apply_settings({"temp_targets": {"hotspot": [150, 160]}})     # unknown sensor: ignored
    assert srv.settings["temp_targets"] == before


def test_temp_targets_one_sensor_at_a_time(srv):
    srv.apply_settings({"temp_targets": {"zone": [100, 120]}})
    assert srv.settings["temp_targets"] == {"gpu": [167, 176], "cpu": [158, 176], "zone": [100, 120]}
    assert srv.TEMP_TARGETS["zone"] == [113, 131], "the defaults must not change"


def _c(f):
    return (f - 32) * 5 / 9


def test_temp_events_use_each_sensors_limit(srv):
    """Coordinator, PR #9: Events must use the same per-sensor limits as the page (F22)."""
    found = {}
    srv.add_temp_issues(found, _c(175), _c(175), _c(130))      # all at or below their limits
    assert found == {}
    srv.add_temp_issues(found, _c(177), _c(177), _c(132))
    assert set(found) == {"gpu_temp", "cpu_temp", "board_temp"}
    assert found["board_temp"][:2] == ("Motherboard", "warn")
    assert found["gpu_temp"][1] == "warn" and found["cpu_temp"][1] == "warn"
    found = {}
    srv.add_temp_issues(found, 91, 96, None)                    # the error levels are unchanged
    assert found["gpu_temp"][1] == "error" and found["cpu_temp"][1] == "error"


def test_temp_events_follow_saved_limits(srv):
    srv.apply_settings({"temp_targets": {"zone": [100, 120], "gpu": [150, 160]}})
    found = {}
    srv.add_temp_issues(found, _c(161), _c(170), _c(121))
    assert set(found) == {"gpu_temp", "board_temp"}


def test_factory_settings_match_the_server_defaults(srv):
    """CodeRabbit PR #9 (PCM-ISO-010): a setting missing from the tests' factory defaults keeps
    the developer's saved value in every test that resets to them."""
    from conftest import FACTORY_SETTINGS
    assert FACTORY_SETTINGS == srv.DEFAULT_SETTINGS


# ------------------------------------------------------------ small helpers
def test_num_parses_or_returns_none(srv):
    assert srv._num("12.5") == 12.5
    assert srv._num("[N/A]") is None


def test_span_and_fahrenheit(srv):
    assert srv._span(45) == "45 s"
    assert srv._span(600) == "10 min"
    assert srv._fmt_f(80) == "176 °F"
    assert srv._fmt_f(0) == "32 °F"


def test_event_categories(srv):
    assert srv._event_cat("nvlddmkm", "") == "Video card"
    assert srv._event_cat("Display", "") == "Video card"
    assert srv._event_cat("Microsoft-Windows-WHEA-Logger", "A processor error") == "CPU"
    assert srv._event_cat("Microsoft-Windows-WHEA-Logger", "PCI Express error") == "Motherboard"
    assert srv._event_cat("Microsoft-Windows-Kernel-Processor-Power", "") == "CPU"
    assert srv._event_cat("Microsoft-Windows-Kernel-Thermal", "") == "CPU"
    assert srv._event_cat("Microsoft-Windows-Kernel-Power", "") == "Power"
    assert srv._event_cat("ACPI", "") == "Motherboard"
    assert srv._event_cat("Something", "") == "System"


# ------------------------------------------------------------ LHM tree parsing
LHM_TREE = {"Text": "Sensor", "Children": [{"Text": "OFFICE", "Children": [
    {"Text": "AMD Ryzen 7", "ImageURL": "images_icon/cpu.png", "Children": [
        {"Text": "Temperatures", "ImageURL": "images_icon/temperature.png", "Children": [
            {"Text": "Core (Tctl/Tdie)", "Type": "Temperature", "Value": "61,5 °C"}]}]},
    {"Text": "ASUS Board", "ImageURL": "images_icon/mainboard.png", "Children": [
        {"Text": "Nuvoton", "ImageURL": "images_icon/chip.png", "Children": [
            {"Text": "System", "Type": "Temperature", "Value": "34.0 °C"},
            {"Text": "CPU Fan", "Type": "Fan", "Value": "1200 RPM"},
            {"Text": "Pump", "Type": "Fan", "Value": "-"}]}]}]}]}


def test_lhm_walk_extracts_temps_and_fans(srv):
    temps, fans = [], []
    srv._lhm_walk(LHM_TREE, [], set(), temps, fans)
    assert temps == [
        {"name": "Core (Tctl/Tdie)", "hw": "AMD Ryzen 7", "value": 61.5, "cpu": True},
        {"name": "System", "hw": "ASUS Board", "value": 34.0, "cpu": False}]
    assert fans == [{"name": "CPU Fan", "hw": "ASUS Board", "rpm": 1200.0}]


# PCM-READ-012: each GPU fan shows its own duty cycle, read from LHM's controls
GPU = "NVIDIA GeForce RTX 3090 Ti"
LHM_GPU_TREE = {"Text": "Sensor", "Children": [{"Text": "OFFICE", "Children": [
    {"Text": GPU, "ImageURL": "images_icon/nvidia.png", "Children": [
        {"Text": "Fans", "ImageURL": "images_icon/fan.png", "Children": [
            {"Text": "GPU Fan 1", "Type": "Fan", "Value": "1855 RPM"},
            {"Text": "GPU Fan 2", "Type": "Fan", "Value": "1450 RPM"}]},
        {"Text": "Controls", "ImageURL": "images_icon/control.png", "Children": [
            {"Text": "GPU Fan 1", "Type": "Control", "Value": "71.0 %"},
            {"Text": "GPU Fan 2", "Type": "Control", "Value": "58,0 %"}]}]}]}]}


def test_lhm_walk_reads_each_gpu_fan_control(srv):
    temps, fans, controls = [], [], []
    srv._lhm_walk(LHM_GPU_TREE, [], set(), temps, fans, controls)
    assert fans == [{"name": "GPU Fan 1", "hw": GPU, "rpm": 1855.0},
                    {"name": "GPU Fan 2", "hw": GPU, "rpm": 1450.0}]
    assert controls == [{"name": "GPU Fan 1", "hw": GPU, "pct": 71.0},
                        {"name": "GPU Fan 2", "hw": GPU, "pct": 58.0}]


def test_each_gpu_fan_gets_its_own_percent_not_the_first_fans(srv):
    """GPU Tweak showed Fan 71 % and Fan2 58 %; the card showed 71 % for both, because
    nvidia-smi's fan.speed (first fan only) was copied to every GPU fan row."""
    temps, fans, controls = [], [], []
    srv._lhm_walk(LHM_GPU_TREE, [], set(), temps, fans, controls)
    rows = [dict(f, pct=None) for f in fans]
    srv.gpu_fan_pcts(rows, controls, 71)
    assert [r["pct"] for r in rows] == [71.0, 58.0]


def test_a_second_gpu_fan_without_a_control_shows_no_percent(srv):
    rows = [{"name": "GPU Fan 1", "hw": GPU, "rpm": 1855.0, "pct": None},
            {"name": "GPU Fan 2", "hw": GPU, "rpm": 1450.0, "pct": None}]
    srv.gpu_fan_pcts(rows, [], 71)
    assert [r["pct"] for r in rows] == [None, None]      # never the first fan's percent


def test_a_single_gpu_fan_falls_back_to_nvidia_smi(srv):
    rows = [{"name": "GPU Fan 1", "hw": GPU, "rpm": 1855.0, "pct": None}]
    srv.gpu_fan_pcts(rows, [], 64)
    assert rows[0]["pct"] == 64


# ------------------------------------------------------------ issue tracking
def test_issue_waits_for_hold_time(srv):
    found = {"cpu_temp": ("CPU", "warn", "hot", 3)}
    assert srv.track_issues(100, found) == []
    assert srv.track_issues(102, found) == []
    active = srv.track_issues(103, found)
    assert [(i["id"], i["since"]) for i in active] == [("cpu_temp", 100)]


def test_issue_that_flickers_off_restarts_its_hold(srv):
    found = {"x": ("CPU", "warn", "m", 3)}
    srv.track_issues(100, found)
    srv.track_issues(101, {})
    assert srv.track_issues(103, found) == []


def test_errors_sort_before_warnings(srv):
    found = {"a": ("CPU", "warn", "w", 0), "b": ("CPU", "error", "e", 0)}
    assert [i["id"] for i in srv.track_issues(100, found)] == ["b", "a"]


def test_cleared_issue_goes_to_recent_log_and_disk(srv):
    srv.track_issues(100, {"net_offline": ("Network", "error", "No internet", 0)})
    srv.track_issues(160, {})
    assert srv.issue_log[0]["id"] == "net_offline" and srv.issue_log[0]["end"] == 160
    with open(srv.ISSUE_LOG_FILE, encoding="utf-8") as f:
        assert json.loads(f.readline())["msg"] == "No internet"


def test_cleared_power_issue_goes_to_permanent_power_log(srv):
    srv.track_issues(100, {"power_battery": ("Power", "error", "On battery", 0)})
    srv.track_issues(400, {})
    assert not srv.issue_log
    entry = srv.power_log[0]
    assert entry["msg"] == "On battery — lasted 5 min" and entry["end"] == 100
    with open(srv.POWER_LOG_FILE, encoding="utf-8") as f:
        assert json.loads(f.readline())["sev"] == "error"


# ------------------------------------------------------------ test isolation
def test_fixture_starts_from_factory_defaults_not_saved_settings(srv):
    """Family `test-isolation`: a developer's own settings.json (loaded when server.py
    is imported) must never change what the tests see."""
    from conftest import FACTORY_SETTINGS
    assert srv.settings == FACTORY_SETTINGS
    assert srv.SETTINGS_FILE != srv.os.path.join(srv.HERE, "settings.json")
    assert srv.POWER_LOG_FILE != srv.os.path.join(srv.HERE, "power_log.jsonl")


def test_settings_accept_only_a_past_power_supply_change(srv):
    """PCM-GPU-019: psu_replaced_at is a Unix time no later than now; anything else is ignored."""
    import time
    assert srv.settings["psu_replaced_at"] is None
    for bad in ("yesterday", True, -5, 0, time.time() + 3600, None, [1]):
        srv.apply_settings({"psu_replaced_at": bad})
        assert srv.settings["psu_replaced_at"] is None, bad
    t = time.time() - 60
    srv.apply_settings({"psu_replaced_at": t})
    assert srv.settings["psu_replaced_at"] == t


# ---- DESIGN.md F18 (2026-11-30): all three temperature series start together (PCM-READ-008)
def test_motherboard_reading_never_mixes_sensors(srv):
    pick = srv.pick_board_temp
    # PCM-READ-014: never the ACPI zone, even before LHM answers (it put a dip in the line)
    assert pick(acpi=27.9, board=None, board_seen=False) is None
    assert pick(acpi=27.9, board=38.0, board_seen=False) == 38.0     # the board's own sensor wins
    assert pick(acpi=27.9, board=38.0, board_seen=True) == 38.0
    assert pick(acpi=27.9, board=None, board_seen=True) is None      # board seen before: a gap, not ACPI
    assert pick(acpi=None, board=None, board_seen=False) is None


def test_history_waits_for_librehardwaremonitor(srv):
    ready = srv.history_ready
    assert not ready(now=100.0, started=95.0, lhm_at=0.0)            # LHM hasn't answered yet
    assert ready(now=100.0, started=95.0, lhm_at=99.5)               # it has
    assert not ready(now=100.0, started=100.0 - srv.LHM_WAIT + 1, lhm_at=0.0)
    assert ready(now=100.0, started=100.0 - srv.LHM_WAIT, lhm_at=0.0)   # gave up waiting


def test_the_speed_test_stays_off_when_the_tests_turn_it_off(srv, monkeypatch):
    """PCM-ISO-018: the live speed test finished partway through layout tests and changed
    the network numbers they measured. With PC_MONITOR_SPEEDTEST=0 it never starts."""
    monkeypatch.setenv("PC_MONITOR_SPEEDTEST", "0")

    def no_sleep(_):
        raise AssertionError("speed loop started")
    monkeypatch.setattr(srv.time, "sleep", no_sleep)
    before = dict(srv.speed_state)
    srv.speed_loop()                       # returns at once instead of looping forever
    assert srv.speed_state == before


def test_every_test_server_runs_without_the_live_speed_test(tmp_path, monkeypatch):
    """PCM-ISO-018, the whole family: a test that starts server.py without
    PC_MONITOR_SPEEDTEST=0 in the environment the process gets is stopped before it starts.
    The check is on the real launch (tests/conftest.py), not on the test's source text."""
    import subprocess
    import sys
    for env in ({}, {"PC_MONITOR_SPEEDTEST": "1"}, {**os.environ, "PC_MONITOR_SPEEDTEST": "1"}):
        with pytest.raises(AssertionError, match="speed test on"):
            subprocess.Popen([sys.executable, "server.py"], cwd=tmp_path, env=env)
    monkeypatch.setenv("PC_MONITOR_SPEEDTEST", "0")      # the parent's own "0" must not hide it
    with pytest.raises(AssertionError, match="speed test on"):   # env given by position
        subprocess.Popen([sys.executable, "server.py"], -1, None, None, None, None, None, True, False,
                         str(tmp_path), {**os.environ, "PC_MONITOR_SPEEDTEST": "1"})
    p = subprocess.Popen([sys.executable, "-c", "pass"], env={**os.environ, "PC_MONITOR_SPEEDTEST": "1"})
    assert p.wait(30) == 0                 # other programs are not affected


# ---- PCM-READ-013: reading-accuracy review findings
def test_lhm_temperature_in_fahrenheit_is_kept_in_celsius(srv):
    tree = {"Text": "Sensor", "Children": [{"Text": "OFFICE", "Children": [
        {"Text": "Intel Core i9", "ImageURL": "images_icon/cpu.png", "Children": [
            {"Text": "CPU Package", "Type": "Temperature", "Value": "140.0 °F"},
            {"Text": "Core Max", "Type": "Temperature", "Value": "60,0 °C"}]}]}]}
    temps, fans = [], []
    srv._lhm_walk(tree, [], set(), temps, fans)
    assert [round(t["value"], 1) for t in temps] == [60.0, 60.0]


@pytest.mark.parametrize("hw, want", [("NVIDIA GeForce RTX 3090 Ti", True),
                                      ("GeForce RTX 3090 Ti", True),
                                      ("MSI MS-7D19", False), ("", False), (None, False)])
def test_gpu_hardware_match_is_the_pages(srv, hw, want):
    assert srv.is_gpu_hw(hw) is want


def test_vram_not_available_does_not_crash_the_sampler(srv):
    found = {}
    srv.vram_issue(found, {"mem_used": None, "mem_total": 24576})
    assert found == {}
    srv.vram_issue(found, {"mem_used": 24000, "mem_total": 24576})
    assert "gpu_vram" in found


def test_a_control_named_apart_from_its_fan_is_matched_by_sensor_id(srv):
    """CodeRabbit PR #23: LHM numbers fan and control names from different counts, so a
    control can be "GPU Fan" while the fans are "GPU Fan 1" and "GPU Fan 2"."""
    tree = {"Text": "Sensor", "Children": [{"Text": "OFFICE", "Children": [
        {"Text": GPU, "Children": [
            {"Text": "Fans", "Children": [
                {"Text": "GPU Fan 1", "Type": "Fan", "Value": "1855 RPM", "SensorId": "/gpu-nvidia/0/fan/1"},
                {"Text": "GPU Fan 2", "Type": "Fan", "Value": "1450 RPM", "SensorId": "/gpu-nvidia/0/fan/2"}]},
            {"Text": "Controls", "Children": [
                {"Text": "GPU Fan", "Type": "Control", "Value": "71.0 %", "SensorId": "/gpu-nvidia/0/control/1"},
                {"Text": "GPU Fan B", "Type": "Control", "Value": "58.0 %", "SensorId": "/gpu-nvidia/0/control/2"}]}]}]}]}
    temps, fans, controls = [], [], []
    srv._lhm_walk(tree, [], set(), temps, fans, controls)
    rows = [dict(f, pct=None) for f in fans]
    srv.gpu_fan_pcts(rows, controls, 71)
    assert [r["pct"] for r in rows] == [71.0, 58.0]


# ---- PCM-READ-014: second (isolated) reading-accuracy review
def test_history_reload_drops_acpi_rows_written_before_lhm_answered(srv, tmp_path):
    import json as _json
    import os as _os
    import time
    folder = tmp_path / "readings"
    folder.mkdir()
    now = time.time()
    rows = [{"t": now - 30, "cpu_t": None, "gpu_t": 40.0, "board_t": 27.9},   # ACPI, before LHM
            {"t": now - 20, "cpu_t": 50.0, "gpu_t": 41.0, "board_t": 41.5},
            # CodeRabbit PR #24: a v2 row is the board's own sensor even with no CPU reading
            {"v": 2, "t": now - 10, "cpu_t": None, "gpu_t": 41.0, "board_t": 41.6}]
    name = time.strftime("readings-%Y-%m-%d.jsonl", time.localtime(now))
    with open(_os.path.join(folder, name), "w", encoding="utf-8") as f:
        for r in rows:
            f.write(_json.dumps(r) + "\n")
    got = srv.load_history(str(folder), now, 3600, 1)
    assert [r[3] for r in got] == [None, 41.5, 41.6]


def test_cpu_usage_is_processor_utility_like_task_manager(srv):
    assert srv.cpu_usage([20.0, 23.4], 31.8) == 31.8
    assert srv.cpu_usage([20.0, 23.4], 136.9) == 100.0        # turbo: capped, as Task Manager
    assert srv.cpu_usage([20.0, 24.0], None) == 22.0          # no counter: mean of the cores


def test_latency_is_the_median_of_a_few_connects(srv):
    assert srv.steady_latency([129.0, 6.9, 7.6]) == 7.6
    assert srv.steady_latency([None, 6.9, 105.1]) == 6.9
    assert srv.steady_latency([None, None, None]) is None


def test_per_program_memory_is_the_private_working_set(srv):
    # PDH lists one entry per process, several under the same name (seen on the Office PC)
    private = srv.private_by_name([("claude", 1000.0), ("claude", 700.0), ("claude#1", 81.0),
                                   ("_Total", 9e9), ("Idle", 8192.0), ("svchost#12", 5.0)])
    assert private == {"claude": 1781.0, "svchost": 5.0}
    assert srv.proc_bytes("claude.exe", 3332.0, private) == 1781.0
    assert srv.proc_bytes("Registry", 50.0, private) == 50.0      # no counter: working set


def test_a_link_over_4_gb_is_not_shown_as_4_3_gb(srv):
    assert srv.link_mbps(4294) is None
    assert srv.link_mbps(1000) == 1000 and srv.link_mbps(2500) == 2500


def _nic(recv, sent):
    from types import SimpleNamespace
    return SimpleNamespace(bytes_recv=recv, bytes_sent=sent)


def _st(up, speed=1000):
    from types import SimpleNamespace
    return SimpleNamespace(isup=up, speed=speed)


def test_vm_traffic_is_not_counted_twice(srv):
    """PCM-READ-015: a WSL/VM download crosses vEthernet and then Ethernet; the totals added
    both. Live on the Office PC: Ethernet and "vEthernet (Default Switch)" are both up."""
    prev = {"Ethernet": _nic(0, 0), "vEthernet (Default Switch)": _nic(0, 0),
            "OpenVPN TAP": _nic(0, 0), "Loopback Pseudo-Interface 1": _nic(0, 0)}
    now = {"Ethernet": _nic(10_000, 2_000), "vEthernet (Default Switch)": _nic(9_000, 1_500),
           "OpenVPN TAP": _nic(4_000, 400), "Loopback Pseudo-Interface 1": _nic(5e6, 5e6)}
    stats = {k: _st(True, 4294 if "vEthernet" in k else 1000) for k in now}
    ifaces, down, up = srv.net_rates(prev, now, stats, 1.0, {"OpenVPN TAP"})
    assert (down, up) == (10_000, 2_000)                 # the physical adapter only
    rows = {i["name"]: i for i in ifaces}
    assert rows["vEthernet (Default Switch)"]["virtual"] and rows["OpenVPN TAP"]["virtual"]
    assert not rows["Ethernet"]["virtual"] and "Loopback Pseudo-Interface 1" not in rows
    assert rows["vEthernet (Default Switch)"]["down"] == 9_000   # still shown on its own row


def test_down_adapters_are_not_counted_and_sort_last(srv):
    prev = {"Ethernet": _nic(0, 0), "Wi-Fi": _nic(0, 0)}
    now = {"Ethernet": _nic(1_000, 100), "Wi-Fi": _nic(500, 50)}
    ifaces, down, up = srv.net_rates(prev, now, {"Ethernet": _st(True), "Wi-Fi": _st(False)}, 2.0, set())
    assert (down, up) == (500, 50) and [i["name"] for i in ifaces] == ["Ethernet", "Wi-Fi"]


def test_virtual_adapters_come_from_windows_and_failures_say_none(srv):
    from types import SimpleNamespace
    seen = []

    def run(cmd, **kw):
        seen.append(cmd)
        seen.append(kw)
        return SimpleNamespace(returncode=0, stdout="vEthernet (FSE HostVnic)\r\nVPN-é\r\n\r\n", stderr="")
    names, err = srv.virtual_nics(run)
    assert names == {"vEthernet (FSE HostVnic)", "VPN-é"} and err is None
    assert "Get-NetAdapter" in seen[0][-1] and "Set-" not in seen[0][-1]      # read only
    assert "UTF8" in seen[0][-1] and seen[1]["encoding"] == "utf-8"          # accents match psutil
    names, err = srv.virtual_nics(lambda *a, **k: SimpleNamespace(returncode=1, stdout="", stderr="denied"))
    assert names is None and "denied" in err

    def boom(*a, **k):
        raise OSError("no powershell")
    assert srv.virtual_nics(boom) == (None, "OSError: no powershell")
    assert srv.is_virtual_nic("vEthernet (WSL)", set())          # named rule if Windows can't say


def test_virtual_adapter_refresh_keeps_the_last_list_and_logs_changes_once(srv, caplog):
    """CodeRabbit PR #25: a failed refresh keeps the last good list; failure and recovery are
    each logged once, not on every retry."""
    import logging
    from types import SimpleNamespace
    good = lambda *a, **k: SimpleNamespace(returncode=0, stdout="vEthernet (X)\n", stderr="")
    bad = lambda *a, **k: SimpleNamespace(returncode=1, stdout="", stderr="denied")
    srv._last_err.pop("virtual adapters", None)
    with caplog.at_level(logging.INFO):
        assert srv.refresh_virtual_nics(good) is None
        srv.refresh_virtual_nics(bad)
        srv.refresh_virtual_nics(bad)
        assert srv.virtual_nics_state["names"] == {"vEthernet (X)"}
        srv.refresh_virtual_nics(good)
    text = caplog.text
    assert text.count("virtual adapters failed") == 1 and text.count("recovered") == 1


def test_virtual_adapter_loop_is_not_started_by_the_sampler(srv):
    """CodeRabbit PR #25: the sampler restarts after a crash; a worker it started would pile up."""
    import inspect
    assert "virtual_nics_loop" not in inspect.getsource(srv._sampler)

# ---- F26 (docs/design/grid-layout-themes.md): theme and font size settings
def test_theme_and_font_scale_are_validated(srv):
    assert (srv.settings["theme"], srv.settings["font_scale"]) == ("dark", 100)
    srv.apply_settings({"theme": "light", "font_scale": 80})
    assert (srv.settings["theme"], srv.settings["font_scale"]) == ("light", 80)
    for bad_theme, bad_scale in (("blue", 85), ("", 0), (None, None), (1, True), (["dark"], "90"),
                                 ("Light", 140), ("dark ", 60), ({}, 100.5)):
        srv.apply_settings({"theme": bad_theme, "font_scale": bad_scale})
        assert (srv.settings["theme"], srv.settings["font_scale"]) == ("light", 80), (bad_theme, bad_scale)
    assert srv.FONT_SCALES == (70, 80, 90, 100, 110, 120, 130)
    for v in srv.FONT_SCALES:
        srv.apply_settings({"font_scale": v})
        assert srv.settings["font_scale"] == v
    srv.apply_settings({"theme": "dark"})
    assert srv.settings["theme"] == "dark"
