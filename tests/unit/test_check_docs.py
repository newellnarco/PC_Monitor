"""Unit tests for ci/check_docs.py: docs-only classification and document checks."""
import json
import os
import re
import subprocess
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
SCRIPT = os.path.join(ROOT, "ci", "check_docs.py")
sys.path.insert(0, os.path.join(ROOT, "ci"))
from check_docs import APPEND_ONLY, REQUIRED  # noqa: E402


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
    (tmp_path / ".coderabbit.yaml").write_text(
        'reviews:\n  auto_review:\n    ignore_title_keywords:\n      - "docs:"\n'
        '      - "[skip review]"\n', encoding="utf-8")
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


@pytest.mark.parametrize("path", REQUIRED)
def test_deleting_required_doc_fails(repo, path):
    commit(repo, delete=[path])
    code, out = run(repo, "check")
    assert code == 1 and "required document" in out


def test_reviewer_guidelines_file_is_required_and_append_only():
    assert "best_practices.md" in REQUIRED and "best_practices.md" in APPEND_ONLY


@pytest.mark.parametrize("path", APPEND_ONLY)
def test_rewriting_append_only_doc_fails(repo, path):
    commit(repo, {path: "replaced\n"})
    code, out = run(repo, "check")
    assert code == 1


def test_every_ledger_family_has_a_best_practices_rule():
    """CLAUDE.md rule 13: each ledger family has a rule in the file CodeRabbit reads."""
    import re
    ledger = open(os.path.join(ROOT, "ledger.md"), encoding="utf-8").read()
    rules = open(os.path.join(ROOT, "best_practices.md"), encoding="utf-8").read()
    families = set(re.findall(r"\*\*Family:\*\*\s*`([a-z-]+)`", ledger))
    families |= set(re.findall(r"^\| `([a-z-]+)` \|", ledger, re.M))
    assert families, "no families found in ledger.md"
    missing = sorted(f for f in families if f"### `{f}`" not in rules)
    assert not missing, f"ledger families without a best_practices.md rule: {missing}"


def test_coderabbit_reviews_once_not_on_drafts():
    """CLAUDE.md rule 14: one review per PR, on its first non-draft run."""
    import re
    cfg = open(os.path.join(ROOT, ".coderabbit.yaml"), encoding="utf-8").read()
    assert re.search(r"^\s*drafts:\s*false\b", cfg, re.M)
    assert re.search(r"^\s*auto_incremental_review:\s*false\b", cfg, re.M)
    rules = open(os.path.join(ROOT, "best_practices.md"), encoding="utf-8").read()
    assert "@coderabbitai review" not in rules


def run_title(repo, title):
    r = subprocess.run([sys.executable, SCRIPT, "title", "HEAD~1", "HEAD"], cwd=repo,
                       capture_output=True, text=True, env={**os.environ, "PR_TITLE": title})
    return r.returncode, r.stdout + r.stderr


@pytest.mark.parametrize("title", ["docs: tidy", "docs(ledger): note", "chore(docs): x"])
def test_docs_title_on_code_change_fails(repo, title):
    """Fleet "review bypass" check: a docs title skips CodeRabbit, so it must mean docs only."""
    commit(repo, {"server.py": "print(1)\n"})
    code, out = run_title(repo, title)
    assert code == 1 and "server.py" in out


@pytest.mark.parametrize("title", ["docs: tidy", "fix(server): retry"])
def test_title_ok_when_it_matches_the_change(repo, title):
    commit(repo, {"README.md": "line one\nmore\n"})
    assert run_title(repo, title)[0] == 0
    commit(repo, {"server.py": "print(2)\n"})
    assert run_title(repo, "fix(server): retry")[0] == 0


def test_agent_files_must_match_apart_from_title(repo):
    commit(repo, {"CLAUDE.md": "# CLAUDE.md\nrule\n", "AGENTS.md": "# AGENTS.md\nrule\n"})
    assert run(repo, "check")[0] == 0
    commit(repo, {"AGENTS.md": "# AGENTS.md\nrule\nextra\n"})
    code, out = run(repo, "check")
    assert code == 1 and "differ" in out


def test_ci_actions_pinned_and_no_persisted_token():
    """Fleet CI standard: every action pinned to a commit SHA; checkouts drop the token."""
    import re
    wf = open(os.path.join(ROOT, ".github", "workflows", "ci.yml"), encoding="utf-8").read()
    uses = re.findall(r"uses:\s*(\S+)", wf)
    assert uses
    unpinned = [u for u in uses if not re.fullmatch(r"[\w.-]+/[\w.-]+@[0-9a-f]{40}", u)]
    assert not unpinned, unpinned
    checkouts = wf.count("uses: actions/checkout@")
    assert wf.count("persist-credentials: false") == checkouts


