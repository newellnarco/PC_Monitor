"""Integration test (Windows): helper programs the server starts end when the server
process is killed outright (design F19, ledger PCM-INST-003)."""
import os
import subprocess
import sys

import psutil
import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="job objects are Windows-only")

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


def run_and_kill(tie):
    env = {**os.environ, "PC_MONITOR_PORT": "8798"}
    parent = subprocess.Popen([sys.executable, "-c", PARENT.format(root=ROOT, tie=tie)],
                              cwd=ROOT, env=env, stdout=subprocess.PIPE, text=True)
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


def test_children_end_when_the_server_is_killed():
    assert not run_and_kill(tie=True), "child kept running after the server was killed"


def test_control_without_the_job_the_child_survives():
    # Shows the test above can tell the difference: Windows leaves children running.
    assert run_and_kill(tie=False)
