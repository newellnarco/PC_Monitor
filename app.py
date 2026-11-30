"""PC Monitor as a frameless desktop window.

Shows the dashboard with no browser chrome; the page draws its own menu bar
(Edit / Save / minimize / X). Minimizing hides the window and puts an icon in
the system tray. The sensor server runs as a separate background process, so
closing this window does not interrupt the one-hour temperature history.

Starting the app replaces any copy already running: earlier windows and the
sensor server from this folder are stopped, then a fresh server is started.
Diagnostics go to debug.log in this folder.

Run:  pythonw app.py
"""
import ctypes
import json
import logging
import os
import socket
import subprocess
import sys
import threading
import time

from ctypes import wintypes

import psutil
import pystray
import webview
from PIL import Image, ImageDraw

from instances import find_previous

HERE = os.path.dirname(os.path.abspath(__file__))
HOST, PORT = "127.0.0.1", int(os.environ.get("PC_MONITOR_PORT", 8765))
SETTINGS_FILE = os.path.join(HERE, "settings.json")
ICON_FILE = os.path.join(HERE, "icon.ico")
DEFAULT = {"width": 1100, "height": 820, "x": None, "y": None}
MIN_SIZE = (360, 300)
LOG_FILE = os.path.join(HERE, "debug.log")

LOG_LIMIT = 2_000_000
LOG_FORMAT = "%(asctime)s %(name)s %(levelname)s %(message)s"
logging.basicConfig(filename=LOG_FILE, encoding="utf-8", level=logging.INFO, format=LOG_FORMAT)
log = logging.getLogger("app")


def rotate_log(path=LOG_FILE, limit=LOG_LIMIT):
    """Start a new debug.log past `limit` bytes, keeping the previous one as debug.log.1.
    Call it once earlier copies have exited: on Windows a file another process (or this
    one) has open cannot be renamed, so this process closes its own handler first."""
    try:
        if os.path.getsize(path) <= limit:
            return False
    except OSError:
        return False
    root = logging.getLogger()
    for h in list(root.handlers):
        if isinstance(h, logging.FileHandler) and os.path.abspath(h.baseFilename) == os.path.abspath(path):
            root.removeHandler(h)
            h.close()
    try:
        os.replace(path, path + ".1")
        rotated = True
    except OSError as e:
        rotated = False
        failure = e
    handler = logging.FileHandler(path, encoding="utf-8")
    handler.setFormatter(logging.Formatter(LOG_FORMAT))
    root.addHandler(handler)
    if not rotated:
        log.warning("could not start a new debug.log (%s); still appending", failure)
    return rotated


def stop_previous():
    """Stop earlier copies of this app (windows and sensor server) running from
    this folder, so a launch always starts clean. Other Python programs are left alone."""
    found = find_previous(HERE, os.getpid())
    for p in found:
        try:
            log.info("stopping previous instance pid %d: %s", p.pid, " ".join(p.cmdline()))
            p.terminate()
        except psutil.Error:
            pass
    gone, alive = psutil.wait_procs(found, timeout=5)
    for p in alive:
        try:
            p.kill()
        except psutil.Error:
            pass
    psutil.wait_procs(alive, timeout=3)
    for _ in range(20):                 # wait until the port is free again
        if not server_up():
            break
        time.sleep(0.25)


def server_up():
    try:
        socket.create_connection((HOST, PORT), timeout=0.5).close()
        return True
    except OSError:
        return False


def ensure_server():
    if server_up():
        return
    exe = os.path.join(os.path.dirname(sys.executable), "pythonw.exe")
    if not os.path.exists(exe):
        exe = sys.executable
    flags = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
    subprocess.Popen([exe, os.path.join(HERE, "server.py")], cwd=HERE,
                     creationflags=flags, close_fds=True)
    log.info("starting sensor server")
    for _ in range(40):
        if server_up():
            return
        time.sleep(0.25)
    log.error("sensor server did not open port %d within 10 s", PORT)


def load_geometry():
    """Window size/position saved by the page's Save button (via the server)."""
    try:
        with open(SETTINGS_FILE, encoding="utf-8") as f:
            return {**DEFAULT, **(json.load(f).get("window") or {})}
    except (OSError, ValueError, AttributeError):
        return dict(DEFAULT)


def make_icon():
    """App/tray icon. A picture saved in this folder as icon.png (or .jpg/.jpeg/.webp)
    is used, cropped to its centre square; otherwise a small bar-chart tile is drawn."""
    for name in ("icon.png", "icon.jpg", "icon.jpeg", "icon.webp"):
        path = os.path.join(HERE, name)
        if os.path.exists(path):
            try:
                pic = Image.open(path).convert("RGBA")
                side = min(pic.size)
                left, top = (pic.width - side) // 2, (pic.height - side) // 2
                pic = pic.crop((left, top, left + side, top + side)).resize((256, 256), Image.LANCZOS)
                pic.save(ICON_FILE, sizes=[(16, 16), (32, 32), (48, 48), (64, 64), (256, 256)])
                return pic
            except Exception:
                break
    img = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.rounded_rectangle((2, 2, 61, 61), radius=12, fill="#0d1117", outline="#58a6ff", width=3)
    for x, top, colour in ((14, 36, "#7ee787"), (27, 22, "#58a6ff"), (40, 30, "#f85149")):
        d.rounded_rectangle((x, top, x + 9, 50), radius=2, fill=colour)
    try:
        img.save(ICON_FILE, sizes=[(16, 16), (32, 32), (48, 48), (64, 64)])
    except OSError:
        pass
    return img


