"""F20: expected speed ranges for the pump and CPU fan (red / yellow / green)."""
import pytest

import server


@pytest.mark.parametrize("rpm, level", [
    (0, "bad"), (499, "bad"), (500, "warn"), (1623, "warn"), (1999, "warn"),
    (2000, "ok"), (3269, "ok"), (4800, "ok"), (4801, "warn"), (6000, "warn"),
])
def test_pump_levels_at_every_boundary(rpm, level):
    st = server.fan_status("Pump Fan", rpm)
    assert st["level"] == level
    assert st["expected"] == "2,000–4,800 RPM"
    assert (st["note"] is None) == (level == "ok")


@pytest.mark.parametrize("rpm, level", [
    (0, "bad"), (199, "bad"), (200, "ok"), (1581, "ok"), (2500, "ok"),
    (2501, "warn"), (3183, "warn"),
])
def test_cpu_fan_levels_at_every_boundary(rpm, level):
    st = server.fan_status("CPU Fan", rpm)
    assert st["level"] == level
    assert st["expected"] == "200–2,500 RPM"
    assert (st["note"] is None) == (level == "ok")


def test_notes_say_what_the_colour_means():
    assert "pump header" in server.fan_status("Pump Fan", 1623)["note"]
    assert "stopped" in server.fan_status("Pump Fan", 0)["note"]
    assert "pump" in server.fan_status("CPU Fan", 3183)["note"]
    assert "stopped" in server.fan_status("CPU Fan", 0)["note"]


@pytest.mark.parametrize("name, rpm", [
    ("System Fan #1", 900), ("GPU Fan 1", 1500), ("CPU Optional Fan", 800),
    ("Pump Fan", None), ("CPU Fan", None),
])
def test_other_fans_and_missing_readings_get_no_status(name, rpm):
    assert server.fan_status(name, rpm) is None


def test_name_matching_ignores_case():
    assert server.fan_status("AIO PUMP", 3000)["level"] == "ok"
    assert server.fan_status("cpu fan", 1000)["level"] == "ok"


def test_ranges_table_has_no_gaps_or_overlaps():
    for kind, bands in server.FAN_RANGES.items():
        assert bands[0][0] == 0, kind
        for (lo1, hi1, _l1, _n1), (lo2, _hi2, _l2, _n2) in zip(bands, bands[1:]):
            assert hi1 == lo2 and lo1 < hi1, kind
        assert bands[-1][1] is None, kind
        assert [b[2] for b in bands].count("ok") == 1, kind


def _fans(pump, cpu):
    out = []
    if pump is not None:
        out.append({"name": "Pump Fan", "rpm": pump})
    if cpu is not None:
        out.append({"name": "CPU Fan", "rpm": cpu})
    return out


@pytest.mark.parametrize("pump, cpu, swapped", [
    (1623, 3183, True),        # the 2026-11-29 readings
    (3269, 1581, False),       # after the cables were swapped back
    (None, 3183, False),       # no pump sensor
    (1623, None, False),
    (0, 3183, False),          # a stopped pump is red on its own, not "swapped"
    (1623, 2400, False),
])
def test_swapped_headers_check(pump, cpu, swapped):
    assert server.fans_look_swapped(_fans(pump, cpu)) is swapped


def test_swapped_issue_raised_only_when_swapped():
    found = {}
    server.add_fan_issues(found, _fans(1623, 3183))
    cat, sev, msg, hold = found["fans_swapped"]
    assert (cat, sev, hold) == ("CPU", "warn", 5)
    assert "swapped" in msg
    found = {}
    server.add_fan_issues(found, _fans(3269, 1581))
    assert "fans_swapped" not in found


def test_annotate_fans_adds_status_to_matched_fans_only():
    fans = [{"name": "Pump Fan", "hw": "Board", "rpm": 1623.0, "pct": None},
            {"name": "CPU Fan", "hw": "Board", "rpm": 3183.0, "pct": None},
            {"name": "GPU fan", "hw": "GPU", "rpm": None, "pct": 40.0}]
    server.annotate_fans(fans)
    assert fans[0]["level"] == "warn" and fans[0]["expected"] == "2,000–4,800 RPM"
    assert fans[1]["level"] == "warn"
    assert fans[2] == {"name": "GPU fan", "hw": "GPU", "rpm": None, "pct": 40.0}
