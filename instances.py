"""Find earlier copies of PC Monitor (app.py / server.py) running from a folder.

Kept free of GUI imports so it can be unit-tested on its own.
"""
import os

SCRIPTS = ("app.py", "server.py")


def runs_our_script(name, cmdline, cwd, here):
    """True if a process (name, command line list, working folder) is Python
    running app.py or server.py from the folder `here`."""
    if not (name or "").lower().startswith("python"):
        return False
    mine = {os.path.normcase(os.path.abspath(os.path.join(here, s))) for s in SCRIPTS}
    for arg in (cmdline or [])[1:]:
        if arg.startswith("-"):
            continue
        path = arg if os.path.isabs(arg) else os.path.join(cwd or "", arg)
        if os.path.normcase(os.path.abspath(path)) in mine:
            return True
    return False


def find_previous(here, me):
    """psutil.Process objects for our scripts from `here`, excluding pid `me`."""
    import psutil
    found = []
    for p in psutil.process_iter(["pid", "name", "cmdline", "cwd"]):
        try:
            if p.pid != me and runs_our_script(p.info["name"], p.info["cmdline"], p.info["cwd"], here):
                found.append(p)
        except (psutil.Error, OSError):
            continue
    return found
