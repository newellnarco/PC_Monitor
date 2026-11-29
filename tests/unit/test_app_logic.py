"""Unit tests for app.py's window helpers (pywebview/pystray are stubbed)."""
import json
import os
import shutil
import socket

from PIL import Image


def test_load_geometry_defaults_when_missing_or_bad(app_module):
    assert app_module.load_geometry() == app_module.DEFAULT
    with open(app_module.SETTINGS_FILE, "w") as f:
        f.write("not json")
    assert app_module.load_geometry() == app_module.DEFAULT


def test_load_geometry_uses_saved_window(app_module):
    with open(app_module.SETTINGS_FILE, "w") as f:
        json.dump({"window": {"x": 5, "y": 6, "width": 900, "height": 700}}, f)
    assert app_module.load_geometry() == {"x": 5, "y": 6, "width": 900, "height": 700}
    with open(app_module.SETTINGS_FILE, "w") as f:
        json.dump({"window": None}, f)
    assert app_module.load_geometry() == app_module.DEFAULT


def test_make_icon_uses_icon_png_cropped_square(app_module, tmp_path, monkeypatch):
    shutil.copy(os.path.join(os.path.dirname(app_module.__file__), "icon.png"), tmp_path)
    monkeypatch.setattr(app_module, "HERE", str(tmp_path))
    img = app_module.make_icon()
    assert img.size == (256, 256)
    assert Image.open(app_module.ICON_FILE).format == "ICO"


def test_make_icon_draws_fallback_without_picture(app_module, tmp_path, monkeypatch):
    monkeypatch.setattr(app_module, "HERE", str(tmp_path))
    assert app_module.make_icon().size == (64, 64)
    assert os.path.exists(app_module.ICON_FILE)


def test_server_up_detects_listening_port(app_module, monkeypatch):
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    s.listen()
    monkeypatch.setattr(app_module, "PORT", s.getsockname()[1])
    assert app_module.server_up()
    s.close()
    assert not app_module.server_up()


class FakeWindow:
    def __init__(self):
        self.x, self.y, self.width, self.height = 10, 20, 800, 600
        self.calls = []

    def resize(self, w, h):
        self.calls.append(("resize", w, h))
        self.width, self.height = w, h

    def move(self, x, y):
        self.calls.append(("move", x, y))
        self.x, self.y = x, y

    def hide(self):
        self.calls.append(("hide",))

    def show(self):
        self.calls.append(("show",))

    def destroy(self):
        self.calls.append(("destroy",))


class FakeTray:
    visible = False
    stopped = False

    def stop(self):
        self.stopped = True


def make_api(app_module, monkeypatch, area=(0, 0, 1920, 1040)):
    api = app_module.Api()
    api._window, api._tray = FakeWindow(), FakeTray()
    monkeypatch.setattr(api, "_work_area", lambda: area)
    monkeypatch.setattr(api, "_hwnd", lambda: None)

    def set_bounds(x, y, w, h):        # no Win32 here: use the window's own calls
        w, h = api._fit_screen(w, h)
        api._window.move(int(x), int(y))
        api._window.resize(w, h)
    monkeypatch.setattr(api, "set_bounds", set_bounds)
    return api


def test_fit_screen_clamps_to_min_and_work_area(app_module, monkeypatch):
    api = make_api(app_module, monkeypatch)
    assert api._fit_screen(100, 100) == app_module.MIN_SIZE
    assert api._fit_screen(5000, 5000) == (1920, 1040)
    api = make_api(app_module, monkeypatch, area=None)
    assert api._fit_screen(5000, 5000) == (5000, 5000)


def test_resize_and_geometry(app_module, monkeypatch):
    api = make_api(app_module, monkeypatch)
    api.resize(1000.6, 700)
    assert api.geometry() == {"x": 10, "y": 20, "width": 1000, "height": 700}


def test_toggle_maximize_and_back(app_module, monkeypatch):
    api = make_api(app_module, monkeypatch)
    assert api.toggle_maximize() is True
    assert api.geometry() == {"x": 0, "y": 0, "width": 1920, "height": 1040}
    assert api.toggle_maximize() is False
    assert api.geometry() == {"x": 10, "y": 20, "width": 800, "height": 600}


def test_minimize_restore_close(app_module, monkeypatch):
    api = make_api(app_module, monkeypatch)
    api.minimize()
    assert api._tray.visible and api._window.calls[-1] == ("hide",)
    api.restore()
    assert not api._tray.visible and api._window.calls[-1] == ("show",)
    api.close()
    assert api._tray.stopped and api._window.calls[-1] == ("destroy",)
