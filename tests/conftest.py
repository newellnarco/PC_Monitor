"""Shared fixtures. Tests import the app modules straight from the repo root."""
import copy
import os
import sys
import types

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import server  # noqa: E402
import inspect  # noqa: E402
import subprocess  # noqa: E402


_POPEN_SIG = inspect.signature(subprocess.Popen.__init__)


class _CheckedPopen(subprocess.Popen):
    """Every server.py a test starts must have the live speed test off, checked on the
    environment the process really gets (PCM-ISO-018; CodeRabbit PR #18)."""
    def __init__(self, args, *a, **kw):
        argv = args if isinstance(args, (list, tuple)) else [args]
        if any(os.path.basename(str(x)) == "server.py" for x in argv):
            # env may come by keyword or by position (CodeRabbit PR #18)
            env = _POPEN_SIG.bind(None, args, *a, **kw).arguments.get("env")
            env = os.environ if env is None else env
            assert env.get("PC_MONITOR_SPEEDTEST") == "0", \
                "a test started server.py with the live speed test on: pass PC_MONITOR_SPEEDTEST=0"
        super().__init__(args, *a, **kw)


subprocess.Popen = _CheckedPopen      # for the whole run, before any fixture starts a server

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
try:                                  # browser tests: guard every route handler (PCM-ISO-019)
    import route_guard  # noqa: E402
except ImportError:                   # no Playwright here: there are no browser tests to guard
    route_guard = None
if route_guard:
    route_guard.install()

# Factory defaults, written out rather than copied from server.settings: importing
# server.py loads the developer's own settings.json, which must not leak into tests.
FACTORY_SETTINGS = {"interval": 1, "hidden": [], "window": None, "layout": None,
                    "top_procs": 5, "events_shown": 5,
                    "fan_ranges": {"pump": [2000, 2600, 4200, 6000],
                                   "cpu_fan": [1, 400, 2200, 2800]},
                    "temp_targets": {"gpu": [167, 176], "cpu": [158, 176], "zone": [113, 131]},
                    "psu_replaced_at": None}


@pytest.fixture
def srv(tmp_path, monkeypatch):
    """server module with its data files pointed at a temp folder and state reset."""
    for name, fname in (("SETTINGS_FILE", "settings.json"), ("LAST_FILE", "last_sample.json"),
                        ("ISSUE_LOG_FILE", "event_log.jsonl"),
                        ("POWER_LOG_FILE", "power_log.jsonl"),
                        ("ACTIVE_FILE", "active_issues.json"), ("READINGS_DIR", "readings")):
        monkeypatch.setattr(server, name, str(tmp_path / fname), raising=False)
    monkeypatch.setattr(server.rgb, "choice_file", str(tmp_path / "rgb_choice.json"))
    server.settings.clear()
    server.settings.update(copy.deepcopy(FACTORY_SETTINGS))
    server._pending.clear()
    server._active.clear()
    server.issue_log.clear()
    server.power_log.clear()
    server.history.clear()
    server.latest.clear()
    server.speed_now.clear()
    yield server


@pytest.fixture
def app_module(tmp_path, monkeypatch):
    """app.py imported with pywebview and pystray stubbed (they need a desktop)."""
    monkeypatch.setitem(sys.modules, "webview", types.ModuleType("webview"))
    monkeypatch.setitem(sys.modules, "pystray", types.ModuleType("pystray"))
    sys.modules.pop("app", None)
    import app
    monkeypatch.setattr(app, "SETTINGS_FILE", str(tmp_path / "settings.json"))
    monkeypatch.setattr(app, "ICON_FILE", str(tmp_path / "icon.ico"))
    yield app
    sys.modules.pop("app", None)
