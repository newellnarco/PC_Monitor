"""F21: UPS anomaly alerts (sags, surges, AVR boost, overload, battery, self-test,
short switches to battery)."""
import pytest

import server

# This CP1500PFCLCD's own reports, read on 2026-11-30 (mains 119 V, batteries new)
REAL = {0x09: [9, 240, 0], 0x0a: [10, 17, 1], 0x0b: [11, 17], 0x14: [20, 6],
        0x17: [23, 0], 0x1d: [29, 222, 0]}


def rep_from(table):
    def rep(rid, size=8):
        if rid not in table:
            raise OSError("no such report")
        return table[rid]
    return rep


def test_parse_extras_on_this_units_real_reports():
    x = server.parse_ups_extras(rep_from(REAL))
    assert x == {"battery_v": 27.3, "battery_nominal_v": 24.0, "charging": False,
                 "fully_charged": True, "boost": False, "overload": False, "test": 6, "va": 222}


def test_parse_extras_reads_boost_and_overload_bits():
    x = server.parse_ups_extras(rep_from({**REAL, 0x17: [23, 3], 0x0b: [11, 3]}))
    assert x["boost"] and x["overload"] and x["charging"] and not x["fully_charged"]


@pytest.mark.parametrize("broken", [0x09, 0x0a, 0x14, 0x17, 0x1d])
def test_a_missing_or_short_report_leaves_only_its_fields_empty(broken):
    table = dict(REAL)
    del table[broken]
    x = server.parse_ups_extras(rep_from(table))
    missing = {0x09: ["battery_nominal_v"], 0x0a: ["battery_v"], 0x14: ["test"],
               0x17: ["boost", "overload"], 0x1d: ["va"]}[broken]
    for k, v in x.items():
        assert (v is None) == (k in missing), (k, v)
    table[broken] = [broken]                       # too short
    x = server.parse_ups_extras(rep_from(table))
    assert all(x[k] is None for k in missing)


def ups(**kw):
    base = {"on_mains": True, "input_v": 119, "nominal_v": 120, "low_v": 100, "high_v": 139,
            "boost": False, "overload": False, "battery_v": 27.3, "battery_nominal_v": 24.0,
            "fully_charged": True, "charging": False, "test": 6}
    base.update(kw)
    return base


def issues(u):
    found = {}
    server.ups_issues(found, u)
    return found


@pytest.mark.parametrize("v, want", [
    (119, None), (108, None), (132, None),
    (107, ("warn", "low")), (133, ("warn", "high")),
    (104, ("warn", "low")), (103, ("error", "out of range")),
    (135, ("warn", "high")), (136, ("error", "out of range")),
])
def test_mains_voltage_bands(v, want):
    f = issues(ups(input_v=v))
    if want is None:
        assert "power_volts" not in f
    else:
        cat, sev, msg, hold = f["power_volts"]
        assert (cat, sev) == ("Power", want[0]) and want[1] in msg and f"{v} V" in msg


def test_voltage_not_judged_on_battery():
    assert "power_volts" not in issues(ups(on_mains=False, input_v=0))


def test_boost_and_overload():
    f = issues(ups(boost=True, overload=True))
    assert f["power_boost"][1] == "warn" and "boost" in f["power_boost"][2]
    assert f["power_overload"][1] == "error"
    assert not {"power_boost", "power_overload"} & set(issues(ups()))


@pytest.mark.parametrize("volts, charged, on_mains, raised", [
    (25.8, True, True, True), (25.9, True, True, False), (27.3, True, True, False),
    (24.5, False, True, False),        # still charging: low is expected
    (24.5, True, False, False),        # on battery: falls as it runs
    (None, True, True, False),
])
def test_low_battery_voltage_when_charged(volts, charged, on_mains, raised):
    f = issues(ups(battery_v=volts, fully_charged=charged, on_mains=on_mains,
                   charging=not charged))
    assert ("power_battery_v" in f) is raised
    if raised:
        assert f["power_battery_v"][1:] == ("warn", f["power_battery_v"][2], 60)
        assert "25.8 V" in f["power_battery_v"][2]


@pytest.mark.parametrize("code, sev", [(1, None), (2, "warn"), (3, "error"), (4, None),
                                       (5, None), (6, None), (None, None)])
def test_self_test_results(code, sev):
    f = issues(ups(test=code))
    assert (f.get("power_selftest") or (None, None))[1] == sev


def test_ids_are_power_issues_so_they_are_kept_on_disk():
    f = issues(ups(input_v=103, boost=True, overload=True, battery_v=20.0, test=3))
    assert f and all(k.startswith("power_") for k in f)


def test_test_result_text():
    assert server.ups_test_text(6) == "never run"
    assert server.ups_test_text(1) == "passed"
    assert server.ups_test_text(3) == "failed"
    assert server.ups_test_text(None) is None


# ------------------------------------------------ short switches to battery
def test_transfer_watch_records_one_switch_with_length_and_mains_before():
    w = server.UpsTransferWatch()
    out = [w.feed(17, 119, 10.0), w.feed(16, 96, 10.25), w.feed(20, 0, 10.5),
           w.feed(17, 118, 11.0)]
    assert out[:3] == [None, None, None]
    assert out[3] == {"start": 10.25, "end": 11.0, "secs": 0.75, "input_v": 119}


def test_transfer_watch_with_no_drop_records_nothing():
    w = server.UpsTransferWatch()
    assert [w.feed(17, 119, t) for t in (1.0, 1.25, 1.5)] == [None, None, None]


def test_transfer_watch_starting_on_battery_waits_for_mains():
    w = server.UpsTransferWatch()
    assert w.feed(20, 0, 1.0) is None
    t = w.feed(17, 119, 3.0)
    assert t["secs"] == 2.0 and t["input_v"] is None


def test_drain_logs_each_transfer_once(srv):
    srv.ups_transfers.clear()
    srv.ups_transfers.append({"start": 100.0, "end": 100.8, "secs": 0.8, "input_v": 96})
    srv.drain_ups_transfers()
    srv.drain_ups_transfers()
    msgs = [e["msg"] for e in srv.power_log]
    assert msgs == ["UPS switched to battery for 0.8 s (mains was 96 V)"]
    assert srv.power_log[0]["sev"] == "warn"

def test_transfer_watch_reset_drops_an_open_switch():
    """Review PR #16 r4743857541 (PCM-POWER-003)."""
    w = server.UpsTransferWatch()
    w.feed(17, 119, 1.0)
    w.feed(20, 0, 1.25)
    w.reset()
    assert w.feed(17, 118, 12.0) is None
