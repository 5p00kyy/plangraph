"""commit_on_accept commits in the plan's workspace, not repo:."""
import subprocess

from plangraph import service as svc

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


def _git(d, *a):
    return subprocess.run(["git", "-C", str(d), "-c", "user.email=t@example.com", "-c", "user.name=t", *a],
                          capture_output=True, text=True, check=True).stdout.strip()


def test_commits_in_workspace_worktree(tmp_path, monkeypatch):
    vault = tmp_path / "vault"; vault.mkdir(); (vault / ".plangraph-scratch").write_text("")
    repo = tmp_path / "repo"; repo.mkdir()
    subprocess.run(["git", "init", "-q", "-b", "master", str(repo)], check=True)
    (repo / "README").write_text("x\n")
    _git(repo, "add", "-A"); _git(repo, "commit", "-qm", "init")
    ws = tmp_path / "wt"
    _git(repo, "worktree", "add", "-q", "-b", "factory", str(ws))
    (ws / "a.py").write_text("x = 1\n")
    (vault / "P.md").write_text(PLAN.format(repo=repo, ws=ws))
    monkeypatch.setattr(svc, "VAULT", vault)
    monkeypatch.setenv("GIT_AUTHOR_NAME", "t"); monkeypatch.setenv("GIT_AUTHOR_EMAIL", "t@example.com")
    monkeypatch.setenv("GIT_COMMITTER_NAME", "t"); monkeypatch.setenv("GIT_COMMITTER_EMAIL", "t@example.com")
    sha = svc.commit_owned("P.md", "task")
    assert isinstance(sha, str) and sha
    assert _git(ws, "log", "-1", "--format=%s", "factory") == "Task"
    assert _git(repo, "log", "-1", "--format=%s", "master") == "init"


NESTED_PLAN = """---
type: plan
repo: {repo}
workspace: dir:{ws}
commit_on_accept: true
---
# P
Goal.

## Group
code:: src

### Task
accept:: run: true
"""


def _nested_env(tmp_path, monkeypatch):
    vault = tmp_path / "vault"; vault.mkdir(); (vault / ".plangraph-scratch").write_text("")
    repo = tmp_path / "repo"; repo.mkdir()
    subprocess.run(["git", "init", "-q", "-b", "master", str(repo)], check=True)
    (repo / "README").write_text("x\n")
    _git(repo, "add", "-A"); _git(repo, "commit", "-qm", "init")
    ws = tmp_path / "wt"
    _git(repo, "worktree", "add", "-q", "-b", "factory", str(ws))
    (ws / "src").mkdir()
    (ws / "src" / "a.py").write_text("x = 1\n")
    monkeypatch.setattr(svc, "VAULT", vault)
    for k, v in {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.com",
                 "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.com"}.items():
        monkeypatch.setenv(k, v)
    return vault, repo, ws


def test_leaf_inheriting_code_from_parent_lands_a_commit(tmp_path, monkeypatch):
    """A leaf with no `code::` of its own owns its parent's files: it verified, so it must also commit."""
    vault, repo, ws = _nested_env(tmp_path, monkeypatch)
    rel = "P-inherit.md"
    (vault / rel).write_text(NESTED_PLAN.format(repo=repo, ws=ws))
    sha = svc.commit_owned(rel, "task")
    assert isinstance(sha, str) and sha
    assert _git(ws, "log", "-1", "--format=%s", "factory") == "Task"
    assert _git(repo, "log", "-1", "--format=%s", "master") == "init"


def test_verify_names_the_same_files_and_checkout_as_commit(tmp_path, monkeypatch):
    """verify and commit both ask owned_and_checkout: inherited files are owned, in the workspace worktree."""
    from plangraph import verify
    vault, repo, ws = _nested_env(tmp_path, monkeypatch)
    rel = "P-agree.md"
    (vault / rel).write_text(NESTED_PLAN.format(repo=repo, ws=ws))
    files, where = verify.owned_and_checkout(svc.load_plan(vault, rel), "task")
    assert files == ["src", "AGENTS.md"] and where == str(ws)
    rep = verify.run(rel, "task")
    assert rep["ok"] is True
    assert rep["scope"]["owned_changed"] == ["src/a.py"] and rep["scope"]["outside"] == []
    assert isinstance(svc.commit_owned(rel, "task"), str)