def set_window_icon(window):
    """Give the window (and so the taskbar button) the app icon instead of Python's."""
    try:
        import ctypes
        user32 = ctypes.windll.user32
        user32.LoadImageW.restype = ctypes.c_void_p
        user32.SendMessageW.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_void_p, ctypes.c_void_p]
        hwnd = window.native.Handle.ToInt64()
        for which, size in ((0, 16), (1, 48)):          # ICON_SMALL, ICON_BIG
            icon = user32.LoadImageW(None, ICON_FILE, 1, size, size, 0x10)   # IMAGE_ICON, LR_LOADFROMFILE
            if icon:
                user32.SendMessageW(hwnd, 0x80, which, icon)                # WM_SETICON
    except Exception:
        pass


class Api:
    """Called from the page's menu bar (window.pywebview.api.*)."""

    def __init__(self):
        self._window = None
        self._tray = None
        self._restore_bounds = None      # set while maximized

    def _hwnd(self):
        return ctypes.c_void_p(self._window.native.Handle.ToInt64())

    def _work_area(self):
        """(left, top, width, height) of the usable area of the monitor the window is on."""
        class MONITORINFO(ctypes.Structure):
            _fields_ = [("cbSize", wintypes.DWORD), ("rcMonitor", wintypes.RECT),
                        ("rcWork", wintypes.RECT), ("dwFlags", wintypes.DWORD)]

        user32 = ctypes.windll.user32
        user32.MonitorFromWindow.restype = ctypes.c_void_p
        info = MONITORINFO(cbSize=ctypes.sizeof(MONITORINFO))
        monitor = user32.MonitorFromWindow(self._hwnd(), 2)               # nearest monitor
        if not user32.GetMonitorInfoW(ctypes.c_void_p(monitor), ctypes.byref(info)):
            return None
        r = info.rcWork
        return r.left, r.top, r.right - r.left, r.bottom - r.top

    def _fit_screen(self, width, height):
        """Never larger than the screen the window is on (it may still sit on any screen)."""
        width, height = max(MIN_SIZE[0], int(width)), max(MIN_SIZE[1], int(height))
        area = self._work_area()
        if area:
            width, height = min(width, area[2]), min(height, area[3])
        return width, height

    def geometry(self):
        w = self._window
        return {"x": w.x, "y": w.y, "width": w.width, "height": w.height}

    def resize(self, width, height):
        self._window.resize(*self._fit_screen(width, height))

    def set_bounds(self, x, y, width, height):
        """Move and resize in one step (used when dragging the left or top edge)."""
        width, height = self._fit_screen(width, height)
        try:
            ctypes.windll.user32.SetWindowPos(self._hwnd(), None, int(x), int(y), width, height,
                                              0x0004 | 0x0010)    # SWP_NOZORDER | SWP_NOACTIVATE
        except Exception:
            self._window.move(int(x), int(y))
            self._window.resize(width, height)

    def toggle_maximize(self):
        """Fill the monitor's work area (leaving the taskbar), or go back. Returns True if now maximized."""
        if self._restore_bounds:
            self.set_bounds(*self._restore_bounds)
            self._restore_bounds = None
            return False
        area = self._work_area()
        if not area:
            return False
        w = self._window
        self._restore_bounds = (w.x, w.y, w.width, w.height)
        self.set_bounds(*area)
        return True

    def minimize(self):
        """Hide the window; it lives on as a tray icon until restored."""
        self._window.hide()
        self._tray.visible = True

    def restore(self, *_):
        self._tray.visible = False
        self._window.show()

    def close(self, *_):
        if self._tray:
            self._tray.stop()
        self._window.destroy()


if __name__ == "__main__":
    try:    # own taskbar identity, so Windows doesn't group it under Python's icon
        import ctypes
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("PCMonitor.Dashboard")
    except Exception:
        pass
    log.info("app starting (pid %d)", os.getpid())
    try:
        stop_previous()
    except Exception:
        log.exception("could not stop previous instances")
    rotate_log()                      # only now: earlier copies had the log open
    ensure_server()
    geo = load_geometry()
    api = Api()
    api._window = webview.create_window(
        "PC Monitor", f"http://{HOST}:{PORT}/?app=1",
        width=geo["width"], height=geo["height"], x=geo["x"], y=geo["y"],
        min_size=MIN_SIZE, frameless=True, easy_drag=False,
        background_color="#0d1117", js_api=api)

    api._tray = pystray.Icon(
        "pc-monitor", make_icon(), "PC Monitor",
        menu=pystray.Menu(
            pystray.MenuItem("Show PC Monitor", api.restore, default=True),  # left-click
            pystray.MenuItem("Exit", api.close)))
    # the tray icon stays hidden until the window is minimized
    threading.Thread(target=lambda: api._tray.run(setup=lambda icon: None), daemon=True).start()

    def restore_geometry():
        # The size given at creation comes out slightly smaller on a frameless
        # window, so re-apply the saved geometry exactly once it is on screen.
        api._window.events.shown -= restore_geometry   # first show only
        set_window_icon(api._window)
        api._window.resize(geo["width"], geo["height"])
        if geo["x"] is not None and geo["y"] is not None:
            api._window.move(geo["x"], geo["y"])

    api._window.events.shown += restore_geometry
    api._window.events.loaded += lambda: log.info("page loaded: %s", api._window.get_current_url())
    # tests drive the real window over WebView2's DevTools port (tests/system/test_app_window.py);
    # pywebview sets the browser arguments itself, so the WEBVIEW2_* environment variable is ignored
    if os.environ.get("PC_MONITOR_DEBUG_PORT"):
        webview.settings["REMOTE_DEBUGGING_PORT"] = int(os.environ["PC_MONITOR_DEBUG_PORT"])
    webview.start()
    log.info("window closed")
    try:
        api._tray.stop()
    except Exception:
        pass
