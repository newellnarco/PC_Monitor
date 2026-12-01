"""F23: readings kept on disk through power cuts (docs/DESIGN.md F23).

Readings log (one fsynced JSON line a second, per-day files, retention), run markers and the
"gap" left by a run that did not end cleanly, history reload, UPS read failures, and issues
saved to disk as soon as they start and closed with a reason after a restart."""
import json
import os
import time

import pytest


def day_t(y, m, d, hh=12, mm=0, ss=0):
    """Local Unix time for a date and time (file names use the local date)."""
    return time.mktime((y, m, d, hh, mm, ss, 0, 0, -1))


class Clock:
    def __init__(self, t):
        self.t = t

    def __call__(self):
        return self.t


def lines(path):
    with open(path, encoding="utf-8") as f:
        return [json.loads(x) for x in f if x.strip()]


# ------------------------------------------------------------------ the log itself
def test_each_write_is_one_line_flushed_and_fsynced(srv, tmp_path):
    path = tmp_path / "r" / "readings-2026-11-30.jsonl"
    seen_at_fsync = []
    real = os.fsync

    def spy(fd):
        # what another reader sees at the moment of fsync: the row must already be
        # flushed out of Python's buffer (CodeRabbit PR #10, r4740416588)
        seen_at_fsync.append(len(lines(path)))
        real(fd)
    clock = Clock(day_t(2026, 11, 30, 10))
    rlog = srv.ReadingsLog(str(tmp_path / "r"), fsync=spy, clock=clock)
    for i in range(3):
        clock.t += 1
        assert rlog.write({"t": clock.t, "cpu_t": 40 + i}) is True
        assert len(lines(path)) == i + 1
    assert seen_at_fsync == [1, 2, 3]
    rlog.close()


def test_file_is_named_by_local_date_and_rotates_at_midnight(srv, tmp_path):
    clock = Clock(day_t(2026, 11, 30, 23, 59, 59))
    rlog = srv.ReadingsLog(str(tmp_path), clock=clock)
    rlog.write({"t": clock.t})
    clock.t = day_t(2026, 12, 1, 0, 0, 1)
    rlog.write({"t": clock.t})
    rlog.close()
    assert len(lines(tmp_path / "readings-2026-11-30.jsonl")) == 1
    assert len(lines(tmp_path / "readings-2026-12-01.jsonl")) == 1


def test_retention_deletes_only_old_readings_files(srv, tmp_path):
    for name in ("readings-2026-11-01.jsonl", "readings-2026-11-22.jsonl",
                 "readings-2026-11-23.jsonl", "readings-2026-11-30.jsonl",
                 "notes.txt", "readings-old.jsonl", "readings-2026-11-01.jsonl.bak"):
        (tmp_path / name).write_text("{}\n", encoding="utf-8")
    rlog = srv.ReadingsLog(str(tmp_path), keep_days=7, clock=Clock(day_t(2026, 11, 30)))
    deleted = rlog.prune()
    assert sorted(deleted) == ["readings-2026-11-01.jsonl", "readings-2026-11-22.jsonl"]
    left = sorted(os.listdir(tmp_path))
    assert left == ["notes.txt", "readings-2026-11-01.jsonl.bak", "readings-2026-11-23.jsonl",
                    "readings-2026-11-30.jsonl", "readings-old.jsonl"]


def test_rotation_prunes_old_files(srv, tmp_path):
    (tmp_path / "readings-2026-11-20.jsonl").write_text("{}\n", encoding="utf-8")
    clock = Clock(day_t(2026, 11, 27, 23, 59))
    rlog = srv.ReadingsLog(str(tmp_path), keep_days=7, clock=clock)
    rlog.write({"t": clock.t})
    assert (tmp_path / "readings-2026-11-20.jsonl").exists()   # 7 days old: kept
    clock.t = day_t(2026, 11, 28, 0, 1)
    rlog.write({"t": clock.t})
    rlog.close()
    assert not (tmp_path / "readings-2026-11-20.jsonl").exists()


def test_a_torn_last_line_is_skipped_and_not_glued_to_the_next(srv, tmp_path):
    p = tmp_path / "readings-2026-11-30.jsonl"
    t0 = day_t(2026, 11, 30, 9)
    p.write_text(json.dumps({"t": t0, "cpu_t": 50}) + "\n" + '{"t": %s, "cpu_' % (t0 + 1),
                 encoding="utf-8")        # power died half way through a line
    rlog = srv.ReadingsLog(str(tmp_path), clock=Clock(t0 + 60))
    rlog.write({"t": t0 + 60, "cpu_t": 51})
    rlog.close()
    got = srv.load_readings(str(tmp_path), t0 - 1, t0 + 100)
    assert [r["t"] for r in got] == [t0, t0 + 60]


