"""Windows-only system tests for the GPU helper's setup (DESIGN.md F20): the admin-only check
of the Python it runs elevated (PCM-GPU-011) and Task Scheduler's handling of a second start
while the helper still runs (PCM-GPU-006). They use throwaway folders and a throwaway task
and never touch the video card. Windows CI runs as an administrator; elsewhere they skip."""
import json
import pathlib
import subprocess
import sys
import time
import uuid

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[2]

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Windows only")


def _is_admin():
    import ctypes
    return bool(ctypes.windll.shell32.IsUserAnAdmin())


def _ps(script, timeout=180):
    out = subprocess.run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", script],
                         capture_output=True, text=True, timeout=timeout)
    assert out.returncode == 0, out.stderr
    return out.stdout.strip()


def _tree_check(folder):
    acl = str(ROOT / "gpu_acl.ps1")
    return _ps(f". '{acl}'; $w = Test-AdminOnlyTree '{folder}'; if ($w) {{ 'REFUSED: ' + $w }} else {{ 'OK' }}")


@pytest.fixture
def protected(tmp_path):
    """A folder (with a subfolder and file) owned by and writable only by administrators."""
    if not _is_admin():
        pytest.skip("needs an administrator (Windows CI runs as one)")
    d = tmp_path / "py"
    d.mkdir()
    subprocess.run(["icacls", str(d), "/inheritance:r", "/grant:r", "*S-1-5-32-544:(OI)(CI)F",
                    "*S-1-5-18:(OI)(CI)F", "*S-1-5-32-545:(OI)(CI)RX"], check=True, capture_output=True)
    (d / "Lib").mkdir()                       # children inherit the rules above
    (d / "pythonw.exe").write_bytes(b"")
    (d / "Lib" / "site.py").write_text("")
    subprocess.run(["icacls", str(d), "/setowner", "*S-1-5-32-544", "/T", "/C"],
                   check=True, capture_output=True)
    return d


def test_an_admin_only_python_folder_passes(protected):
    assert _tree_check(protected) == "OK"


@pytest.mark.parametrize("child", ["pythonw.exe", "Lib", "Lib/site.py"])
def test_a_writable_item_under_an_admin_only_folder_is_refused(protected, child):
    """PCM-GPU-011 (CodeRabbit): checking only the folder missed a child with its own ACL."""
    subprocess.run(["icacls", str(protected / child), "/grant", "*S-1-5-32-545:(M)"],
                   check=True, capture_output=True)
    r = _tree_check(protected)
    assert r.startswith("REFUSED") and "can change" in r, r
    # Control: the old check, of the folder alone, passes this tree.
    acl = str(ROOT / "gpu_acl.ps1")
    assert _ps(f". '{acl}'; if (Test-AdminOnlyItem '{protected}') {{ 'X' }} else {{ 'OK' }}") == "OK"


def _owned_by_me(path):
    me = subprocess.run(["whoami"], capture_output=True, text=True, check=True).stdout.strip()
    subprocess.run(["icacls", str(path), "/setowner", me], check=True, capture_output=True)


def test_a_person_owned_file_the_helper_loads_is_refused(protected):
    """PCM-GPU-011: the owner of a file can always make it writable, so it is refused (never
    "repaired": its content could already have been changed)."""
    _owned_by_me(protected / "Lib" / "site.py")
    r = _tree_check(protected)
    assert r.startswith("REFUSED") and "is owned by" in r, r


def test_cache_folders_and_site_packages_are_not_checked(protected):
    """PCM-GPU-011: on the Office PC 17 .pyc files belonged to the person. The helper's Python
    never reads __pycache__ folders or site-packages (-S and a pycache_prefix, see
    tests/unit test_the_helper_python_ignores_planted_cache_files), so they don't block setup."""
    for d in (protected / "Lib" / "__pycache__", protected / "Lib" / "site-packages"):
        d.mkdir()
        (d / "x.cpython-314.pyc").write_bytes(b"")
        _owned_by_me(d / "x.cpython-314.pyc")
        _owned_by_me(d)
    assert _tree_check(protected) == "OK"


def test_a_link_under_the_python_folder_is_refused(protected, tmp_path):
    target = tmp_path / "elsewhere"
    target.mkdir()
    subprocess.run(["cmd", "/c", "mklink", "/J", str(protected / "Lib" / "linked"), str(target)],
                   check=True, capture_output=True)
    r = _tree_check(protected)
    assert r.startswith("REFUSED") and "is a link" in r, r


