"""Landing lands on the base branch of `workspace: worktrees:<base>`, wherever it lives.

Dispatch forks each card's worktree off the base branch, so the card's work belongs to the
base — not to whatever branch the `repo:` checkout happens to have checked out. Landing
therefore merges into the base branch: in the worktree that has the base checked out
(refused when that worktree has uncommitted changes), or in place with a fast-forward
(`git fetch . <card>:<base>`) when the base is not checked out anywhere. When the base is
the branch the repo: checkout itself has out, landing behaves as before. On conflict the
merge is aborted and the card worktree is kept.
"""
import subprocess
from pathlib import Path

import pytest

from plangraph import service

P = "Projects/Demo/Plan.md"

PLAN = """---
type: plan
repo: {repo}
workspace: worktrees:{base}
commit_on_accept: true
---
# Demo

## Mine
id:: mine
code:: a.py
worktree:: {wt}
accept:: run: true
"""


def _git(d, *a, check=True):
    r = subprocess.run(["git", "-C", str(d), "-c", "user.email=t@t", "-c", "user.name=t", *a],
                       capture_output=True, text=True)
    assert not check or r.returncode == 0, (a, r.stderr)
    return r.stdout.strip()


def _gitq(d, *a):
    return subprocess.run(["git", "-C", str(d), *a], capture_output=True, text=True)


