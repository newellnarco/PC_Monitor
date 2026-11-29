"""Unit tests for ci/check_docs.py: docs-only classification and document checks."""
import os
import subprocess
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
SCRIPT = os.path.join(ROOT, "ci", "check_docs.py")
REQUIRED = ["README.md", "CLAUDE.md", "AGENTS.md", "ledger.md", "docs/DESIGN.md", "LICENSE"]


def sh(repo, *args):
    return subprocess.run(args, cwd=repo, capture_output=True, text=True)


@pytest.fixture
def repo(tmp_path):
    sh(tmp_path, "git", "init", "-q")
    sh(tmp_path, "git", "config", "user.email", "t@example.com")
    sh(tmp_path, "git", "config", "user.name", "t")
    for p in REQUIRED + ["server.py"]:
        os.makedirs(os.path.dirname(tmp_path / p) or tmp_path, exist_ok=True)
        (tmp_path / p).write_text("line one\n", encoding="utf-8")
    sh(tmp_path, "git", "add", "-A")
    sh(tmp_path, "git", "commit", "-qm", "base")
    return tmp_path


def commit(repo, files=None, delete=()):
    for p, data in (files or {}).items():
        os.makedirs(os.path.dirname(repo / p) or repo, exist_ok=True)
        (repo / p).write_bytes(data if isinstance(data, bytes) else data.encode())
    for p in delete:
        os.remove(repo / p)
    sh(repo, "git", "add", "-A")
    sh(repo, "git", "commit", "-qm", "change")


def run(repo, mode):
    r = subprocess.run([sys.executable, SCRIPT, mode, "HEAD~1", "HEAD"], cwd=repo,
                       capture_output=True, text=True)
    return r.returncode, r.stdout


def test_docs_only_change_is_classified_docs(repo):
    commit(repo, {"README.md": "line one\nmore\n", "notes/a.txt": "hi\n"})
    assert run(repo, "classify")[1].strip() == "docs_only=true"


@pytest.mark.parametrize("path", ["server.py", "index.html", ".github/workflows/ci.yml",
                                  "icon.svg", "tool.ps1"])
def test_any_code_file_means_full_suite(repo, path):
    commit(repo, {"README.md": "line one\nmore\n", path: "x\n"})
    assert run(repo, "classify")[1].strip() == "docs_only=false"


def test_clean_docs_pass(repo):
    commit(repo, {"README.md": "line one\nUse `<script>` tags with care.\n"
                                "Plain prose about javascript: links and onload= is fine.\n",
                  "ledger.md": "line one\nnew entry\n", "pic.png": b"\x89PNG\r\n\x1a\n...."})
    assert run(repo, "check")[0] == 0


@pytest.mark.parametrize("files,expect", [
    ({"README.md": "line one\n<script>alert(1)</script>\n"}, "active content"),
    ({"README.md": "[x](javascript:alert(1))\n"}, "active content"),
    ({"README.md": '<a href="javascript:alert(1)">x</a>\n'}, "active content"),
    ({"README.md": '<img src=x onerror="alert(1)">\n'}, "active content"),
    ({"README.md": "a\n<<<<<<< HEAD\nb\n=======\nc\n>>>>>>> x\n"}, "merge-conflict"),
    ({"README.md": b"bad \xff\xfe bytes"}, "UTF-8"),
    ({"README.md": b"nul\x00byte"}, "NUL"),
    ({"pic.png": b"not a png"}, "signature"),
    ({"ledger.md": "rewritten\n"}, "append-only"),
    ({"docs/DESIGN.md": "something else\n"}, "append-only"),
])
def test_bad_docs_fail(repo, files, expect):
    commit(repo, files)
    code, out = run(repo, "check")
    assert code == 1 and expect in out


def test_deleting_required_doc_fails(repo):
    commit(repo, delete=["ledger.md"])
    code, out = run(repo, "check")
    assert code == 1 and "required document" in out
