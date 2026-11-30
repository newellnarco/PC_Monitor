"""F21 integration: ups_loop on a fake CyberPower HID device whose mains drops for about
half a second between full readings."""
import time

import pytest

REPORTS = {0x08: [8, 100, 227, 8, 44, 1], 0x09: [9, 240, 0], 0x0a: [10, 17, 1],
           0x0e: [14, 120], 0x0f: [15, 119, 0], 0x10: [16, 100, 0, 139, 0],
           0x12: [18, 119, 0], 0x13: [19, 21], 0x14: [20, 6], 0x17: [23, 0],
           0x18: [24, 232, 3, 220, 5], 0x19: [25, 218, 0], 0x1d: [29, 222, 0]}


class Dev:
    def __init__(self):
        self.status_reads = 0

    def open_path(self, path):
        pass

    def close(self):
        pass

    def get_feature_report(self, rid, size):
        if rid == 0x0b:
            self.status_reads += 1
            # reads 3 and 4 (about 0.5 s) see the mains gone and the battery discharging
            return [11, 20] if self.status_reads in (3, 4) else [11, 17]
        return REPORTS[rid]


class Hid:
    def __init__(self):
        self.dev = Dev()

    def enumerate(self, vid):
        return [{"usage_page": 0x84, "path": b"fake"}]

    def device(self):
        return self.dev


@pytest.fixture
def ups(srv):
    srv.ups_state.clear()
    srv.ups_state["at"] = 0.0
    srv.ups_transfers.clear()
    srv._ups_watch = srv.UpsTransferWatch()
    yield srv
    srv.ups_state.clear()
    srv.ups_state["at"] = 0.0
    srv.ups_transfers.clear()


def test_loop_reads_extras_and_records_a_short_switch_to_battery(ups):
    hid = Hid()
    t0 = time.time()
    ups.ups_loop(load_hid=lambda: hid, sleep=time.sleep, passes=1)
    assert time.time() - t0 >= 1.5                   # watched status between full readings
    st = ups.ups_state
    assert (st["input_v"], st["battery_v"], st["test"], st["va"]) == (119, 27.3, 6, 222)
    assert st["fully_charged"] and not st["boost"] and not st["overload"]
    assert hid.dev.status_reads >= 6
    assert len(ups.ups_transfers) == 1
    tr = ups.ups_transfers[0]
    assert 0.2 <= tr["secs"] <= 1.0 and tr["input_v"] == 119
    ups.drain_ups_transfers()
    assert ups.power_log[0]["msg"].startswith("UPS switched to battery for ")
    assert ups.ups_state["on_mains"] is True
