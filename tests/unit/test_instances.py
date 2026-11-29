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


# CodeRabbit PR #2: only the script Python runs counts, not later arguments.
def test_arguments_after_another_script_are_not_matched():
    assert not runs_our_script("python.exe", ["python.exe", "other.py", os.path.join(HERE, "server.py")], OTHER, HERE)
    assert not runs_our_script("python.exe", ["python.exe", "other.py", "app.py"], HERE, HERE)


def test_module_and_command_runs_are_not_scripts():
    assert not runs_our_script("python.exe", ["python.exe", "-m", "server"], HERE, HERE)
    assert not runs_our_script("python.exe", ["python.exe", "-c", "import x", "server.py"], HERE, HERE)


def test_options_with_values_before_the_script():
    assert runs_our_script("python.exe", ["python.exe", "-W", "ignore", "-X", "utf8", "server.py"], HERE, HERE)
    assert runs_our_script("python.exe", ["python.exe", "-Wd", "-u", "app.py"], HERE, HERE)
    assert not runs_our_script("python.exe", ["python.exe", "-W", "server.py", "other.py"], HERE, HERE)
