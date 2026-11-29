"""Unit test: debug.log rotation (CodeRabbit PR #2). On Windows an open log file cannot be
renamed, so rotate_log() must close this process's own handler first and run after earlier
copies have exited."""
import logging
import os


def test_rotate_closes_own_handler_and_renames(app_module, tmp_path):
    path = str(tmp_path / "debug.log")
    root = logging.getLogger()
    held = logging.FileHandler(path, encoding="utf-8")       # this process has the log open
    root.addHandler(held)
    try:
        logging.getLogger("t").warning("x" * 100)
        assert app_module.rotate_log(path, limit=10) is True
        assert os.path.exists(path + ".1")
        mine = [h for h in root.handlers if isinstance(h, logging.FileHandler)
                and os.path.abspath(h.baseFilename) == os.path.abspath(path)]
        assert len(mine) == 1 and mine[0] is not held       # reopened on a fresh file
        logging.getLogger("t").warning("after")
        mine[0].flush()
        assert "after" in open(path, encoding="utf-8").read()
    finally:
        for h in list(root.handlers):
            if isinstance(h, logging.FileHandler) and h.baseFilename.startswith(str(tmp_path)):
                root.removeHandler(h)
                h.close()


def test_small_log_is_left_alone(app_module, tmp_path):
    path = tmp_path / "debug.log"
    path.write_text("small", encoding="utf-8")
    assert app_module.rotate_log(str(path), limit=1000) is False
    assert not os.path.exists(str(path) + ".1")