def test_load_spans_days_filters_by_time_and_skips_bad_lines(srv, tmp_path):
    a, b = day_t(2026, 11, 29, 23, 59, 58), day_t(2026, 11, 30, 0, 0, 2)
    (tmp_path / "readings-2026-11-29.jsonl").write_text(
        json.dumps({"t": a - 3600}) + "\n" + json.dumps({"t": a}) + "\nnot json\n[1,2]\n",
        encoding="utf-8")
    (tmp_path / "readings-2026-11-30.jsonl").write_text(
        json.dumps({"t": b}) + "\n" + json.dumps({"t": b + 9999}) + "\n", encoding="utf-8")
    got = srv.load_readings(str(tmp_path), a - 10, b + 10)
    assert [r["t"] for r in got] == [a, b]
    assert srv.load_readings(str(tmp_path / "missing"), 0, b) == []


def test_last_record_and_last_sample(srv, tmp_path):
    t0 = day_t(2026, 11, 30, 9)
    (tmp_path / "readings-2026-11-29.jsonl").write_text(json.dumps({"t": t0 - 86400}) + "\n",
                                                        encoding="utf-8")
    (tmp_path / "readings-2026-11-30.jsonl").write_text(
        json.dumps({"t": t0, "cpu_t": 61}) + "\n" + json.dumps({"ev": "stop", "t": t0 + 1})
        + "\n" + '{"t": 12', encoding="utf-8")
    assert srv.last_record(str(tmp_path)) == {"ev": "stop", "t": t0 + 1}
    assert srv.last_record(str(tmp_path), sample=True) == {"t": t0, "cpu_t": 61}
    assert srv.last_record(str(tmp_path / "missing")) is None


def test_write_failure_is_logged_once_and_never_raises(srv, tmp_path, caplog):
    blocker = tmp_path / "file-not-folder"
    blocker.write_text("x", encoding="utf-8")
    rlog = srv.ReadingsLog(str(blocker / "sub"), clock=Clock(day_t(2026, 11, 30)))
    srv._last_err.clear()
    with caplog.at_level("WARNING", logger="server"):
        assert rlog.write({"t": 1}) is False
        assert rlog.write({"t": 2}) is False
    assert sum("readings log failed" in r.getMessage() for r in caplog.records) == 1


def test_writes_after_close_are_ignored(srv, tmp_path):
    rlog = srv.ReadingsLog(str(tmp_path), clock=Clock(day_t(2026, 11, 30)))
    rlog.write({"t": 1})
    srv.end_run(rlog)
    assert rlog.write({"t": 2}) is False
    assert [r.get("ev") for r in lines(tmp_path / "readings-2026-11-30.jsonl")] == [None, "stop"]


# ------------------------------------------------------------------ run markers
def test_first_run_has_no_gap(srv, tmp_path):
    rlog = srv.ReadingsLog(str(tmp_path), clock=Clock(day_t(2026, 11, 30)))
    assert srv.begin_run(rlog, boot_time=0) is None
    rlog.close()
    recs = lines(tmp_path / "readings-2026-11-30.jsonl")
    assert [r["ev"] for r in recs] == ["start"] and recs[0]["pid"] == os.getpid()


def test_clean_stop_leaves_no_gap(srv, tmp_path):
    clock = Clock(day_t(2026, 11, 30, 8))
    rlog = srv.ReadingsLog(str(tmp_path), clock=clock)
    srv.begin_run(rlog, boot_time=0)
    rlog.write({"t": clock.t})
    srv.end_run(rlog)
    clock.t += 600
    rlog2 = srv.ReadingsLog(str(tmp_path), clock=clock)
    assert srv.begin_run(rlog2, boot_time=0) is None
    rlog2.close()


