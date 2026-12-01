"""Integration test (Windows): helper programs the server starts end when the server
process is killed outright (design F19, ledger PCM-INST-003)."""
import json
import os
import shutil
import subprocess
import sys

import psutil
import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
APP_FILES = sorted(n for n in os.listdir(ROOT) if n.endswith((".py", ".ps1")) or n == "index.html")
# Factory defaults written into the copy, so the developer's own settings never reach the
# subprocess's `import server` (PCM-ISO-008).
FACTORY_SETTINGS = {"interval": 1, "hidden": [], "window": None, "layout": None,
                    "top_procs": 5, "events_shown": 5, "theme": "dark", "font_scale": 100}

WINDOWS_ONLY = pytest.mark.skipif(sys.platform != "win32", reason="job objects are Windows-only")

# A stand-in for server.py: optionally ties its children to itself the way server.py does,
# starts a long-running child, prints the child's pid, then waits to be killed.
PARENT = r"""
import subprocess, sys, time
sys.path.insert(0, {root!r})
if {tie}:
    import server
    assert server.tie_children_to_server(), "job object was not set up"
child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"])
print(child.pid, flush=True)
time.sleep(120)
"""


def app_copy(folder):
    """The app in a temp folder: the subprocess imports server.py from here, so its data
    files (settings.json, debug.log, event logs) are the copy's, never the checkout's."""
    for name in APP_FILES:
        shutil.copy(os.path.join(ROOT, name), folder)
    with open(os.path.join(folder, "settings.json"), "w", encoding="utf-8") as f:
        json.dump(FACTORY_SETTINGS, f)
    return str(folder)


def run_and_kill(tie, folder):
    env = {**os.environ, "PC_MONITOR_PORT": "8798"}
    parent = subprocess.Popen([sys.executable, "-c", PARENT.format(root=folder, tie=tie)],
                              cwd=folder, env=env, stdout=subprocess.PIPE, text=True)
    try:
        child_pid = int(parent.stdout.readline())
        child = psutil.Process(child_pid)
        assert child.is_running()
        parent.kill()                       # TerminateProcess: no clean-up code runs
        parent.wait(10)
        try:
            child.wait(5)
            return False                    # child ended with its parent
        except psutil.TimeoutExpired:
            child.kill()
            return True                     # child outlived its parent
    finally:
        if parent.poll() is None:
            parent.kill()


@WINDOWS_ONLY
def test_children_end_when_the_server_is_killed(tmp_path):
    assert not run_and_kill(True, app_copy(tmp_path)), "child kept running after the server was killed"


@WINDOWS_ONLY
def test_control_without_the_job_the_child_survives(tmp_path):
    # Shows the test above can tell the difference: Windows leaves children running.
    assert run_and_kill(False, app_copy(tmp_path))


def test_the_subprocess_uses_the_copy_not_the_checkout(tmp_path):
    folder = app_copy(tmp_path)
    out = subprocess.run([sys.executable, "-c", f"import sys; sys.path.insert(0, {folder!r}); "
                          "import server; print(server.SETTINGS_FILE)"],
                         cwd=folder, capture_output=True, text=True, timeout=60)
    assert out.returncode == 0, out.stderr
    assert os.path.dirname(out.stdout.strip()) == folder
