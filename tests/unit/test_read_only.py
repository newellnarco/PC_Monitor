"""PCM-GPU-025 (owner, 2026-12-01: "kill settings you changed the gpu, pump or cpu or other
fans ... and get rid of lighting and gpu controls"): PC Monitor only reads hardware. No
source file may change GPU limits, clocks or fans, set a board fan through
LibreHardwareMonitor, talk to OpenRGB, register a scheduled task or ask for elevation."""
import pathlib
import re

ROOT = pathlib.Path(__file__).resolve().parents[2]
SOURCES = sorted(p for p in ROOT.iterdir() if p.suffix in (".py", ".ps1", ".html"))
WRITERS = {
    "nvidia-smi write (-pl, -lgc, -rgc, -ac, -rac, -pm)": r"""["']-(pl|lgc|rgc|ac|rac|pm)["']""",
    "NVAPI fan write": r"SetCoolerLevels|ClientFanCoolersSetControl",
    "LibreHardwareMonitor control write": r"action=Set|[\"']action[\"']\s*:\s*[\"']Set",
    "OpenRGB": r"(?i)openrgb|6742",
    "scheduled task change": r"(?i)Register-ScheduledTask|schtasks\s*/(create|change|run)|[\"']/(Create|Change|Run)[\"']",
    "elevation": r"(?i)-Verb\s+RunAs|ShellExecuteW?\b.*runas|[\"']runas[\"']",
}


def test_sources_found():
    names = {p.name for p in SOURCES}
    assert {"server.py", "index.html", "app.py"} <= names


def test_no_source_writes_to_hardware():
    hits = [f"{p.name}: {what}" for p in SOURCES for what, rx in WRITERS.items()
            if re.search(rx, p.read_text(encoding="utf-8", errors="replace"))]
    assert hits == [], hits


def test_the_removed_control_modules_are_gone():
    for name in ("gpu_control.py", "gpu_fans.py", "gpu_helper.py", "gpu_service.py",
                 "gpu_setup.ps1", "gpu_acl.ps1", "rgb_control.py", "board_fans.py"):
        assert not (ROOT / name).exists(), name