@pytest.fixture()
def env(tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "master")
    (repo / "a.py").write_text("A = 1\n")
    (repo / "b.py").write_text("B = 1\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "init")
    for k in ("GIT_AUTHOR_NAME", "GIT_COMMITTER_NAME"):
        monkeypatch.setenv(k, "t")
    for k in ("GIT_AUTHOR_EMAIL", "GIT_COMMITTER_EMAIL"):
        monkeypatch.setenv(k, "t@t")
    # the base branch lives in its own worktree, a commit ahead of master
    factory = tmp_path / "factory"
    _git(repo, "worktree", "add", "-q", "-b", "factory", factory)
    (factory / "c.txt").write_text("factory\n")
    _git(factory, "add", "-A")
    _git(factory, "commit", "-qm", "factory tip")

    def card(base, name=None):
        name = name or base
        wt = tmp_path / f"wt-{name}"
        _git(repo, "worktree", "add", "-q", "-b", f"plangraph/test/{name}", wt, base)
        return wt

    vault = tmp_path / "vault"
    (vault / "Projects" / "Demo").mkdir(parents=True)
    monkeypatch.setenv("PLANGRAPH_JOURNAL_DIR", str(tmp_path / "j"))
    monkeypatch.setattr(service, "VAULT", vault)
    return type("E", (), {"tmp": tmp_path, "repo": repo, "factory": factory,
                          "card": staticmethod(card), "service": service, "vault": vault})()


def _write_plan(env, base="factory", wt=None):
    (env.vault / "Projects" / "Demo" / "Plan.md").write_text(
        PLAN.format(repo=env.repo, base=base, wt=wt or env.card("factory")))


def test_lands_on_base_checked_out_elsewhere(env):
    wt = env.card("factory")
    _write_plan(env, wt=wt)
    Path(wt, "a.py").write_text("A = 2\n")
    assert isinstance(env.service.commit_owned(P, "mine"), str)
    assert _git(env.repo, "log", "-1", "--format=%s", "factory") == "Mine"      # landed on base
    assert _git(env.repo, "log", "-1", "--format=%s", "master") == "init"       # master untouched
    assert _git(env.repo, "rev-parse", "--abbrev-ref", "HEAD") == "master"
    assert (env.factory / "a.py").read_text() == "A = 2\n"                      # the base worktree has it
    assert _git(env.factory, "status", "--porcelain") == ""
    assert not Path(wt).exists()                                                # card worktree cleaned up
    assert _gitq(env.repo, "rev-parse", "--verify", "-q", "plangraph/test/factory").returncode != 0


def test_commit_message_names_the_plan_by_file_stem_never_by_path(env, tmp_path, monkeypatch):
    # the plan reference is opt-in (`commits.trailer`, Settings > factory); when the owner asks for it, the
    # plan is named by its file stem and never by its path (the vault path must not be published)
    monkeypatch.setenv("PLANGRAPH_CONFIG", str(tmp_path / "config.yaml"))
    (tmp_path / "config.yaml").write_text("commits:\n  trailer: true\n")
    wt = env.card("factory")
    _write_plan(env, wt=wt)
    Path(wt, "a.py").write_text("A = 3\n")
    assert isinstance(env.service.commit_owned(P, "mine"), str)
    body = _git(env.repo, "log", "-1", "--format=%B", "factory")
    assert body.splitlines()[0] == "Mine" and body.endswith("plangraph: Plan node mine")
    assert "Projects" not in body and "Demo" not in body and "/" not in body and ".md" not in body


def test_commit_message_slug_is_safe(tmp_path, monkeypatch):
    monkeypatch.setenv("PLANGRAPH_CONFIG", str(tmp_path / "config.yaml"))
    (tmp_path / "config.yaml").write_text("commits:\n  trailer: true\n")
    assert service._commit_message("T", "Private Vault/Areas/My Plan (v2).md", "n1") == "T\n\nplangraph: My-Plan-v2 node n1"
    assert service._commit_message("T", "", "n1").endswith("plangraph: plan node n1")


def test_commit_message_is_the_task_title_alone_by_default(env):
    wt = env.card("factory")
    _write_plan(env, wt=wt)
    Path(wt, "a.py").write_text("A = 3\n")
    assert isinstance(env.service.commit_owned(P, "mine"), str)
    body = _git(env.repo, "log", "-1", "--format=%B", "factory")
    assert body == "Mine" and "plangraph" not in body
    assert service._commit_message("T", "Private Vault/Areas/My Plan (v2).md", "n1") == "T"


def test_fast_forward_lands_when_base_is_not_checked_out(env):
    _git(env.repo, "worktree", "remove", "--force", env.factory)                # factory: no checkout
    wt = env.card("factory")
    _write_plan(env, wt=wt)
    Path(wt, "a.py").write_text("A = 2\n")
    before = _git(wt, "rev-parse", "HEAD")
    assert isinstance(env.service.commit_owned(P, "mine"), str)
    assert _git(env.repo, "rev-parse", "factory") != before                 # base advanced in place
    assert _git(env.repo, "log", "-1", "--format=%s", "factory") == "Mine"
    assert _git(env.repo, "rev-parse", "--abbrev-ref", "HEAD") == "master"      # repo checkout untouched
    assert not Path(wt).exists()


def test_base_equal_to_repo_head_behaves_as_before(env):
    _git(env.repo, "worktree", "remove", "--force", env.factory)
    wt = env.card("master")
    _write_plan(env, base="master", wt=wt)
    Path(wt, "a.py").write_text("A = 2\n")
    assert isinstance(env.service.commit_owned(P, "mine"), str)
    assert _git(env.repo, "log", "-1", "--format=%s", "master") == "Mine"       # merged into the repo, as before
    assert (env.repo / "a.py").read_text() == "A = 2\n"
    assert not Path(wt).exists()


def test_conflict_aborts_and_keeps_the_card_worktree(env):
    wt1 = env.card("factory", "mine")
    wt2 = env.card("factory", "theirs")                                        # forked BEFORE the first land
    _write_plan(env, wt=wt1)
    (wt1 / "a.py").write_text("A = 1\nA += 1\n")
    assert isinstance(env.service.commit_owned(P, "mine"), str)
    _write_plan(env, wt=wt2)
    (wt2 / "a.py").write_text("A = 1\nA += 2\n")                                # same file, landed later
    r = env.service.commit_owned(P, "mine")
    assert isinstance(r, dict) and "conflict" in r["error"].lower()
    assert Path(wt2).exists()                                                   # the work is kept for a rework
    assert _git(env.repo, "log", "-1", "--format=%s", "factory") == "Mine"      # merge aborted
    assert _git(env.factory, "status", "--porcelain") == ""                     # nothing half-merged


def test_dirty_base_worktree_refuses_to_land(env):
    wt = env.card("factory")
    _write_plan(env, wt=wt)
    (env.factory / "b.py").write_text("B = 9\n")                                # uncommitted in the base worktree
    Path(wt, "a.py").write_text("A = 2\n")
    r = env.service.commit_owned(P, "mine")
    assert isinstance(r, dict) and "uncommitted" in r["error"]
    assert Path(wt).exists()                                                    # the card work is kept
    assert _git(env.repo, "log", "-1", "--format=%s", "factory") == "factory tip"


def test_non_fast_forward_without_a_base_checkout_is_a_clear_error(env):
    _git(env.repo, "worktree", "remove", "--force", env.factory)
    wt = env.card("factory")
    _write_plan(env, wt=wt)
    tmp = env.tmp / "tmp-factory"
    _git(env.repo, "worktree", "add", "-q", str(tmp), "factory")                # move the base on
    (tmp / "e.txt").write_text("e\n")
    _git(tmp, "add", "-A")
    _git(tmp, "commit", "-qm", "ahead")
    _git(env.repo, "worktree", "remove", "--force", str(tmp))
    Path(wt, "a.py").write_text("A = 2\n")
    r = env.service.commit_owned(P, "mine")
    assert isinstance(r, dict) and "fast-forward" in r["error"] and "check out" in r["error"]
    assert Path(wt).exists()                                                    # the card work is kept
    assert _git(env.repo, "log", "-1", "--format=%s", "factory") == "ahead"     # the base was not moved