def test_repo_agent_files_match():
    claude = open(os.path.join(ROOT, "CLAUDE.md"), encoding="utf-8").read().split("\n", 1)[1]
    agents = open(os.path.join(ROOT, "AGENTS.md"), encoding="utf-8").read().split("\n", 1)[1]
    assert claude == agents


def _write_coderabbit(repo, words):
    body = "reviews:\n  auto_review:\n    ignore_title_keywords:\n" + "".join(
        f'      - "{w}"\n' for w in words) + "  path_filters:\n    - \"!**/*.md\"\n"
    (repo / ".coderabbit.yaml").write_text(body, encoding="utf-8")


@pytest.mark.parametrize("title", ["fix: update docs: examples", "[skip review] update server",
                                   "WIP server change", "Fix [No Review] thing"])
def test_title_with_configured_skip_keyword_on_code_change_fails(repo, title):
    """Review finding PR #3 r4733567586: match CodeRabbit's own keyword list, containment,
    case-insensitive (ledger PCM-CICHECK-002)."""
    _write_coderabbit(repo, ["docs:", "docs(", "[skip review]", "[no review]", "WIP"])
    commit(repo, {"server.py": "print(3)\n"})
    code, out = run_title(repo, title)
    assert code == 1 and "server.py" in out


def test_skip_keyword_title_ok_on_docs_only_change(repo):
    _write_coderabbit(repo, ["[skip review]"])
    commit(repo, {"server.py": "print(4)\n"})
    commit(repo, {"README.md": "line one\nnew\n"})
    assert run_title(repo, "[skip review] readme")[0] == 0


def test_repo_title_check_reads_the_real_coderabbit_keywords():
    sys.path.insert(0, os.path.join(ROOT, "ci"))
    import check_docs
    cwd = os.getcwd()
    try:
        os.chdir(ROOT)
        words = check_docs.review_skip_keywords()
    finally:
        os.chdir(cwd)
    assert "[skip review]" in words and "docs:" in words


def test_ci_reruns_on_title_edit_and_ready_for_review():
    """Review finding PR #3 r4733567584 (ledger PCM-CICHECK-003). The triggers were parked in
    a comment while CI ran only by hand and are live again since Muther's runner (PCM-CI-002);
    either way the pull_request types must include these, past any comment lines."""
    wf = open(os.path.join(ROOT, ".github", "workflows", "ci.yml"), encoding="utf-8").read()
    m = re.search(r"pull_request:\s*\n(?:\s*#.*\n)*\s*#?\s*types:\s*\[([^\]]*)\]", wf)
    assert m, "pull_request must list its activity types"
    types = {t.strip() for t in m.group(1).split(",")}
    assert {"opened", "synchronize", "reopened", "edited", "ready_for_review"} <= types


def test_ci_never_starts_by_itself_on_github_minutes():
    """Owner rule 16 (2026-11-30): "no longer use github action minutes for CI." Amended the
    same day when Muther's runner arrived (ledger PCM-CI-002, replacing the PCM-CI-001 test
    that allowed only workflow_dispatch): automatic triggers are back, but no job they start
    may run on a GitHub-hosted runner unless vars.HOSTED_OK is 'true' or it was started by
    hand. Every job's if: and runs-on: are evaluated for each automatic event."""
    wf = open(os.path.join(ROOT, ".github", "workflows", "ci.yml"), encoding="utf-8").read()
    assert {"pull_request", "push"} <= ci_triggers(wf), "CI runs on Muther's runner by itself"
    assert "workflow_dispatch" in ci_triggers(wf)
    problems = hosted_minutes_problems(wf)
    assert not problems, problems


def test_ci_fork_prs_never_reach_the_owners_pc():
    """Fleet Actions rule 7: a fork's PR runs only on GitHub-hosted runners."""
    wf = open(os.path.join(ROOT, ".github", "workflows", "ci.yml"), encoding="utf-8").read()
    jobs = ci_jobs(wf)
    for vars_ in VAR_CASES:
        for docs_only in ("true", "false"):
            ctx = gh_context("pull_request", vars_, docs_only, fork=True)
            for name, job in jobs.items():
                if gh_eval(job.get("if", "success()"), ctx):
                    runner = gh_eval(job["runs-on"], ctx)
                    assert "self-hosted" not in runner, (name, vars_, runner)


