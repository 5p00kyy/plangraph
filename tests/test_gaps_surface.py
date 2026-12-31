"""The gaps surface (plan 575418f6, node gaps-surface): `plangraph gaps <plan>`, the bounded Gaps
block at the top of plan_check, and soft (code-edge) clashes under plan_next's 'Code clashes'.

A past audit: a plan's check showed 29 of 99 lines and the owner still could not see what
the plan does not cover. The Gaps block must lead plan_check — adversarially, plan_check on a
fixture with 100 live-collisions still starts with 'Gaps:' — and plan_next must show the
code-edge clashes with the coupled file pair. The gap engine itself (plangraph/gaps.py) is
covered by tests/test_gaps.py; this file tests the surfaces built on it.
"""
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest


def _purge_foreign_site_packages() -> None:
    # The gate's accept line can run under a PYTHONPATH that leaks another Python version's
    # site-packages; foreign-version packages would shadow the venv's on sys.path and
    # `from plangraph import mcp_server` dies with an ABI ImportError (same guard as
    # test_mcp_budget.py).
    own = f"python{sys.version_info[0]}.{sys.version_info[1]}"
    for entry in list(sys.path):
        if "site-packages" not in entry:
            continue
        m = re.search(r"python\d+\.\d+", entry)
        if m and m.group(0) != own:
            sys.path.remove(entry)


_purge_foreign_site_packages()

FIX = Path(__file__).parent / "fixtures" / "vault"
DEMO = "Projects/Demo/Plan.md"

from plangraph import cli  # noqa: E402
from plangraph import journal  # noqa: E402
from plangraph import mcp_server as m  # noqa: E402
from plangraph import overlays as ov  # noqa: E402
from plangraph import service as svc  # noqa: E402


LEAF = """
## {title}

id:: {nid}
status:: {status}
code:: {code}
accept:: run: true
"""

PLAN = """---
type: plan
repo: {repo}
---

# {title}

{leaves}
"""


def _git(repo: Path, *a: str):
    subprocess.run(["git", *a], cwd=repo, check=True, capture_output=True,
                   env={"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t",
                        "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t",
                        "PATH": "/usr/bin:/bin"})


def _write(p: Path, s: str):
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(s)


@pytest.fixture()
def env(tmp_path, monkeypatch):
    d = tmp_path / "vault"
    shutil.copytree(FIX, d)
    monkeypatch.setenv("PLANGRAPH_JOURNAL_DIR", str(tmp_path / "journal"))
    monkeypatch.setattr(svc, "VAULT", d)
    journal.last_error = None
    return d


def _fixture(tmp_path, monkeypatch, title: str, files: list[str],
             edges: list[tuple[str, str]], leaves: list[str]) -> str:
    """A plan in the env vault pointing at a real git repo with a cached code graph.
    Returns the plan's vault-relative path."""
    repo = tmp_path / "repo"
    repo.mkdir()
    for f in files:
        _write(repo / f, "x = 1\n")
    _git(repo, "init", "-q")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "init")
    _write(tmp_path / "vault" / "Projects" / "Gap" / "Plan.md",
           PLAN.format(repo=repo, title=title, leaves="\n".join(leaves)))
    graph = {"nodes": [{"id": f, "source_file": f} for f in files],  # CodeGraph keys files on source_file
             "edges": [{"source": a, "target": b, "relation": "imports"} for a, b in edges]}
    gp = tmp_path / "cache" / ov.cache_key(str(repo)) / "graphify-out" / "graph.json"
    gp.parent.mkdir(parents=True)
    gp.write_text(json.dumps(graph))
    monkeypatch.setattr(ov, "GRAPHIFY_CACHE", tmp_path / "cache")
    return "Projects/Gap/Plan.md"


