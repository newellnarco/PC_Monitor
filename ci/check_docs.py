"""Classify a change and check documentation files.

    python ci/check_docs.py classify BASE HEAD   -> prints docs_only=true|false
    python ci/check_docs.py check BASE HEAD      -> checks the changed doc files

A change is "docs only" when every changed file is a document (see DOC_EXT /
DOC_NAMES). Anything else, including workflow files, scripts, HTML, SVG and
config, counts as code and gets the full test suite.

The check makes sure documents aren't corrupt or harmful: text decodes as
UTF-8 with no NUL bytes, no merge-conflict markers, no active content
(script tags, javascript: links, iframes), a sane size, binary docs have the
right file signature, required docs still exist, and the append-only records
(ledger.md, docs/DESIGN.md) only gained lines.
"""
import os
import re
import subprocess
import sys

TEXT_EXT = {".md", ".markdown", ".txt", ".rst"}
BINARY_SIG = {".pdf": [b"%PDF-"], ".docx": [b"PK\x03\x04"], ".doc": [b"\xd0\xcf\x11\xe0"],
              ".png": [b"\x89PNG\r\n\x1a\n"], ".jpg": [b"\xff\xd8\xff"],
              ".jpeg": [b"\xff\xd8\xff"], ".gif": [b"GIF87a", b"GIF89a"]}
DOC_EXT = TEXT_EXT | set(BINARY_SIG)
DOC_NAMES = {"LICENSE", "LICENCE", "NOTICE", "AUTHORS"}
REQUIRED = ["README.md", "CLAUDE.md", "AGENTS.md", "ledger.md", "docs/DESIGN.md", "LICENSE",
            "best_practices.md"]
APPEND_ONLY = ["ledger.md", "docs/DESIGN.md", "best_practices.md"]
MAX_TEXT, MAX_BINARY = 1_000_000, 10_000_000
DANGER = re.compile(r"<\s*script\b|<\s*iframe\b|<\s*object\b|<\s*embed\b"
                    r"|\]\(\s*<?\s*javascript\s*:"                  # [x](javascript:...)
                    r"|\b(href|src)\s*=\s*[\"']?\s*javascript\s*:"     # href="javascript:..."
                    r"|^\s*\[[^\]]+\]:\s*<?javascript\s*:"            # [ref]: javascript:...
                    r"|<[a-z][^>]*\son[a-z]+\s*=", re.I | re.M)
CONFLICT = re.compile(r"^(<{7}|={7}|>{7})( |$)", re.M)


def git(*args):
    return subprocess.run(["git", *args], capture_output=True, text=True, check=True).stdout


def changed(base, head):
    out = git("diff", "--name-status", "--no-renames", base, head)
    rows = [line.split("\t") for line in out.splitlines() if line]
    return [(r[0][0], r[-1]) for r in rows]


def is_doc(path):
    name = os.path.basename(path)
    return name in DOC_NAMES or os.path.splitext(name)[1].lower() in DOC_EXT


def check_file(path):
    errors = []
    ext = os.path.splitext(path)[1].lower()
    with open(path, "rb") as f:
        data = f.read()
    if ext in BINARY_SIG:
        if len(data) > MAX_BINARY:
            errors.append(f"larger than {MAX_BINARY // 1_000_000} MB")
        if not any(data.startswith(sig) for sig in BINARY_SIG[ext]):
            errors.append(f"does not look like a {ext} file (bad signature)")
        return errors
    if len(data) > MAX_TEXT:
        errors.append(f"larger than {MAX_TEXT // 1000} KB")
    if b"\x00" in data:
        errors.append("contains NUL bytes (binary or corrupt)")
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError as e:
        return errors + [f"not valid UTF-8: {e}"]
    if m := CONFLICT.search(text):
        errors.append(f"merge-conflict marker on line {text[:m.start()].count(chr(10)) + 1}")
    if ext in (".md", ".markdown"):      # code in backticks is shown, not run
        text = re.sub(r"```.*?```|`[^`\n]*`", lambda m: re.sub(r"[^\n]", " ", m.group()),
                      text, flags=re.S)
    for m in DANGER.finditer(text):
        errors.append(f"active content {m.group(0)!r} on line {text[:m.start()].count(chr(10)) + 1}")
    return errors


def check_append_only(base, path):
    out = git("diff", "--unified=0", base, "--", path)
    removed = [line for line in out.splitlines()
               if line.startswith("-") and not line.startswith("---")]
    return [f"append-only file lost or changed line: {line[1:]!r}" for line in removed[:5]]


def main():
    mode, base, head = sys.argv[1:4]
    files = changed(base, head)
    if mode == "classify":
        docs_only = bool(files) and all(is_doc(p) for _, p in files)
        print(f"docs_only={'true' if docs_only else 'false'}")
        for status, p in files:
            print(f"  {status} {p} -> {'doc' if is_doc(p) else 'code'}", file=sys.stderr)
        return 0
    failed = False
    for status, path in files:
        if not is_doc(path):
            continue
        if status == "D":
            errs = ["required document deleted"] if path in REQUIRED else []
        else:
            errs = check_file(path)
            if path in APPEND_ONLY:
                errs += check_append_only(base, path)
        for e in errs:
            print(f"::error file={path}::{e}")
        print(f"{path}: {'FAIL' if errs else 'ok'}")
        failed |= bool(errs)
    for path in REQUIRED:
        if not os.path.exists(path):
            print(f"::error file={path}::required document is missing")
            failed = True
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
