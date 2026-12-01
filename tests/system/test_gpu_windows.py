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
    out = subprocess.run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command",
                          "$ErrorActionPreference = 'Stop'\n" + script],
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


def test_a_virtual_environment_is_refused(tmp_path):
    """PCM-GPU-013: a venv's standard library is in its base install, not the folder checked."""
    acl = str(ROOT / "gpu_acl.ps1")
    venv = tmp_path / "venv"
    (venv / "Scripts").mkdir(parents=True)
    (venv / "pyvenv.cfg").write_text("home = C:\\Elsewhere\n")
    r = _ps(f". '{acl}'; Test-PlainPython '{venv / 'Scripts'}'")
    assert "virtual environment" in r, r
    assert _ps(f". '{acl}'; if (Test-PlainPython '{pathlib.Path(sys.executable).parent}') {{ 'X' }} else {{ 'OK' }}") == "OK"


def test_the_private_copy_is_admin_only_and_runs_the_helper(tmp_path):
    """PCM-GPU-013: setup's copy of this Python passes the check and loads the helper with
    setup's flags, finding nothing outside the copy."""
    if not _is_admin():
        pytest.skip("needs an administrator (Windows CI runs as one)")
    acl = str(ROOT / "gpu_acl.ps1")
    rt = tmp_path / "rt"
    _ps(f". '{acl}'; Copy-PrivatePython '{pathlib.Path(sys.executable).parent}' '{rt}'", timeout=600)
    assert _tree_check(rt) == "OK"
    # gpu_helper puts its own folder (here the repo, in setup Program Files) first again, so
    # the repo can appear more than once: leave out every copy of it, not just index 0.
    code = (f"import os, sys; sys.path.insert(0, {str(ROOT)!r}); import gpu_helper, gpu_fans; "
            f"print([p for p in sys.path if os.path.normcase(p) != os.path.normcase({str(ROOT)!r})"
            f" and not p.lower().startswith({str(rt).lower()!r})])")
    out = subprocess.run([str(rt / "python.exe"), "-I", "-S", "-B", "-c", code],
                         capture_output=True, text=True, timeout=60)
    assert out.returncode == 0 and out.stdout.strip() == "[]", out


def test_setup_protects_what_it_wrote_and_empties_the_cache_folder(tmp_path):
    """PCM-GPU-015 (CodeRabbit): files an elevated run writes belong to the person, and a
    cache folder could hold planted bytecode. Protect-AdminOnly makes the whole folder
    admin-only; New-EmptyFolder clears the cache folder and refuses a link there."""
    if not _is_admin():
        pytest.skip("needs an administrator (Windows CI runs as one)")
    acl = str(ROOT / "gpu_acl.ps1")
    dest = tmp_path / "PC Monitor"
    (dest / "pycache").mkdir(parents=True)
    (dest / "gpu_helper.py").write_text("")
    (dest / "pycache" / "gpu_control.cpython-314.pyc").write_bytes(b"planted")
    subprocess.run(["icacls", str(dest / "gpu_helper.py"), "/grant", "*S-1-5-32-545:(M)"],
                   check=True, capture_output=True)
    # The leftover cache folder itself is writable by Users and owned by the person.
    subprocess.run(["icacls", str(dest / "pycache"), "/grant", "*S-1-5-32-545:(OI)(CI)M"],
                   check=True, capture_output=True)
    _owned_by_me(dest / "pycache")
    assert "can change" in _tree_check(dest) or "owned by" in _tree_check(dest)
    _ps(f". '{acl}'; New-EmptyFolder '{dest / 'pycache'}'; Protect-AdminOnly '{dest}'")
    assert list((dest / "pycache").iterdir()) == []
    assert _tree_check(dest) == "OK"
    target = tmp_path / "elsewhere"
    target.mkdir()
    subprocess.run(["cmd", "/c", "rmdir", str(dest / "pycache")], check=True, capture_output=True)
    subprocess.run(["cmd", "/c", "mklink", "/J", str(dest / "pycache"), str(target)],
                   check=True, capture_output=True)
    out = subprocess.run(["powershell", "-NoProfile", "-Command",
                          f"$ErrorActionPreference='Stop'; . '{acl}'; New-EmptyFolder '{dest / 'pycache'}'"],
                         capture_output=True, text=True)
    assert out.returncode != 0 and "is a link" in out.stderr + out.stdout, out
    assert target.exists()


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


def test_setup_registers_the_elevated_fan_loop_with_no_time_limit():
    """PCM-GPU-023: the fan task runs `gpu_helper.py fans` from logon until logoff (no time
    limit, one instance) and setup restarts it on the files just installed."""
    s = (ROOT / "gpu_setup.ps1").read_text(encoding="utf-8")
    block = s[s.index("$fSet = "):s.index("$fAction = ")]
    out = _ps(block + "\n$fSet.ExecutionTimeLimit; $fSet.MultipleInstances; $fSet.RestartCount")
    assert out.split() == ["PT0S", "IgnoreNew", "3"], out
    assert "'{0} \"{1}\" fans'" in s and "Register-ScheduledTask -TaskName 'PC Monitor GPU fans'" in s
    assert s.index("Stop-ScheduledTask -TaskName $t") < s.index("Copy-PrivatePython $src $runtime") < \
        s.index("Start-ScheduledTask -TaskName 'PC Monitor GPU fans'")