def test_ci_passed_skips_windows_tests_only_when_they_were_off():
    """"CI passed" accepts a skipped Windows job only under the tests job's own condition,
    and says so plainly in its log (owner rule 16)."""
    wf = open(os.path.join(ROOT, ".github", "workflows", "ci.yml"), encoding="utf-8").read()
    jobs = ci_jobs(wf)
    on = re.search(r"WINDOWS_TESTS_ON: \$\{\{ (.*) \}\}", wf).group(1)
    assert jobs["tests"]["if"] == f"needs.changes.outputs.docs_only != 'true' && ({on})"
    assert ("Windows tests not run automatically: run them locally before release "
            '"\n                     "(owner rule 16)') in wf
    assert jobs["ci-passed"]["if"] == "always()"
    assert set(jobs["ci-passed"]["needs"].strip("[]").replace(" ", "").split(",")) == \
        set(jobs) - {"ci-passed"}


@pytest.mark.parametrize("docs_only, windows_on, results, ok, says_local", [
    ("false", "false", {"lint": "success", "tests": "skipped"}, True, True),
    ("false", "true", {"lint": "success", "tests": "skipped"}, False, False),
    ("false", "true", {"lint": "success", "tests": "success"}, True, False),
    ("false", "false", {"lint": "skipped", "tests": "skipped"}, False, True),
    ("true", "false", {"lint": "skipped", "tests": "skipped"}, True, False),
    ("false", "false", {"lint": "success", "tests": "failure"}, False, False),
])
def test_ci_passed_script(docs_only, windows_on, results, ok, says_local):
    """Runs the "CI passed" step's own Python with each outcome."""
    import textwrap
    wf = open(os.path.join(ROOT, ".github", "workflows", "ci.yml"), encoding="utf-8").read()
    script = textwrap.dedent(re.search(r"python3 - <<'PY'\n(.*?)\n\s*PY\n", wf, re.S).group(1))
    needs = {"changes": "success", "docs": "success", **results}
    env = dict(os.environ, DOCS_ONLY=docs_only, WINDOWS_TESTS_ON=windows_on,
               RESULTS=json.dumps({k: {"result": v} for k, v in needs.items()}))
    r = subprocess.run([sys.executable, "-c", script], env=env, capture_output=True, text=True)
    assert (r.returncode == 0) == ok, r.stdout + r.stderr
    assert ("Windows tests not run automatically: run them locally before release "
            "(owner rule 16)" in r.stdout) == says_local, r.stdout


def test_hosted_minutes_guard_fails_on_the_old_hosted_workflow():
    """Mutation check kept as a test: the ci.yml from before rule 16 (automatic triggers,
    every job on ubuntu-latest / windows-latest) must fail the guard."""
    old = ("on:\n  pull_request:\n  push:\n    branches: [main]\njobs:\n"
           "  changes:\n    runs-on: ubuntu-latest\n"
           "  lint:\n    needs: changes\n    if: needs.changes.outputs.docs_only != 'true'\n"
           "    runs-on: ubuntu-latest\n"
           "  tests:\n    needs: changes\n    if: needs.changes.outputs.docs_only != 'true'\n"
           "    runs-on: windows-latest\n")
    problems = hosted_minutes_problems(old)
    assert {p[0] for p in problems} == {"changes", "lint", "tests"}, problems


LOCAL_LINUX = '["self-hosted","linux","mother"]'
LOCAL_WINDOWS = '["self-hosted","windows","mother"]'
VAR_CASES = [{}, {"RUNNER": LOCAL_LINUX}, {"WINDOWS_RUNNER": LOCAL_WINDOWS},
             {"RUNNER": LOCAL_LINUX, "WINDOWS_RUNNER": LOCAL_WINDOWS}]


def ci_jobs(wf):
    """{job: {key: value}} for the single-line keys (if, runs-on, needs) of each job."""
    jobs, cur, in_jobs = {}, None, False
    for line in wf.splitlines():
        if re.match(r"^jobs:\s*$", line):
            in_jobs = True
            continue
        if not in_jobs or not line.strip() or line.lstrip().startswith("#"):
            continue
        if not line[0].isspace():
            break
        m = re.match(r"^  ([\w-]+):\s*$", line)
        if m:
            cur = jobs.setdefault(m.group(1), {})
            continue
        m = re.match(r"^    (if|runs-on|needs):\s*(.*)$", line)
        if m and cur is not None:
            cur[m.group(1)] = m.group(2).strip()
    return jobs


class _Ctx(dict):
    """A GitHub context: a missing key reads as '' (how GitHub reads an unset variable)."""
    def __getattr__(self, name):
        return self.get(name, "")


def gh_context(event, vars_, docs_only, fork=False):
    repo = "newellnarco/PC_Monitor"
    ev = _Ctx()
    if event == "pull_request":
        head = "someone/PC_Monitor" if fork else repo
        ev = _Ctx(pull_request=_Ctx(head=_Ctx(repo=_Ctx(full_name=head))))
    return {"github": _Ctx(event_name=event, repository=repo, event=ev),
            "vars": _Ctx(vars_),
            "needs": _Ctx(changes=_Ctx(outputs=_Ctx(docs_only=docs_only))),
            "fromJSON": json.loads, "always": lambda: True, "success": lambda: True}


