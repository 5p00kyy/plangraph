"""Fresh branch reads as merged (a branch behind its base).

A branch created from main a minute ago, with no commits of its own, is an ancestor of
main, so `merge-base --is-ancestor` reported it as merged and `check` flagged the
just-started node with "Branch merged but task not done". Merged means the branch has
commits of its own that main now contains: fresh reads level, work-in-progress reads
ahead, and only once main has absorbed the branch's own commits does it read merged.
"""
import subprocess
from pathlib import Path

import pytest

from plangraph import overlays as ov


def git(cwd, *args):
    r = subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=True)
    assert r.returncode == 0, f"git {' '.join(args)}: {r.stderr}"
    return r.stdout.strip()


def make_repo(path: Path) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    git(path, "init", "-q", "-b", "main")
    git(path, "config", "user.email", "tester@example.com")
    git(path, "config", "user.name", "Tester")
    (path / "app.py").write_text("x = 1\n")
    git(path, "add", "-A")
    git(path, "commit", "-q", "-m", "one")
    return path


def commit_fresh(repo: Path) -> None:
    """Put one commit of the branch's own on `fresh`."""
    git(repo, "checkout", "-q", "fresh")
    (repo / "app.py").write_text("x = 2\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "fresh work")
    git(repo, "checkout", "-q", "main")


@pytest.fixture
def repo(tmp_path):
    r = make_repo(tmp_path / "repo")
    git(r, "branch", "fresh")
    return r


def test_missing_branch_reports_not_created(repo):
    assert ov.git_branch_state(str(repo), "nope", "main") == {"branch": "nope", "exists": False}


def test_fresh_branch_reads_level_not_merged(repo):
    st = ov.git_branch_state(str(repo), "fresh", "main")
    assert st["exists"] is True
    assert st["ahead"] == 0 and st["behind"] == 0
    assert st["merged"] is False


def test_work_in_progress_reads_ahead_not_merged(repo):
    commit_fresh(repo)
    st = ov.git_branch_state(str(repo), "fresh", "main")
    assert st["ahead"] == 1 and st["behind"] == 0
    assert st["merged"] is False


def test_branch_with_own_commits_now_in_main_reads_merged(repo):
    commit_fresh(repo)
    git(repo, "merge", "-q", "fresh")  # main now contains the branch's commit
    st = ov.git_branch_state(str(repo), "fresh", "main")
    assert st["ahead"] == 0
    assert st["merged"] is True


def test_main_itself_is_not_merged(repo):
    st = ov.git_branch_state(str(repo), "main", "main")
    assert st["exists"] is True and st["merged"] is False


def test_reflog_gone_without_proof_reads_not_merged(tmp_path):
    """With the branch reflog expired (gc'd, disabled, or a clone), nothing proves
    the branch made commits — not even a fast-forward landing leaves a trace — so
    it reads not-merged. Quiet beats a false drift flag."""
    r = make_repo(tmp_path / "repo")
    git(r, "branch", "fresh")
    git(r, "reflog", "expire", "--expire=now", "fresh")
    assert ov.git_branch_state(str(r), "fresh", "main")["merged"] is False

    r2 = make_repo(tmp_path / "repo-ff")
    git(r2, "branch", "fresh")
    commit_fresh(r2)
    git(r2, "merge", "-q", "fresh")  # fast-forward: tip identical to main's
    git(r2, "reflog", "expire", "--expire=now", "fresh")
    assert ov.git_branch_state(str(r2), "fresh", "main")["merged"] is False


def test_reflog_gone_non_ff_merge_reads_merged(tmp_path):
    """A non-ff merge survives a wiped reflog: the merge commit on main keeps the
    branch tip as a parent, which proves the branch made commits of its own and
    main now contains them."""
    r = make_repo(tmp_path / "repo")
    git(r, "branch", "fresh")
    git(r, "checkout", "-q", "fresh")
    (r / "fresh.txt").write_text("fresh work\n")
    git(r, "add", "-A")
    git(r, "commit", "-q", "-m", "fresh work")
    git(r, "checkout", "-q", "main")
    (r / "main.txt").write_text("main moves\n")
    git(r, "add", "-A")
    git(r, "commit", "-q", "-m", "main moves on")
    git(r, "merge", "-q", "--no-ff", "-m", "merge fresh", "fresh")
    git(r, "reflog", "expire", "--expire=now", "fresh")
    st = ov.git_branch_state(str(r), "fresh", "main")
    assert st["ahead"] == 0 and st["behind"] == 2  # main's commit + the merge commit
    assert st["merged"] is True


def test_commit_then_reset_to_main_reads_not_merged(repo):
    """A commit the branch made and then threw away does not count: only reflog
    commits still reachable from the branch tip do. Without this, the discarded
    commit read as "merged" even though main contains none of the branch's
    commits — the "Branch merged but task not done" false positive, reached via
    a reset back to main."""
    git(repo, "checkout", "-q", "fresh")
    (repo / "app.py").write_text("x = 2\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "fresh work")
    git(repo, "checkout", "-q", "main")
    git(repo, "branch", "-f", "fresh", "main")
    st = ov.git_branch_state(str(repo), "fresh", "main")
    assert st["ahead"] == 0 and st["behind"] == 0
    assert st["merged"] is False


def test_am_commit_counts_as_own_commit(tmp_path):
    """`git am` lands a commit with an "am:" reflog entry, not "commit:" — it is
    still a commit of the branch's own, so an ff-landed branch built that way
    reads merged."""
    r = make_repo(tmp_path / "repo")
    git(r, "branch", "fresh")
    git(r, "checkout", "-q", "--detach")
    (r / "fresh.txt").write_text("fresh work\n")
    git(r, "add", "-A")
    git(r, "commit", "-q", "-m", "fresh work")
    git(r, "format-patch", "-q", "-1", "-o", str(r / "patches"))
    git(r, "checkout", "-q", "fresh")
    git(r, "am", "-q", str(r / "patches" / "0001-fresh-work.patch"))
    git(r, "checkout", "-q", "main")
    git(r, "merge", "-q", "fresh")  # fast-forward: tip identical to main's
    st = ov.git_branch_state(str(r), "fresh", "main")
    assert st["ahead"] == 0
    assert st["merged"] is True


# ------------------------------------------------------- the symptom ----
PLAN = """---
type: plan
project: Fresh
repo: {repo}
---
# Fresh plan
A branch made from main a minute ago must not read as merged.

## Work
status:: active
branch:: fresh
"""


@pytest.fixture()
def env(tmp_path, monkeypatch):
    vault = tmp_path / "vault"
    vault.mkdir(parents=True)
    (vault / ".plangraph-scratch").write_text("")
    r = make_repo(tmp_path / "repos" / "app")
    git(r, "branch", "fresh")
    (vault / "Plan.md").write_text(PLAN.format(repo=r))
    monkeypatch.setenv("PLANGRAPH_JOURNAL_DIR", str(tmp_path / "journal"))
    monkeypatch.setattr(ov, "GRAPHIFY_CACHE", tmp_path / "graphify-cache")
    ov._load_graph.cache_clear()
    from plangraph import service
    monkeypatch.setattr(service, "VAULT", vault)
    yield service, r
    ov._load_graph.cache_clear()


def _work_node(view) -> dict:
    return next(d for d in view["nodes"] if d["id"] == "work")


def test_fresh_branch_node_gets_no_merged_drift(env):
    svc, repo = env
    node = _work_node(svc.view("Plan.md", overlays=True))
    assert node["live"]["git"]["merged"] is False
    assert node["live"].get("drift") is None


def test_merged_branch_node_flags_drift(env):
    svc, repo = env
    commit_fresh(repo)
    git(repo, "merge", "-q", "fresh")
    node = _work_node(svc.view("Plan.md", overlays=True))
    assert node["live"]["git"]["merged"] is True
    assert "Branch merged but task not done" in node["live"]["drift"]
