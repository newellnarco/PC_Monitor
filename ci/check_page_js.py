"""Check every inline <script> block in index.html.

1. `node --check`: a syntax error stops the whole dashboard, which shows up as
   the page stuck on "connecting...".
2. With --lint, ESLint (ci/eslint.config.mjs): undefined names and similar
   mistakes that parse fine but throw at run time. tick() catches its own
   errors, so some of these never show up as a page error in the browser.
   Needs `npm install --no-save eslint@9 globals@16` in the repo root.
"""
import os
import re
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, "ci", ".build")

with open(os.path.join(ROOT, "index.html"), encoding="utf-8") as f:
    html = f.read()

scripts = re.findall(r"<script(?![^>]*\bsrc=)[^>]*>(.*?)</script>", html, re.S | re.I)
if not scripts:
    sys.exit("No inline <script> found in index.html")

os.makedirs(OUT, exist_ok=True)
failed = False
for i, code in enumerate(scripts, 1):
    # pad with blank lines so reported line numbers match index.html
    line = html[:html.index(code)].count("\n")
    path = os.path.join(OUT, f"page_script_{i}.js")
    with open(path, "w", encoding="utf-8") as f:
        f.write("\n" * line + code)
    checks = [["node", "--check", path]]
    if "--lint" in sys.argv:
        npx = "npx.cmd" if os.name == "nt" else "npx"
        checks.append([npx, "--no-install", "eslint", "--no-warn-ignored",
                       "--config", os.path.join(ROOT, "ci", "eslint.config.mjs"), path])
    for cmd in checks:
        r = subprocess.run(cmd, capture_output=True, text=True, cwd=ROOT)
        name = "eslint" if "eslint" in cmd else "node --check"
        if r.returncode:
            failed = True
            print(f"index.html script #{i} failed {name} (line numbers match index.html):\n"
                  f"{r.stdout}{r.stderr}")
        else:
            print(f"index.html script #{i}: {name} OK")

sys.exit(1 if failed else 0)