def gh_eval(expr, ctx):
    """Evaluate the subset of GitHub's expression language ci.yml uses. && and || return an
    operand like Python's and/or, and bind in the same order; '' is falsy in both. A ! (not)
    binds differently in Python, so it is refused rather than mistranslated."""
    expr = expr.strip()
    if expr.startswith("${{"):
        assert expr.endswith("}}"), expr
        expr = expr[3:-2]
    elif not re.search(r"[\w)]\s*(==|!=|&&|\|\|)|\(", expr):
        return expr                                    # a plain label such as ubuntu-latest
    code = re.sub(r"'[^']*'", lambda m: m.group(0).replace("&", "\0a").replace("|", "\0o"), expr)
    assert not re.search(r"!(?!=)", code), "extend gh_eval for '!': " + expr
    code = code.replace("&&", " and ").replace("||", " or ")
    code = code.replace("\0a", "&").replace("\0o", "|")
    return eval(code, {"__builtins__": {}}, ctx)       # test-only, on our own workflow file


def hosted_minutes_problems(wf):
    """(job, event, vars, docs_only, runner) for every job an automatic event would run on a
    GitHub-hosted runner without HOSTED_OK (same-repo PRs and pushes; forks are rule 7's)."""
    problems = []
    for name, job in ci_jobs(wf).items():
        for event in ("pull_request", "push"):
            for vars_ in VAR_CASES:
                for docs_only in ("true", "false"):
                    ctx = gh_context(event, vars_, docs_only)
                    if not gh_eval(job.get("if", "success()"), ctx):
                        continue
                    runner = gh_eval(job["runs-on"], ctx)
                    if isinstance(runner, str) or "self-hosted" not in runner:
                        problems.append((name, event, vars_, docs_only, runner))
    return problems


def test_hosted_ok_or_a_manual_start_may_use_github_runners():
    """The other side of the rule: HOSTED_OK and a manual start still reach GitHub-hosted
    runners (Muther's budget switch and the owner's own start)."""
    wf = open(os.path.join(ROOT, ".github", "workflows", "ci.yml"), encoding="utf-8").read()
    jobs = ci_jobs(wf)
    hosted = gh_context("push", {"HOSTED_OK": "true"}, "false")
    manual = gh_context("workflow_dispatch", {}, "false")
    assert gh_eval(jobs["lint"]["runs-on"], hosted) == "ubuntu-latest"
    assert gh_eval(jobs["tests"]["if"], hosted) and gh_eval(jobs["tests"]["if"], manual)
    assert gh_eval(jobs["tests"]["runs-on"], manual) == "windows-latest"
    assert gh_eval(jobs["lint"]["runs-on"], manual) == ["self-hosted", "linux", "mother"]
    auto = gh_context("pull_request", {}, "false")
    assert not gh_eval(jobs["tests"]["if"], auto)       # skipped, never hosted by itself
    assert gh_eval(jobs["lint"]["if"], auto)
    docs = gh_context("pull_request", {}, "true")
    assert not gh_eval(jobs["lint"]["if"], docs) and not gh_eval(jobs["tests"]["if"], docs)


def ci_triggers(wf):
    """Event names under the top-level on: key. Comments and blank lines, indented or not,
    don't end the block; only the next top-level key does (review PR #16 r4743857589)."""
    import re
    lines = wf.splitlines()
    start = next(i for i, line in enumerate(lines) if re.match(r"^on:\s*(#.*)?$", line))
    found = set()
    for line in lines[start + 1:]:
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        if not line[0].isspace():
            break
        if re.match(r"^  \S", line):
            found.add(line.strip().split(":")[0])
    return found


@pytest.mark.parametrize("block, want", [
    ("on:\n  workflow_dispatch:\njobs:\n", {"workflow_dispatch"}),
    ("on:\n  workflow_dispatch:\n# Automatic events\n  push:\n    branches: [main]\njobs:\n",
     {"workflow_dispatch", "push"}),
    ("on:\n  workflow_dispatch:\n\n  # pull_request:\n  pull_request:\njobs:\n",
     {"workflow_dispatch", "pull_request"}),
])
def test_trigger_reader_sees_past_comments(block, want):
    assert ci_triggers(block) == want


def test_title_check_fails_closed_without_coderabbit_config(repo):
    """Review follow-up PR #3 r4733578125: an unreadable config must not pass (PCM-CICHECK-004)."""
    commit(repo, {"server.py": "print(5)\n"}, delete=[".coderabbit.yaml"])
    code, out = run_title(repo, "fix(server): retry")
    assert code == 1 and ".coderabbit.yaml" in out