@pytest.mark.parametrize("rebooted", [True, False])
def test_unclean_end_writes_a_gap(srv, tmp_path, rebooted):
    clock = Clock(day_t(2026, 11, 30, 8))
    rlog = srv.ReadingsLog(str(tmp_path), clock=clock)
    srv.begin_run(rlog, boot_time=0)
    last = clock.t + 5
    rlog.write({"t": last, "cpu_t": 70})
    rlog.close()                       # no stop marker: the power went
    clock.t = last + 300
    boot = last + 100 if rebooted else last - 3600
    rlog2 = srv.ReadingsLog(str(tmp_path), clock=clock)
    gap = srv.begin_run(rlog2, boot_time=boot)
    rlog2.close()
    assert gap == {"ev": "gap", "from": last, "to": clock.t, "rebooted": rebooted}
    assert [r.get("ev") for r in lines(tmp_path / "readings-2026-11-30.jsonl")][-2:] == ["gap", "start"]


# ------------------------------------------------------------------ rows and history
def test_reading_row_carries_every_field(srv):
    gpu = {"temp": 66.4, "util": 97.0, "power": 251.37, "clock": 1890.0}
    fans = [{"name": "Pump", "hw": "Board", "rpm": 2701.6, "pct": None},
            {"name": "GPU fan", "hw": "Fake", "rpm": None, "pct": 40.0}]
    ups = {"at": 1.0, "input_v": 121, "output_v": 120, "load_pct": 38, "watts": 230,
           "runtime_s": 900, "on_mains": True, "discharging": False}
    row = srv.reading_row(1000.123, cpu_t=71.25, gpu=gpu, board_t=33.0, usage=55.55, mhz=4321.7,
                          fans=fans, ups=ups, ups_err=None)
    assert row == {"v": 2, "t": 1000.12, "cpu_t": 71.2, "gpu_t": 66.4, "board_t": 33.0, "cpu_pct": 55.5,
                   "cpu_mhz": 4322, "gpu_pct": 97.0, "gpu_w": 251.4, "gpu_mhz": 1890,
                   "fans": {"Pump": 2702}, "ups": {"in_v": 121, "out_v": 120, "load": 38,
                                                   "w": 230, "on_bat": False, "rt": 900},
                   "ups_err": None}
    bare = srv.reading_row(5.0, cpu_t=None, gpu=None, board_t=None, usage=1.0, mhz=None,
                           fans=[], ups=None, ups_err="no CyberPower UPS found on USB")
    assert bare["gpu_t"] is None and bare["gpu_w"] is None and bare["ups"] is None
    assert bare["ups_err"] == "no CyberPower UPS found on USB"
    assert len(json.dumps(row)) < 400                 # keeps the files small


def test_history_reload_keeps_the_window_and_thins_to_the_interval(srv, tmp_path):
    now = day_t(2026, 11, 30, 12)
    rlog = srv.ReadingsLog(str(tmp_path), clock=Clock(now - 7200), fsync=lambda fd: None)
    for i in range(7200, 0, -1):                       # two hours at 1 s
        rlog.write({"t": now - i, "cpu_t": 50.0, "gpu_t": 40.0, "board_t": 30.0})
    rlog.write({"ev": "gap", "from": now - 1, "to": now, "rebooted": True})
    rlog.close()
    rows = srv.load_history(str(tmp_path), now, window=3600, interval=1)
    assert len(rows) == 3600 and rows[0][0] == now - 3600
    assert rows[-1] == (now - 1, 40.0, 50.0, 30.0)     # (t, gpu, cpu, zone) like history
    thinned = srv.load_history(str(tmp_path), now, window=3600, interval=10)
    assert len(thinned) == 360
    assert all(b[0] - a[0] >= 10 - 0.05 for a, b in zip(thinned, thinned[1:]))


# ------------------------------------------------------------------ UPS read failures
class FakeDev:
    def __init__(self, fail=None):
        self.fail, self.closed = fail, False

    def open_path(self, path):
        pass

    def get_feature_report(self, rid, size):
        if self.fail:
            raise self.fail
        return [rid, 0x79, 0x00, 0x8c, 0x00, 0, 0, 0] if rid != 0x0b else [rid, 1, 0, 0, 0, 0, 0, 0]

    def close(self):
        self.closed = True


class FakeHid:
    def __init__(self, found=True, fail=None, enum_error=None):
        self.found, self.fail, self.enum_error = found, fail, enum_error
        self.devs = []

    def enumerate(self, vid):
        if self.enum_error:
            raise self.enum_error
        return [{"usage_page": 0x84, "path": b"x"}] if self.found else []

    def device(self):
        d = FakeDev(self.fail)
        self.devs.append(d)
        return d


