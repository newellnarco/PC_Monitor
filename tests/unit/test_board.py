"""Unit tests for the motherboard card's server side (docs/DESIGN.md F17):
cleaning the WMI result, the one-time read and its retries, and the card id."""
import json
import subprocess
import types

import pytest

FULL = {"board_maker": "Micro-Star International Co., Ltd.",
        "board_model": "MPG B560I GAMING EDGE WIFI (MS-7D19)", "board_version": "1.0",
        "serial": "SECRET-SERIAL-1234", "bios_vendor": "American Megatrends International, LLC.",
        "bios_version": "1.90", "bios_date": "2024-07-06",
        "system_maker": "Micro-Star International Co., Ltd.", "system_model": "MS-7D19",
        "chassis": [3]}
FIELDS = ("board_maker", "board_model", "board_version", "serial", "bios_vendor",
          "bios_version", "bios_date", "system_maker", "system_model", "chassis")


# ---------------------------------------------------------------- parse_board
def test_full_result_is_kept(srv):
    b = srv.parse_board(FULL)
    assert set(b) == set(FIELDS)
    assert b["board_model"] == "MPG B560I GAMING EDGE WIFI (MS-7D19)"
    assert b["serial"] == "SECRET-SERIAL-1234"
    assert b["bios_date"] == "2024-07-06"
    assert b["chassis"] == "Desktop"


@pytest.mark.parametrize("placeholder", [
    "Default string", "To be filled by O.E.M.", " system serial number ", "Base Board Serial Number",
    "System Product Name", "SYSTEM MANUFACTURER", "System Version", "Not Applicable", "Not Specified",
    "None", "N/A", "O.E.M.", "Chassis Serial Number", "Serial Number", "123456789", "0", "Invalid",
    "x.x", "", "   "])
def test_vendor_placeholders_mean_not_reported(srv, placeholder):
    b = srv.parse_board({**FULL, "serial": placeholder, "system_model": placeholder})
    assert b["serial"] is None and b["system_model"] is None
    assert b["board_model"] == FULL["board_model"]


@pytest.mark.parametrize("bad", [None, 5, 1.0, True, False, ["x"], {"a": 1}])
def test_non_strings_mean_not_reported(srv, bad):
    b = srv.parse_board({**FULL, "board_maker": bad, "bios_version": bad})
    assert b["board_maker"] is None and b["bios_version"] is None


def test_strings_are_trimmed_and_capped(srv):
    b = srv.parse_board({**FULL, "board_version": "  Rev 1.1 \r\n", "board_model": "M" * 500})
    assert b["board_version"] == "Rev 1.1"
    assert b["board_model"] == "M" * 100


@pytest.mark.parametrize("date, want", [("2024-07-06", "2024-07-06"), ("7/5/2024", None),
                                        ("2024-7-6", None), ("20240706000000.000000+000", None),
                                        (20240706, None), (None, None)])
def test_bios_date_must_be_iso(srv, date, want):
    assert srv.parse_board({**FULL, "bios_date": date})["bios_date"] == want


@pytest.mark.parametrize("codes, want", [
    ([3], "Desktop"), ([7], "Tower"), ([10], "Notebook"), ([35], "Mini PC"),
    ([2, 9], "Laptop"),            # Unknown is skipped for a known code
    ([1], None), ([2], None), ([], None), ([0], None), ([-3], None),   # 0: a missing class read as [int]$null
    ([True], None), (["3"], None), (3, None), (None, None), ({"a": 3}, None),
    ([99], "type 99")])
def test_chassis_codes(srv, codes, want):
    assert srv.parse_board({**FULL, "chassis": codes})["chassis"] == want


def test_missing_keys_and_non_dict(srv):
    assert srv.parse_board({}) == {k: None for k in FIELDS}
    assert srv.parse_board(["not", "a", "dict"]) == {k: None for k in FIELDS}


# ----------------------------------------------------------------- read_board
def _runner(stdout="", code=0, exc=None):
    calls = []

    def run(args, **kw):
        calls.append((args, kw))
        if exc:
            raise exc
        return types.SimpleNamespace(returncode=code, stdout=stdout, stderr="")
    run.calls = calls
    return run


def test_read_board_ok(srv):
    run = _runner(json.dumps(FULL))
    r = srv.read_board(run=run)
    assert r["status"] == "ok" and r["board_maker"] == FULL["board_maker"] and r["chassis"] == "Desktop"
    args, kw = run.calls[0]
    assert args[0] == "powershell" and "Win32_BaseBoard" in args[-1]
    assert kw["timeout"] == srv.BOARD_TIMEOUT            # every query has a deadline


@pytest.mark.parametrize("run", [
    _runner(json.dumps(FULL), code=1),                                   # non-zero exit
    _runner("SECRET-SERIAL-1234 not json"),                              # not JSON
    _runner(json.dumps(["SECRET-SERIAL-1234"])),                         # not an object
    _runner(""),                                                         # nothing
    _runner(exc=subprocess.TimeoutExpired("powershell", 30, output="SECRET-SERIAL-1234")),
])
def test_read_board_failures_raise_without_the_output(srv, run):
    with pytest.raises(srv.BoardQueryError) as e:
        srv.read_board(run=run)
    assert "SECRET" not in str(e.value)                  # the output holds the serial number


