"""Undo reverts on the workspace branch the workers committed to, not in repo:, and falls back cleanly
when there is nothing to revert."""
import subprocess
import uuid

from plangraph import factory, journal, service as svc

PLAN = """---
type: plan
repo: {repo}
workspace: dir:{ws}
commit_on_accept: true
---
# P
Goal.

## Task
code:: a.py
accept:: run: true
"""

PLAN_REPO_ONLY = """---
type: plan
repo: {repo}
commit_on_accept: true
---
# P
Goal.

## Task
code:: a.py
accept:: run: true
"""


def _git(d, *a):
    return subprocess.run(["git", "-C", str(d), "-c", "user.email=t@example.com", "-c", "user.name=t", *a],
                          capture_output=True, text=True, check=True).stdout.strip()


def _env(tmp_path, monkeypatch, workspace=True):
    vault = tmp_path / "vault"; vault.mkdir(); (vault / ".plangraph-scratch").write_text("")
    repo = tmp_path / "repo"; repo.mkdir()
    subprocess.run(["git", "init", "-q", "-b", "master", str(repo)], check=True)
    (repo / "README").write_text("x\n")
    _git(repo, "add", "-A"); _git(repo, "commit", "-qm", "init")
    monkeypatch.setattr(svc, "VAULT", vault)
    for k, v in {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.com",
                 "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.com"}.items():
        monkeypatch.setenv(k, v)
    rel = f"P-{uuid.uuid4().hex[:8]}.md"
    if not workspace:
        (vault / rel).write_text(PLAN_REPO_ONLY.format(repo=repo))
        return vault, repo, repo, rel
    ws = tmp_path / "wt"
    _git(repo, "worktree", "add", "-q", "-b", "factory", str(ws))
    (vault / rel).write_text(PLAN.format(repo=repo, ws=ws))
    return vault, repo, ws, rel


def test_undo_reverts_on_the_workspace_branch(tmp_path, monkeypatch):
    vault, repo, ws, rel = _env(tmp_path, monkeypatch)
    (ws / "a.py").write_text("x = 1\n")
    sha = svc.commit_owned(rel, "task")
    assert isinstance(sha, str) and sha
    journal.emit("factory.landed", rel, "factory", "task", commit=sha)
    u = factory.undo(rel, "task")
    assert u["ok"] and u["commit"] == sha and u["revert"]
    assert not (ws / "a.py").exists()                              # the worker's commit is gone from the worktree
    assert _git(ws, "log", "-1", "--format=%s", "factory").startswith("Revert")
    assert _git(repo, "log", "-1", "--format=%s", "master") == "init"   # repo:, which never had the commit, is untouched
    node = svc.load_plan(vault, rel).nodes["task"]
    assert node.status == "next" and not node.f("card")


def test_undo_reopens_cleanly_when_the_commit_is_not_on_the_branch(tmp_path, monkeypatch):
    vault, _, ws, rel = _env(tmp_path, monkeypatch)
    journal.emit("factory.landed", rel, "factory", "task", commit="deadbeef")
    u = factory.undo(rel, "task")
    assert u["ok"] and u["revert"] is None
    assert "not on this checkout's branch" in u["note"]            # a plain note, not a raw git error
    assert svc.load_plan(vault, rel).nodes["task"].status == "next"


def test_undo_reopens_cleanly_when_the_changes_are_already_gone(tmp_path, monkeypatch):
    vault, _, ws, rel = _env(tmp_path, monkeypatch)
    (ws / "a.py").write_text("x = 1\n")
    sha = svc.commit_owned(rel, "task")
    _git(ws, "revert", "--no-edit", sha)                           # already reverted by hand
    assert not (ws / "a.py").exists()
    journal.emit("factory.landed", rel, "factory", "task", commit=sha)
    u = factory.undo(rel, "task")
    assert u["ok"] and u["revert"] is None and "already gone" in u["note"]
    assert svc.load_plan(vault, rel).nodes["task"].status == "next"


def test_undo_uses_the_repo_when_the_plan_has_no_workspace(tmp_path, monkeypatch):
    vault, repo, _, rel = _env(tmp_path, monkeypatch, workspace=False)
    (repo / "a.py").write_text("x = 1\n")
    sha = svc.commit_owned(rel, "task")
    assert isinstance(sha, str) and sha
    journal.emit("factory.landed", rel, "factory", "task", commit=sha)
    u = factory.undo(rel, "task")
    assert u["ok"] and u["revert"]
    assert not (repo / "a.py").exists()
    assert _git(repo, "log", "-1", "--format=%s", "master").startswith("Revert")


def test_undo_reverts_where_a_worktrees_plan_landed(tmp_path, monkeypatch):
    """`workspace: worktrees:<base>`: the card's commit lands on <base>, so undo reverts there, not in repo:."""
    vault = tmp_path / "vault"; vault.mkdir(); (vault / ".plangraph-scratch").write_text("")
    repo = tmp_path / "repo"; repo.mkdir()
    subprocess.run(["git", "init", "-q", "-b", "master", str(repo)], check=True)
    (repo / "README").write_text("x\n")
    _git(repo, "add", "-A"); _git(repo, "commit", "-qm", "init")
    base = tmp_path / "base"
    _git(repo, "worktree", "add", "-q", "-b", "lane", str(base))
    card = tmp_path / "card"
    _git(base, "worktree", "add", "-q", "-b", "card-task", str(card))
    monkeypatch.setattr(svc, "VAULT", vault)
    for k, v in {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.com",
                 "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.com"}.items():
        monkeypatch.setenv(k, v)
    rel = f"P-{uuid.uuid4().hex[:8]}.md"
    (vault / rel).write_text(f"""---
type: plan
repo: {repo}
workspace: worktrees:lane
commit_on_accept: true
---
# P
Goal.

## Task
code:: a.py
worktree:: {card}
accept:: run: true
""")
    (card / "a.py").write_text("x = 1\n")
    sha = svc.commit_owned(rel, "task")
    assert isinstance(sha, str) and (base / "a.py").exists()
    journal.emit("factory.landed", rel, "factory", "task", commit=sha)
    u = factory.undo(rel, "task")
    assert u["ok"] and u["revert"] and not (base / "a.py").exists()
    assert _git(base, "log", "-1", "--format=%s", "lane").startswith("Revert")
    assert _git(repo, "log", "-1", "--format=%s", "master") == "init"