@pytest.fixture
def ups(srv, monkeypatch):
    srv.ups_state.clear()
    srv.ups_state["at"] = 0.0
    yield srv
    srv.ups_state.clear()
    srv.ups_state["at"] = 0.0


def _ups_msgs(caplog):
    return [r.getMessage() for r in caplog.records if r.getMessage().startswith("ups")]


def test_ups_hidapi_missing_is_reported(ups, caplog):
    def no_hid():
        raise ImportError("No module named 'hid'")
    with caplog.at_level("INFO", logger="server"):
        ups.ups_loop(load_hid=no_hid, sleep=lambda s: None, passes=1)
    assert "hidapi" in ups.ups_state["err"]
    assert len(_ups_msgs(caplog)) == 1


def test_ups_not_found_is_logged_once_not_silent(ups, caplog):
    waits = []
    with caplog.at_level("INFO", logger="server"):
        ups.ups_loop(load_hid=lambda: FakeHid(found=False), sleep=waits.append, passes=3)
    assert ups.ups_state["err"] == "no CyberPower UPS found on USB"
    assert _ups_msgs(caplog) == ["ups: no CyberPower UPS found on USB"]
    assert waits == [30, 30, 30]


def test_ups_read_error_is_logged_and_device_reopened(ups, caplog):
    hid = FakeHid(fail=OSError("read error"))
    with caplog.at_level("INFO", logger="server"):
        ups.ups_loop(load_hid=lambda: hid, sleep=lambda s: None, passes=2)
    assert ups.ups_state["err"] == "read failed: OSError: read error"
    assert len(_ups_msgs(caplog)) == 1
    assert len(hid.devs) == 2 and all(d.closed for d in hid.devs)


def test_ups_enumerate_error_is_a_read_failure_not_absence(ups):
    ups.ups_loop(load_hid=lambda: FakeHid(enum_error=OSError("usb stack")),
                 sleep=lambda s: None, passes=1)
    assert ups.ups_state["err"].startswith("read failed")


def test_ups_recovery_clears_the_error_and_says_so(ups, caplog):
    hid = FakeHid(found=False)
    with caplog.at_level("INFO", logger="server"):
        ups.ups_loop(load_hid=lambda: hid, sleep=lambda s: None, passes=1)
        hid.found = True
        ups.ups_loop(load_hid=lambda: hid, sleep=lambda s: None, passes=2)
    assert ups.ups_state["err"] is None and ups.ups_state["input_v"] == 121
    assert _ups_msgs(caplog) == ["ups: no CyberPower UPS found on USB", "ups reading again"]


def test_ups_problem_text(ups):
    now = 1000.0
    assert ups.ups_problem(now) == "no UPS reading yet"
    ups.ups_state.update(at=now - 2)
    assert ups.ups_problem(now) is None
    ups.ups_state.update(at=now - 42)
    assert ups.ups_problem(now) == "no UPS reading for 42 s"
    ups.ups_state.update(err="no CyberPower UPS found on USB")
    assert ups.ups_problem(now) == "no CyberPower UPS found on USB"


# ------------------------------------------------------------------ issues saved as they start
def _active_on_disk(srv):
    with open(srv.ACTIVE_FILE, encoding="utf-8") as f:
        return json.load(f)


def test_issue_is_on_disk_as_soon_as_it_starts_and_gone_when_it_ends(srv):
    found = {"cool_Pump": ("CPU", "error", "CPU coolant pump has stopped (0 RPM)", 4)}
    srv.track_issues(100.0, found)
    assert not os.path.exists(srv.ACTIVE_FILE) or _active_on_disk(srv) == {}   # still in hold
    srv.track_issues(104.0, found)
    saved = _active_on_disk(srv)
    assert saved["cool_Pump"]["msg"] == "CPU coolant pump has stopped (0 RPM)"
    assert saved["cool_Pump"]["since"] == 100
    srv.track_issues(110.0, {})
    assert _active_on_disk(srv) == {}


def test_active_file_is_not_rewritten_every_pass(srv, monkeypatch):
    found = {"cpu_temp": ("CPU", "warn", "CPU temperature high: 180 °F", 0)}
    writes = []
    real = srv.save_active
    monkeypatch.setattr(srv, "save_active", lambda a: (writes.append(dict(a)), real(a)))
    for t in range(10):
        srv.track_issues(100.0 + t, found)
    assert len(writes) == 1


def _seed_open_issues(srv, issues):
    with open(srv.ACTIVE_FILE, "w", encoding="utf-8") as f:
        json.dump(issues, f)