def _collision_fixture(tmp_path, monkeypatch, n_pairs: int = 100) -> str:
    """n_pairs open task pairs sharing one file each: exactly n_pairs hard clashes, so
    n_pairs live-collision checks; plus 5 loose files no task ever touches."""
    files = [f"src/f{i}.py" for i in range(n_pairs)] + [f"src/loose{i}.py" for i in range(1, 6)]
    leaves = []
    for i in range(n_pairs):
        for suf in ("a", "b"):
            leaves.append(LEAF.format(title=f"Task {i}{suf}", nid=f"t{i}{suf}",
                                      status="active", code=f"src/f{i}.py"))
    return _fixture(tmp_path, monkeypatch, "Collision plan", files, [], leaves)


def test_plan_check_starts_with_gaps_ahead_of_the_cap(env, tmp_path, monkeypatch):
    """Adversarial (brief): plan_check on a fixture with 100 live-collisions still starts with
    'Gaps:' — the block leads the answer, ahead of the line cap, and the answer still meets the
    result contract (under budget, item id, fetch pointer)."""
    p = _collision_fixture(tmp_path, monkeypatch)
    out = m.plan_check_tool(p)
    assert out.startswith("Gaps:")
    # the Gaps block leads: it ends before the first check line and stays a handful of lines
    first_check = out.find("[error]")
    assert 0 < first_check
    assert out[:first_check].count("\n") < 10
    # the report's counts, with the fetch pointer naming the plan (the item id of this answer)
    assert "5 uncovered, 5 never anchored, 105 untested, 0 unresolved anchors" in out
    assert f"plangraph gaps {p}" in out
    # the block is bounded per category: top 3 files and a more-count
    assert "src/loose1.py, src/loose2.py, src/loose3.py (+2 more)" in out
    # the fixture really has 100 live-collisions (unbounded form: every one of them)
    full = m.plan_check(p)
    assert full.count("Being built at the same time as") == 100
    # and the MCP answer still fits the result budget with its fetch pointer
    assert len(out) < m.RESULT_BUDGET
    assert " more checks: plan(node)" in out
    assert m.result_violations(out) == []


def test_cli_gaps_reports_the_full_uncovered_list(env, tmp_path, monkeypatch, capsys):
    p = _fixture(tmp_path, monkeypatch, "Gap plan",
                 ["src/owned.py", "src/loose1.py", "src/loose2.py"], [],
                 [LEAF.format(title="Own it", nid="t1", status="next", code="src/owned.py")])
    code = cli.main(["gaps", p])
    out = capsys.readouterr().out
    assert code == 0
    # the full report: every uncovered file listed, not just the bounded top of the Gaps block
    assert "uncovered (2):" in out
    assert "- src/loose1.py" in out and "- src/loose2.py" in out
    assert "never anchored (2):" in out
    assert "untested (3):" in out
    assert "- src/owned.py" in out
    # the same report through the service function
    r = m.plan_gaps(p)
    assert "Gap plan" in r
    assert r.count("- src/loose") == 6  # loose1/loose2 in three categories


def test_gaps_without_a_code_graph_says_so(env, tmp_path, monkeypatch, capsys):
    # no repo: at all: the fixture Demo plan
    assert m.plan_gaps(DEMO).startswith("No code graph:")
    assert "has no repo: set" in m.plan_gaps(DEMO)
    assert "Set repo: in the plan's frontmatter" in m.plan_gaps(DEMO)
    assert "repo::" not in m.plan_gaps(DEMO)
    out = m.plan_check_tool(DEMO)
    assert not out.startswith("Gaps:")  # nothing to compare against: the checks (if any) stand alone
    assert cli.main(["gaps", DEMO]) == 0
    assert capsys.readouterr().out.startswith("No code graph:")
    # repo: set but no graph built yet: the refresh pointer, and plan_check keeps working.
    # The repo must exist: a missing local repo: is its own `repo-missing` warning (repo-elsewhere).
    repo = tmp_path / "nograph-repo"
    repo.mkdir()
    _write(tmp_path / "vault" / "Projects" / "NoGraph" / "Plan.md",
           PLAN.format(repo=repo, title="No graph",
                       leaves=LEAF.format(title="Task", nid="t", status="next", code="src/a.py")))
    p = "Projects/NoGraph/Plan.md"
    assert m.plan_gaps(p) == f"No code graph built for {repo}: plangraph refresh {p}"
    # an open (next) task naming a file absent from the repo: missing-anchor-open surfaces it
    out = "\n".join(ln for ln in m.plan_check_tool(p).splitlines() if "no `test:` line" not in ln)
    assert out.startswith(f"[warn] Task [t]: names src/a.py, which is neither in {repo} nor listed under new::")


