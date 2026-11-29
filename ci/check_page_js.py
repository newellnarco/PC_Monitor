"""Syntax-check every inline <script> block in index.html with `node --check`.

A syntax error anywhere in the page script stops the whole dashboard from
running, which shows up as the page stuck on "connecting...".
"""
import os
import re
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

with open(os.path.join(ROOT, "index.html"), encoding="utf-8") as f:
    html = f.read()

scripts = re.findall(r"<script(?![^>]*\bsrc=)[^>]*>(.*?)</script>", html, re.S | re.I)
if not scripts:
    sys.exit("No inline <script> found in index.html")

failed = False
for i, code in enumerate(scripts, 1):
    with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False, encoding="utf-8") as tmp:
        tmp.write(code)
    try:
        r = subprocess.run(["node", "--check", tmp.name], capture_output=True, text=True)
    finally:
        os.unlink(tmp.name)
    if r.returncode:
        failed = True
        print(f"index.html script #{i} has a syntax error:\n{r.stderr}")
    else:
        print(f"index.html script #{i}: OK ({len(code.splitlines())} lines)")

sys.exit(1 if failed else 0)