OPEN = {"cool_Pump": {"id": "cool_Pump", "since": 900, "cat": "CPU", "sev": "error",
                      "msg": "CPU coolant pump has stopped (0 RPM)"},
        "power_volts": {"id": "power_volts", "since": 950, "cat": "Power", "sev": "warn",
                        "msg": "Mains voltage out of range: 96 V"}}


@pytest.mark.parametrize("kp41, rebooted, reason", [
    (True, True, "interrupted by power loss"),
    (False, True, "interrupted by a Windows restart"),
    (None, True, "interrupted when the PC went down (cause unknown)"),
    (None, False, "interrupted when the monitor stopped"),
])
def test_open_issues_are_closed_with_why_they_ended(srv, tmp_path, kp41, rebooted, reason):
    _seed_open_issues(srv, OPEN)
    last_t = 1000.0
    with open(srv.LAST_FILE, "w", encoding="utf-8") as f:
        json.dump({"t": last_t, "cpu": 70.0, "mains_v": 96}, f)
    boot = last_t + 60 if rebooted else last_t - 3600
    rlog = srv.ReadingsLog(str(tmp_path / "r"), clock=Clock(last_t + 120))
    srv.check_last_shutdown(rlog, boot_time=boot, kp41=lambda t: kp41, threaded=False)
    rlog.close()
    pump = srv.issue_log[0]
    assert pump["id"] == "cool_Pump" and pump["end"] == 1000 and reason in pump["msg"]
    with open(srv.ISSUE_LOG_FILE, encoding="utf-8") as f:
        assert reason in f.read()
    volts = [p for p in srv.power_log if "Mains voltage" in p["msg"]]
    assert len(volts) == 1 and reason in volts[0]["msg"]
    assert _active_on_disk(srv) == {}
    hard = [p for p in srv.power_log if "hard shut off" in p["msg"]]
    assert len(hard) == (1 if kp41 else 0)
    evs = [r.get("ev") for r in srv.load_readings(str(tmp_path / "r"), 0, 1e10)]
    assert evs == (["power_loss"] if kp41 else [])


def test_shutdown_check_uses_the_newer_readings_log(srv, tmp_path):
    with open(srv.LAST_FILE, "w", encoding="utf-8") as f:
        json.dump({"t": 1000.0, "cpu": 50.0}, f)           # black box lagged behind
    rlog = srv.ReadingsLog(str(tmp_path / "r"), clock=Clock(day_t(2026, 11, 30)))
    rlog.write({"t": 1003.0, "cpu_t": 88.0, "gpu_t": 70.0, "cpu_pct": 99.0, "gpu_w": 300.0,
                "ups": {"in_v": 118}})
    rlog.write({"ev": "start", "t": 2000.0})
    seen = []
    srv.check_last_shutdown(rlog, boot_time=1500.0, kp41=lambda t: seen.append(t) or True,
                            threaded=False)
    rlog.close()
    assert seen == [1003.0]
    hard = [p for p in srv.power_log if "hard shut off" in p["msg"]][0]
    assert "CPU 190 °F" in hard["msg"] and "mains 118 V" in hard["msg"] and hard["end"] == 1003


# ------------------------------------------------------------------ PR #10 review findings
def test_retention_counts_calendar_days_not_24_hour_blocks(srv, tmp_path):
    """r4740416437: across a daylight-saving change, 7 x 86400 s is not 7 calendar days."""
    import datetime
    for when in (day_t(2026, 11, 8, 0, 30), day_t(2026, 3, 15, 0, 30), day_t(2026, 6, 1, 12)):
        folder = tmp_path / str(int(when))
        folder.mkdir()
        today = datetime.date.fromtimestamp(when)
        for back in range(5, 11):
            (folder / f"readings-{today - datetime.timedelta(days=back)}.jsonl").write_text("{}\n")
        rlog = srv.ReadingsLog(str(folder), keep_days=7, clock=Clock(when))
        gone = sorted(rlog.prune())
        assert gone == sorted(f"readings-{today - datetime.timedelta(days=b)}.jsonl" for b in (8, 9, 10))