def test_gaps_repo_double_colon_in_frontmatter_is_wrong_not_mangled(env, tmp_path):
    # `repo::` in the frontmatter is the per-task form, not the plan key: gaps must
    # say it is wrong and show the path clean, not print "No code graph built for : ...".
    _write(tmp_path / "vault" / "Projects" / "WrongForm" / "Plan.md",
           "---\ntype: plan\nrepo:: ~/src/hello\n---\n\n# Wrong form\n\n"
           "## Task\nid:: t\nstatus:: next\ncode:: src/a.py\n")
    p = "Projects/WrongForm/Plan.md"
    out = m.plan_gaps(p)
    assert "repo::" in out and "wrong" in out
    assert "Set repo: ~/src/hello in the plan's frontmatter" in out
    assert "built for : ~/src/hello" not in out
    assert "repo:: ~/src/hello" not in out
    assert "No code graph built for" not in out
    assert f"plangraph refresh {p}" in out


def test_gaps_frontmatter_triple_colon_repo_is_not_mangled(env, tmp_path):
    # Regression: `repo:::` (and more colons) must not leak a stray colon
    # into the suggested `Set repo:` line, same fault as `repo::` one colon
    # further on. The path shown must be copyable as written.
    for i, line in enumerate(["repo::: ~/src/hello", "repo:::: ~/src/hello",
                              "repo:::::~/src/hello"]):
        _write(tmp_path / "vault" / "Projects" / f"Triple{i}" / "Plan.md",
               f"---\ntype: plan\n{line}\n---\n\n# Triple {i}\n\n"
               "## Task\nid:: t\nstatus:: next\ncode:: src/a.py\n")
        p = f"Projects/Triple{i}/Plan.md"
        out = m.plan_gaps(p)
        assert "wrong" in out
        assert "Set repo: ~/src/hello in the plan's frontmatter" in out, out
        assert "Set repo: :" not in out
        assert "Set repo: ::" not in out
        assert f"plangraph refresh {p}" in out


def test_gaps_frontmatter_without_space_after_colon_still_parses(env, tmp_path):
    # Regression: rejecting `repo::` must not drop `key:value` lines. A plan
    # written `type:plan` / `repo:~/x` (no space) was read before the fix and
    # must still be read now, with the path shown clean.
    from plangraph.model import split_frontmatter
    meta, _ = split_frontmatter("---\ntype:plan\nrepo:~/src/hello\n---\n")
    assert meta == {"type": "plan", "repo": "~/src/hello"}
    _write(tmp_path / "vault" / "Projects" / "NoSpace" / "Plan.md",
           "---\ntype:plan\nrepo:~/src/hello\n---\n\n# NoSpace\n\n"
           "## Task\nid:: t\nstatus:: next\ncode:: src/a.py\n")
    p = "Projects/NoSpace/Plan.md"
    assert m.plan_gaps(p) == f"No code graph built for ~/src/hello: plangraph refresh {p}"


