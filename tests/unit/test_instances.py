"""Unit tests for instances.py: recognising earlier copies of the app to stop on launch."""
import os

from instances import runs_our_script

HERE = os.path.abspath(os.path.join(os.sep, "apps", "pc-monitor"))
OTHER = os.path.abspath(os.path.join(os.sep, "other", "publisher"))


def test_relative_script_in_our_folder():
    assert runs_our_script("pythonw.exe", ["pythonw.exe", "app.py"], HERE, HERE)
    assert runs_our_script("python.exe", ["python.exe", "server.py"], HERE, HERE)


def test_absolute_script_path_from_any_folder():
    assert runs_our_script("pythonw.exe", ["pythonw.exe", os.path.join(HERE, "server.py")], os.sep, HERE)


def test_interpreter_flags_before_script():
    assert runs_our_script("python.exe", ["python.exe", "-u", "server.py"], HERE, HERE)


def test_same_script_name_in_another_folder_is_left_alone():
    assert not runs_our_script("pythonw.exe", ["pythonw.exe", "app.py"], OTHER, HERE)
    assert not runs_our_script("pythonw.exe", ["pythonw.exe", os.path.join(OTHER, "server.py")], HERE, HERE)


def test_other_scripts_and_programs_are_left_alone():
    assert not runs_our_script("python.exe", ["python.exe", "-m", "max3.ops.watchdog"], HERE, HERE)
    assert not runs_our_script("node.exe", ["node.exe", "app.py"], HERE, HERE)


def test_missing_command_line_or_folder():
    assert not runs_our_script("python.exe", None, HERE, HERE)
    assert not runs_our_script("python.exe", ["python.exe", "app.py"], None, HERE)