def test_unwritten_gap_is_not_reported_as_saved(srv, tmp_path, caplog):
    """r4740416453"""
    (tmp_path / "readings-2026-11-30.jsonl").write_text(json.dumps({"t": 1.0}) + "\n")
    rlog = srv.ReadingsLog(str(tmp_path), clock=Clock(day_t(2026, 11, 30)))
    rlog.write = lambda rec: False
    with caplog.at_level("WARNING", logger="server"):
        assert srv.begin_run(rlog, boot_time=0) is None
    assert any("gap" in r.getMessage() for r in caplog.records)


def test_stop_is_written_and_the_log_closed_in_one_step(srv, tmp_path):
    """r4740416460: no sampler line may land between "stop" and closing."""
    rlog = srv.ReadingsLog(str(tmp_path), clock=Clock(day_t(2026, 11, 30)))
    rlog.write({"t": 1})
    rlog.close = lambda: pytest.fail("end_run must not close in a second, separate step")
    srv.end_run(rlog)
    assert rlog.write({"t": 2}) is False
    assert lines(tmp_path / "readings-2026-11-30.jsonl")[-1]["ev"] == "stop"


def test_active_save_is_retried_until_it_succeeds(srv, monkeypatch):
    """r4740416486"""
    results = [False, False, True]
    calls = []
    monkeypatch.setattr(srv, "save_active", lambda a: (calls.append(dict(a)), results.pop(0))[1])
    found = {"cpu_temp": ("CPU", "warn", "CPU temperature high: 180 °F", 0)}
    for t in range(6):
        srv.track_issues(100.0 + t, found)
    assert len(calls) == 3                    # failed, failed, saved, then no more writes


def test_ups_reading_and_reason_come_from_one_snapshot(srv):
    """r4740416500"""
    now = 1000.0
    fresh = {"at": now - 5, "err": "read failed: OSError: x", "input_v": 120}
    ups, err = srv.ups_reading(now, fresh)
    assert ups["input_v"] == 120 and err is None
    ups, err = srv.ups_reading(now, {**fresh, "at": now - 30})
    assert ups is None and err == "read failed: OSError: x"


class Ran:
    def __init__(self, rc, out):
        self.returncode, self.stdout, self.stderr = rc, out, ""


@pytest.mark.parametrize("rc, out, want", [
    (0, "2\n", True), (0, "0\n", False), (1, "", None), (0, "ERR: access denied\n", None),
    (0, "", None),
])
def test_kernel_power_query_failure_is_not_zero_matches(srv, rc, out, want):
    """r4740416507: a failed event-log query must read as 'unknown', never as 'no power loss'."""
    assert srv.kernel_power_41_since(1000.0, run=lambda *a, **k: Ran(rc, out)) is want


def test_open_issues_stay_on_disk_until_closed(srv, tmp_path):
    """r4740416516: if the PC dies again while the previous run's issues are being closed,
    they are still there to close next time."""
    _seed_open_issues(srv, OPEN)
    with open(srv.LAST_FILE, "w", encoding="utf-8") as f:
        json.dump({"t": 1000.0}, f)
    on_disk = []

    def kp41(t):        # runs before the closures are written
        on_disk.append(set(srv.read_active()))
        return True
    rlog = srv.ReadingsLog(str(tmp_path / "r"), clock=Clock(2000.0))
    srv.check_last_shutdown(rlog, boot_time=1500.0, kp41=kp41, threaded=False)
    assert on_disk == [set(OPEN)]
    assert srv.read_active() == {}
    # the sampler saving its own (empty) set meanwhile must not drop the pending ones
    _seed_open_issues(srv, OPEN)
    srv.check_last_shutdown(rlog, boot_time=1500.0,
                            kp41=lambda t: (srv.save_active({}), on_disk.append(set(srv.read_active())))[0] or True,
                            threaded=False)
    assert on_disk[-1] == set(OPEN)
    rlog.close()


def test_gap_is_anchored_to_the_last_record_before_recovery_writes(srv, tmp_path):
    """r4740416527: the recovery's power_loss marker must not become the gap's start."""
    rlog = srv.ReadingsLog(str(tmp_path), clock=Clock(day_t(2026, 11, 30, 9)))
    last = day_t(2026, 11, 30, 8)
    rlog.write({"t": last, "cpu_t": 60.0})
    gap = srv.start_persistence(rlog, boot_time=last + 60, kp41=lambda t: True, threaded=False)
    rlog.close()
    assert gap["from"] == last and gap["rebooted"] is True
    evs = [r.get("ev") for r in lines(tmp_path / "readings-2026-11-30.jsonl")]
    assert evs == [None, "gap", "start", "power_loss"]
