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


def gpu_reader_args(fields):
    """The arguments server.py's gpu_loop starts nvidia-smi with (after the program)."""
    return [f"--query-gpu={fields}", "--format=csv,noheader,nounits", "-l", "1"]


def is_orphan_gpu_reader(name, cmdline, fields, parent_started, started):
    """True if a process is a PC Monitor GPU reader (nvidia-smi streaming our own
    `--query-gpu=<fields>` with `-l`) whose parent server is gone. `parent_started` is
    the start time of the process now holding the parent's id (None if there is none);
    a parent started after the child means the id was reused, so the real parent is gone."""
    if not (name or "").lower().startswith("nvidia-smi"):
        return False
    args = list(cmdline or [])[1:]          # the program path may be spelled any way
    if args != gpu_reader_args(fields):     # exactly the server's own reader, nothing else
        return False
    return parent_started is None or parent_started > started


def stop_orphan_gpu_readers(fields):
    """Stop GPU readers left running by an earlier server that was killed. Returns
    how many were stopped."""
    import psutil
    stopped = 0
    for p in psutil.process_iter(["name", "cmdline", "ppid", "create_time"]):
        try:
            try:
                parent_started = psutil.Process(p.info["ppid"]).create_time()
            except (psutil.NoSuchProcess, ValueError):
                parent_started = None
            if is_orphan_gpu_reader(p.info["name"], p.info["cmdline"], fields,
                                    parent_started, p.info["create_time"]):
                p.kill()
                stopped += 1
        except (psutil.Error, OSError):
            continue
    return stopped
