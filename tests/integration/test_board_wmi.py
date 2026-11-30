"""Integration test: the real motherboard query (docs/DESIGN.md F17) against Windows'
own WMI, through PowerShell, as server.py runs it.

Opt-in (PC_MONITOR_WMI_TEST=1): it reads this PC's firmware, so it is not part of the
hermetic suite CI runs (PR #5 review). The parsing and retry logic it relies on is covered
by tests/unit/test_board.py with canned output."""
import os
import sys
import time

import pytest

pytestmark = [
    pytest.mark.skipif(sys.platform != "win32", reason="WMI is Windows-only"),
    pytest.mark.skipif(os.environ.get("PC_MONITOR_WMI_TEST") != "1",
                       reason="reads this PC's firmware; set PC_MONITOR_WMI_TEST=1 to run"),
]

FIELDS = ("board_maker", "board_model", "board_version", "serial", "bios_vendor",
          "bios_version", "bios_date", "system_maker", "system_model", "chassis")


def test_real_wmi_query_returns_clean_fields_within_its_deadline(srv):
    t0 = time.time()
    r = srv.read_board()
    assert time.time() - t0 < srv.BOARD_TIMEOUT
    assert r["status"] == "ok"
    assert set(r) == {"status", *FIELDS}
    for k in FIELDS:
        assert r[k] is None or (isinstance(r[k], str) and r[k] and len(r[k]) <= 100), (k, type(r[k]))
    # every Windows PC reports at least who made the board or the system
    assert r["board_maker"] or r["system_maker"]
