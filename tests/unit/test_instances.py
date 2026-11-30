"""Unit tests for instances.py: recognising earlier copies of the app to stop on launch."""
import os

from instances import gpu_reader_args, is_orphan_gpu_reader, runs_our_script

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


# ------------------------------------------------ orphaned nvidia-smi readers (F19)
FIELDS = "name,temperature.gpu,utilization.gpu"
OURS = [r"C:\WINDOWS\SYSTEM32\nvidia-smi.exe", *gpu_reader_args(FIELDS)]


def test_our_reader_with_no_parent_is_an_orphan():
    assert is_orphan_gpu_reader("nvidia-smi.exe", OURS, FIELDS, parent_started=None, started=100.0)


def test_our_reader_whose_parent_id_was_reused_is_an_orphan():
    assert is_orphan_gpu_reader("nvidia-smi.exe", OURS, FIELDS, parent_started=200.0, started=100.0)


def test_our_reader_with_a_live_parent_is_kept():
    assert not is_orphan_gpu_reader("nvidia-smi.exe", OURS, FIELDS, parent_started=50.0, started=100.0)


def test_other_programs_and_queries_are_never_touched():
    other_query = ["nvidia-smi", "--query-gpu=name", "-l", "1"]
    one_shot = [a for a in OURS if a not in ("-l", "1")]
    slower = OURS[:-1] + ["60"]                       # same fields, another program's interval
    other_format = [OURS[0], OURS[1], "--format=csv", "-l", "1"]
    extra = OURS + ["-i", "0"]
    for name, cmd in (("nvidia-smi.exe", other_query), ("nvidia-smi.exe", one_shot),
                      ("nvidia-smi.exe", slower), ("nvidia-smi.exe", other_format),
                      ("nvidia-smi.exe", extra),
                      ("python.exe", OURS), ("nvidia-smi.exe", None), ("nvidia-smi.exe", []),
                      (None, OURS)):
        assert not is_orphan_gpu_reader(name, cmd, FIELDS, parent_started=None, started=100.0)


def test_the_servers_own_reader_matches_what_the_cleanup_looks_for():
    import server
    assert gpu_reader_args(server.GPU_FIELDS)[-2:] == ["-l", "1"]
    assert is_orphan_gpu_reader("nvidia-smi.exe", ["nvidia-smi", *gpu_reader_args(server.GPU_FIELDS)],
                                server.GPU_FIELDS, parent_started=None, started=1.0)