def test_gaps_unterminated_frontmatter_body_repo_double_colon_is_no_repo(env, tmp_path):
    # No closing ---: there is no frontmatter to flag, so a body task's
    # repo:: must not be reported as "in the plan's frontmatter". The plan
    # has no repo at all, so the no-repo message shows instead.
    assert m._frontmatter_repo_double_colon(
        "---\ntype: plan\n\n# Unterminated\n\n"
        "## Task\nid:: t\nrepo:: ~/body-task\nstatus:: next\ncode:: src/a.py\n") is None
    assert m._frontmatter_repo_double_colon(
        "---\ntype: plan\nrepo:: ~/src/hello\n") is None
    assert m._frontmatter_repo_double_colon("---\ntype: plan\nrepo:: ~/src/hello\n---\n") == "~/src/hello"
    _write(tmp_path / "vault" / "Projects" / "Unterminated" / "Plan.md",
           "---\ntype: plan\n\n# Unterminated\n\n"
           "## Task\nid:: t\nrepo:: ~/body-task\nstatus:: next\ncode:: src/a.py\n")
    p = "Projects/Unterminated/Plan.md"
    out = m.plan_gaps(p)
    assert "has no repo: set" in out, out
    assert "Set repo: in the plan's frontmatter" in out
    assert "repo::" not in out
    assert "~/body-task" not in out
    assert f"plangraph refresh {p}" in out


def test_per_task_repo_double_colon_stays_valid(env, tmp_path):
    from plangraph.model import effective_repo, load_plan
    other = tmp_path / "other-repo"
    other.mkdir()
    _write(tmp_path / "vault" / "Projects" / "Lane" / "Plan.md",
           f"---\ntype: plan\nrepo: {tmp_path / 'main-repo'}\n---\n\n# Lane\n\n"
           f"## Task\nid:: t\nrepo:: {other}\nstatus:: next\ncode:: src/a.py\n")
    plan = load_plan(env, "Projects/Lane/Plan.md")
    assert effective_repo(plan, "t") == str(other)
    assert plan.meta["repo"] == str(tmp_path / "main-repo")


def test_plan_next_lists_soft_code_edge_clashes_with_the_coupledd_files(env, tmp_path, monkeypatch):
    """plan_next lists soft (code-edge) clashes under 'Code clashes' with the coupled file pair —
    and still shows the hard clashes alongside."""
    files = ["src/a.py", "src/b.py", "src/c.py", "src/x.py"]
    leaves = [LEAF.format(title="A", nid="ta", status="next", code="src/a.py"),
              LEAF.format(title="B", nid="tb", status="next", code="src/b.py"),
              LEAF.format(title="C", nid="tc", status="next", code="src/c.py"),
              LEAF.format(title="H1", nid="th1", status="active", code="src/x.py"),
              LEAF.format(title="H2", nid="th2", status="active", code="src/x.py")]
    p = _fixture(tmp_path, monkeypatch, "Clash plan", files, [("src/a.py", "src/b.py")], leaves)
    out = m.plan_next(p)
    assert "Code clashes (1 hard, 1 soft):" in out
    # the soft line names both coupled files of the code edge
    assert "- A [ta] x B [tb] (soft, code edge): src/a.py, src/b.py" in out
    assert "- H1 [th1] x H2 [th2] (hard): src/x.py" in out
    # the untouched pair never shows up
    assert "C [tc]" not in out.split("Code clashes")[1]
    # and plan_check for this plan still leads with the (untested) Gaps block
    assert m.plan_check_tool(p).startswith("Gaps:")


def test_plan_next_clash_labels_stay_right_on_hard_only(env, tmp_path, monkeypatch):
    """A plan with only hard clashes keeps the old label and line shape (no soft section)."""
    files = ["src/x.py"]
    leaves = [LEAF.format(title="H1", nid="th1", status="active", code="src/x.py"),
              LEAF.format(title="H2", nid="th2", status="next", code="src/x.py")]
    p = _fixture(tmp_path, monkeypatch, "Hard only", files, [], leaves)
    out = m.plan_next(p)
    assert "Code clashes (1, never in the same round):" in out
    assert "(soft" not in out