# ----------------------------------------------------------------- board_loop
def test_board_loop_stops_after_the_first_success(srv, monkeypatch):
    monkeypatch.setattr(srv, "board_info", {"status": "loading"})
    reads, sleeps = [], []
    srv.board_loop(read=lambda: reads.append(1) or {"status": "ok", **dict.fromkeys(FIELDS)},
                   sleep=sleeps.append)
    assert reads == [1] and sleeps == []
    assert srv.board_info["status"] == "ok"


def test_board_loop_retries_then_reports_error_without_logging_the_serial(srv, monkeypatch, caplog):
    monkeypatch.setattr(srv, "board_info", {"status": "loading"})
    srv._last_err.pop("motherboard details", None)
    reads, sleeps, seen = [], [], []

    def read():
        reads.append(1)
        seen.append(srv.board_info["status"])
        raise ValueError("board query failed (exit 1)")

    srv.board_loop(read=read, sleep=sleeps.append)
    assert len(reads) == srv.BOARD_TRIES == 3
    assert sleeps == [srv.BOARD_RETRY_WAIT] * 2
    assert seen == ["loading"] * 3                        # still "loading" while retrying
    assert srv.board_info == {"status": "error"}
    assert "motherboard details failed" in caplog.text
    assert "SECRET" not in caplog.text


def test_board_loop_succeeds_on_a_retry(srv, monkeypatch):
    monkeypatch.setattr(srv, "board_info", {"status": "loading"})
    results = [ValueError("x"), {"status": "ok", **dict.fromkeys(FIELDS)}]

    def read():
        r = results.pop(0)
        if isinstance(r, Exception):
            raise r
        return r
    sleeps = []
    srv.board_loop(read=read, sleep=sleeps.append)
    assert srv.board_info["status"] == "ok" and sleeps == [srv.BOARD_RETRY_WAIT]


# ------------------------------------------------------------- card id
def test_mobo_is_a_card_that_can_be_hidden_and_laid_out(srv):
    assert "mobo" in srv.CARD_IDS
    srv.apply_settings({"hidden": ["mobo", "cpu"]})
    assert srv.settings["hidden"] == ["cpu", "mobo"]
    srv.apply_settings({"layout": {"mobo": {"x": 0, "y": 10, "w": 300, "h": None}}})
    assert srv.settings["layout"] == {"mobo": {"x": 0, "y": 10, "w": 300, "h": None}}


# ------------------------------------- partial results (PR #5 review, PCM-PAGE-009)
def test_one_failed_wmi_class_gives_a_partial_result_keeping_the_rest(srv):
    r = srv.read_board(run=_runner(json.dumps({**FULL, "chassis": [], "failed": ["Win32_SystemEnclosure"]})))
    assert r["status"] == "partial" and r["failed"] == ["Win32_SystemEnclosure"]
    assert r["board_model"] == FULL["board_model"] and r["chassis"] is None


def test_failed_list_is_cleaned(srv):
    r = srv.read_board(run=_runner(json.dumps({**FULL, "failed": ["Win32_BIOS", "Evil<script>", 5, True]})))
    assert r["status"] == "partial" and r["failed"] == ["Win32_BIOS"]
    for bad in ([], None, "Win32_BIOS", {"a": 1}):          # nothing (valid) failed
        r = srv.read_board(run=_runner(json.dumps({**FULL, "failed": bad})))
        assert r["status"] == "ok" and "failed" not in r


def test_the_script_reports_each_class_that_fails(srv):
    for cls in ("Win32_BaseBoard", "Win32_BIOS", "Win32_ComputerSystem", "Win32_SystemEnclosure"):
        assert f"Q '{cls}'" in srv.BOARD_PS                 # every class goes through the reporting helper
    assert "SilentlyContinue" not in srv.BOARD_PS            # failures must not be swallowed


def _partial(**kw):
    return {"status": "partial", **dict.fromkeys(FIELDS), "board_maker": "MSI", "failed": ["Win32_BIOS"], **kw}


def test_partial_result_is_shown_at_once_and_retried(srv, monkeypatch, caplog):
    monkeypatch.setattr(srv, "board_info", {"status": "loading"})
    srv._last_err.pop("motherboard details", None)
    results, seen, sleeps = [_partial(), {"status": "ok", **dict.fromkeys(FIELDS)}], [], []

    def sleep(s):
        sleeps.append(s)
        seen.append(srv.board_info["status"])             # the partial result is published while waiting
    srv.board_loop(read=lambda: results.pop(0), sleep=sleep)
    assert seen == ["partial"] and sleeps == [srv.BOARD_RETRY_WAIT]
    assert srv.board_info["status"] == "ok"
    assert "Win32_BIOS" in caplog.text


def test_still_partial_after_the_last_try_stays_partial(srv, monkeypatch):
    monkeypatch.setattr(srv, "board_info", {"status": "loading"})
    srv.board_loop(read=lambda: _partial(), sleep=lambda s: None)
    assert srv.board_info["status"] == "partial" and srv.board_info["board_maker"] == "MSI"


def test_a_later_failure_keeps_the_earlier_partial_result(srv, monkeypatch):
    monkeypatch.setattr(srv, "board_info", {"status": "loading"})
    results = [_partial(), ValueError("x"), ValueError("y")]

    def read():
        r = results.pop(0)
        if isinstance(r, Exception):
            raise r
        return r
    srv.board_loop(read=read, sleep=lambda s: None)
    assert srv.board_info["status"] == "partial"
