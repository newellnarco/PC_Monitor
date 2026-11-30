"""F21 integration: ups_loop on a fake CyberPower HID device whose mains drops between full
readings. A fake clock advances with the injected sleep, so durations don't depend on how
fast the host runs (review PR #16, PCM-ISO-016)."""
import pytest

REPORTS = {0x08: [8, 100, 227, 8, 44, 1], 0x09: [9, 240, 0], 0x0a: [10, 17, 1],
           0x0e: [14, 120], 0x0f: [15, 119, 0], 0x10: [16, 100, 0, 139, 0],
           0x12: [18, 119, 0], 0x13: [19, 21], 0x14: [20, 6], 0x17: [23, 0],
           0x18: [24, 232, 3, 220, 5], 0x19: [25, 218, 0], 0x1d: [29, 222, 0]}
ON, OFF = [11, 17], [11, 20]          # AC present + fully charged / discharging


class Dev:
    def __init__(self, status_seq, fail_at=None, input_v=119):
        self.seq, self.fail_at, self.status_reads = status_seq, fail_at, 0
        self.input_v = input_v

    def open_path(self, path):
        pass

    def close(self):
        pass

    def get_feature_report(self, rid, size):
        if rid == 0x0b:
            self.status_reads += 1
            if self.status_reads == self.fail_at:
                raise OSError("read error")
            return self.seq(self.status_reads)
        if rid == 0x0f:
            return [15, self.input_v, 0]
        return REPORTS[rid]


class Hid:
    def __init__(self, dev):
        self.dev = dev

    def enumerate(self, vid):
        return [{"usage_page": 0x84, "path": b"fake"}]

    def device(self):
        return self.dev


@pytest.fixture
def ups(srv, monkeypatch):
    clock = [1000.0]
    monkeypatch.setattr(srv, "_now", lambda: clock[0])
    monkeypatch.setattr(srv, "_ups_watch", srv.UpsTransferWatch())
    srv.ups_state.clear()
    srv.ups_state["at"] = 0.0
    srv.ups_transfers.clear()
    srv.clock = clock

    def sleep(s):
        clock[0] += s
    srv.fake_sleep = sleep
    yield srv
    srv.ups_state.clear()
    srv.ups_state["at"] = 0.0
    srv.ups_transfers.clear()


def run(ups, dev, passes=1):
    ups.ups_loop(load_hid=lambda: Hid(dev), sleep=ups.fake_sleep, passes=passes)


def test_loop_reads_extras_and_records_a_short_switch_to_battery(ups):
    # reads 1 and 2 are the full reading; 3 and 4 (0.5 s) see the mains gone
    dev = Dev(lambda n: OFF if n in (3, 4) else ON)
    run(ups, dev)
    st = ups.ups_state
    assert (st["input_v"], st["battery_v"], st["test"], st["va"]) == (119, 27.3, 6, 222)
    assert st["fully_charged"] and not st["boost"] and not st["overload"]
    assert dev.status_reads >= 6
    assert list(ups.ups_transfers) == [{"start": 1000.25, "end": 1000.75, "secs": 0.5,
                                         "input_v": 119}]
    ups.drain_ups_transfers()
    assert ups.power_log[0]["msg"] == "UPS switched to battery for 0.5 s (mains was 119 V)"
    assert ups.ups_state["on_mains"] is True


def test_a_switch_seen_by_the_full_reading_is_closed_by_the_status_poll(ups):
    """Review r4743857552: the full reading's on-battery status reaches the watcher."""
    dev = Dev(lambda n: OFF if n <= 2 else ON, input_v=0)
    run(ups, dev)
    assert len(ups.ups_transfers) == 1
    assert ups.ups_transfers[0]["start"] == 1000.0 and ups.ups_transfers[0]["secs"] == 0.25


def test_mains_back_after_a_battery_full_reading_has_no_stale_voltage(ups):
    """Review r4743857565: 0 V from the battery-time reading must not be judged as mains."""
    dev = Dev(lambda n: OFF if n <= 2 else ON, input_v=0)
    run(ups, dev)
    assert ups.ups_state["on_mains"] is True and ups.ups_state["input_v"] is None
    found = {}
    ups.ups_issues(found, ups.ups_state)
    assert "power_volts" not in found


def test_a_failed_status_read_drops_an_open_switch(ups):
    """Review r4743857541: a communication gap is not counted as time on battery."""
    dev = Dev(lambda n: OFF if n == 3 else ON, fail_at=4)
    run(ups, dev, passes=2)                 # second pass reopens and sees mains
    assert list(ups.ups_transfers) == []
    assert ups.ups_state["err"] is None and ups.ups_state["on_mains"] is True
