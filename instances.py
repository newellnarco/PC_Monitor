"""Find earlier copies of PC Monitor (app.py / server.py) running from a folder.

Kept free of GUI imports so it can be unit-tested on its own.
"""
import os

SCRIPTS = ("app.py", "server.py")


# Python options that take a value as the next argument (python -W error server.py).
_OPTS_WITH_VALUE = {"-W", "-X", "--check-hash-based-pycs"}


def script_of(cmdline):
    """The script a Python command line runs, or None (for -c, -m, an interactive
    session, or a missing command line). Only the script operand counts: arguments
    after it belong to the script and are not run (python other.py server.py runs
    other.py)."""
    args = list(cmdline or [])[1:]
    i = 0
    while i < len(args):
        a = args[i]
        if a == "--":
            return args[i + 1] if i + 1 < len(args) else None
        if a in ("-c", "-m") or (a.startswith("-") and not a.startswith("--") and a[1:2] in ("c", "m")):
            return None                     # runs a command or module, not a script file
        if a in _OPTS_WITH_VALUE:
            i += 2
            continue
        if a.startswith("-") and a != "-":
            i += 1                          # flag, or an option with its value attached (-Wd)
            continue
        return a if a != "-" else None
    return None


def runs_our_script(name, cmdline, cwd, here):
    """True if a process (name, command line list, working folder) is Python
    running app.py or server.py from the folder `here`."""
    if not (name or "").lower().startswith("python"):
        return False
    script = script_of(cmdline)
    if not script:
        return False
    mine = {os.path.normcase(os.path.abspath(os.path.join(here, s))) for s in SCRIPTS}
    path = script if os.path.isabs(script) else os.path.join(cwd or "", script)
    return os.path.normcase(os.path.abspath(path)) in mine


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