# ------------------------------------------------------------ Task Scheduler queueing
FAKE_HELPER = """import json, sys, time
d = sys.argv[1]
with open(d + "/request.json") as f:
    req = json.load(f)
with open(d + "/log.txt", "a") as f:
    f.write("run " + req["preset"] + "\\n")
time.sleep(4)
with open(d + "/log.txt", "a") as f:
    f.write("done " + req["preset"] + "\\n")
"""


def _settings_from_setup():
    """The apply task's settings exactly as gpu_setup.ps1 builds them."""
    s = (ROOT / "gpu_setup.ps1").read_text(encoding="utf-8")
    return s[s.index("$set = "):s.index("Register-ScheduledTask -TaskName 'PC Monitor GPU'")]


def _run_two_starts(tmp_path, settings_ps):
    """Start a throwaway task, save a new request while it runs, start it again; return the log."""
    if not _is_admin():
        pytest.skip("needs an administrator (Windows CI runs as one)")
    d = tmp_path / f"q{uuid.uuid4().hex[:6]}"
    d.mkdir()
    subprocess.run(["icacls", str(d), "/grant", "*S-1-5-18:(OI)(CI)F"], check=True, capture_output=True)
    (d / "helper.py").write_text(FAKE_HELPER)
    (d / "request.json").write_text(json.dumps({"preset": "gaming"}))
    name = f"PC Monitor test {uuid.uuid4().hex[:8]}"
    py = sys.executable
    _ps(f"""{settings_ps}
$a = New-ScheduledTaskAction -Execute '{py}' -Argument '-I "{d / 'helper.py'}" "{d}"'
$p = New-ScheduledTaskPrincipal -UserId 'S-1-5-18' -RunLevel Highest
Register-ScheduledTask -TaskName '{name}' -Action $a -Principal $p -Settings $set -Force | Out-Null""")
    log = d / "log.txt"
    try:
        subprocess.run(["schtasks", "/Run", "/TN", name], check=True, capture_output=True)
        deadline = time.monotonic() + 30
        while not (log.exists() and "run gaming" in log.read_text()):
            assert time.monotonic() < deadline, "the throwaway task never started"
            time.sleep(0.2)
        (d / "request.json").write_text(json.dumps({"preset": "performance"}))
        subprocess.run(["schtasks", "/Run", "/TN", name], check=True, capture_output=True)
        deadline = time.monotonic() + 30           # one run takes about 4 s
        while time.monotonic() < deadline and log.read_text().count("done") < 2:
            time.sleep(0.5)
        if log.read_text().count("done") == 2:     # after the runs ended: a start runs again
            deadline = time.monotonic() + 30       # "done" is written before the process exits
            while _ps(f"(Get-ScheduledTask -TaskName '{name}').State") != "Ready":
                assert time.monotonic() < deadline, "the throwaway task never stopped"
                time.sleep(0.5)
            (d / "request.json").write_text(json.dumps({"preset": "silent"}))
            subprocess.run(["schtasks", "/Run", "/TN", name], check=True, capture_output=True)
            deadline = time.monotonic() + 30
            while time.monotonic() < deadline and "done silent" not in log.read_text():
                time.sleep(0.5)
        return log.read_text().split()
    finally:
        _ps(f"Unregister-ScheduledTask -TaskName '{name}' -Confirm:$false")


def test_a_change_saved_while_the_helper_runs_is_applied_after_it(tmp_path):
    """PCM-GPU-006 (CodeRabbit follow-up): with setup's own task settings, a second start
    during a run queues, the queued run reads the newest request (latest wins), and a start
    after the runs ended runs again."""
    log = _run_two_starts(tmp_path, _settings_from_setup())
    assert log == ["run", "gaming", "done", "gaming", "run", "performance", "done", "performance",
                   "run", "silent", "done", "silent"], log


def test_the_queue_test_can_tell_a_dropped_start(tmp_path):
    """Control for the test above: with IgnoreNew (the old setting) the second start is
    dropped, so the test above would fail if setup went back to it."""
    settings = _settings_from_setup().replace("-MultipleInstances Queue", "-MultipleInstances IgnoreNew")
    log = _run_two_starts(tmp_path, settings)
    assert log == ["run", "gaming", "done", "gaming"], log
