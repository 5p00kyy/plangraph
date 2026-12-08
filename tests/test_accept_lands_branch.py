"""`plangraph accept` / POST /api/accept must never mark a task done while its card branch is unmerged.

Two Demo Plan tasks (context-pack, envelope) were marked done with `commit: null` while their work sat only on
the card branch (the builder had already committed it, so "nothing to commit" skipped the merge). Accept now
lands the branch first and refuses, with a plain reason, when it cannot.
"""
import subprocess
from pathlib import Path

import pytest

from plangraph import journal, service
from plangraph.model import load_plan

P = "Projects/Demo/Plan.md"

PLAN = """---
type: plan
repo: {repo}
workspace: {ws}
{opt}---
# Demo

## Mine
id:: mine
code:: a.py
accept:: run: true
{extra}
"""


def _git(d, *a, check=True):
    r = subprocess.run(["git", "-C", str(d), "-c", "user.email=t@t", "-c", "user.name=t", *a],
                       capture_output=True, text=True)
    assert not check or r.returncode == 0, (a, r.stderr)
    return r.stdout.strip()


@pytest.fixture()
def env(tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "master")
    (repo / "a.py").write_text("A = 1\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "init")
    for k in ("GIT_AUTHOR_NAME", "GIT_COMMITTER_NAME"):
        monkeypatch.setenv(k, "t")
    for k in ("GIT_AUTHOR_EMAIL", "GIT_COMMITTER_EMAIL"):
        monkeypatch.setenv(k, "t@t")
    vault = tmp_path / "vault"
    (vault / "Projects" / "Demo").mkdir(parents=True)
    monkeypatch.setattr(service, "VAULT", vault)
    monkeypatch.setenv("PLANGRAPH_JOURNAL_DIR", str(tmp_path / "j"))
    journal.last_error = None

    def write(opt="commit_on_accept: true\n", ws="worktrees:master", extra=""):
        (vault / P).write_text(PLAN.format(repo=repo, ws=ws, opt=opt, extra=extra))

    def card(commit=True, dirty=False):
        wt = tmp_path / "wt-mine"
        _git(repo, "worktree", "add", "-q", "-b", "plangraph/test/mine", wt, "master")
        if commit:
            (wt / "a.py").write_text("A = 2\n")
            _git(wt, "add", "-A")
            _git(wt, "commit", "-qm", "builder commit")
        if dirty:
            (wt / "a.py").write_text("A = 3\n")
        return wt

    return type("E", (), {"repo": repo, "vault": vault, "write": staticmethod(write), "card": staticmethod(card),
                          "tmp": tmp_path})()


def _status(env):
    return load_plan(env.vault, P).nodes["mine"].status


def _branch_exists(env):
    return subprocess.run(["git", "-C", str(env.repo), "rev-parse", "--verify", "-q", "plangraph/test/mine"],
                          capture_output=True).returncode == 0


def test_builder_already_committed_accept_merges_the_branch_then_marks_done(env):
    wt = env.card(commit=True)                       # the work is committed on the card branch, nothing left to commit
    env.write(extra=f"worktree:: {wt}")
    r = service.accept(P, "mine")
    assert (env.repo / "a.py").read_text() == "A = 2\n"       # the work is on the base branch
    assert _git(env.repo, "log", "-1", "--format=%s", "master") == "builder commit"
    assert _status(env) == "done"
    assert r["commit"] != "error"
    assert not wt.exists() and not _branch_exists(env)         # cleaned up only after the merge


def test_uncommitted_work_is_committed_and_merged(env):
    wt = env.card(commit=False, dirty=True)
    env.write(extra=f"worktree:: {wt}")
    service.accept(P, "mine")
    assert (env.repo / "a.py").read_text() == "A = 3\n"
    assert _status(env) == "done"


def test_a_merge_conflict_refuses_accept_and_leaves_the_node_open(env):
    wt = env.card(commit=True)
    (env.repo / "a.py").write_text("A = 99\n")                # the base moved on the same line
    _git(env.repo, "commit", "-qam", "base moved")
    env.write(extra=f"worktree:: {wt}")
    with pytest.raises(ValueError, match="stays as it was"):
        service.accept(P, "mine")
    assert _status(env) != "done"
    assert wt.exists() and _branch_exists(env)                # the work is kept
    assert journal.read_entries(P, kinds=["owner.action"]) == []


def test_plan_that_does_not_land_refuses_while_the_branch_is_unmerged(env):
    wt = env.card(commit=True)
    env.write(opt="", extra=f"worktree:: {wt}\nbranch:: plangraph/test/mine")   # no commit_on_accept
    with pytest.raises(ValueError, match="Not accepted.*plangraph/test/mine.*1 commit"):
        service.accept(P, "mine")
    assert _status(env) != "done"
    assert _branch_exists(env)


def test_branch_only_node_without_a_worktree_is_refused_not_marked_done(env):
    wt = env.card(commit=True)
    _git(env.repo, "worktree", "remove", "--force", wt)       # the worktree is gone, the branch still has the work
    env.write(opt="", ws="dir:" + str(env.repo), extra="branch:: plangraph/test/mine")
    with pytest.raises(ValueError, match="Not accepted"):
        service.accept(P, "mine")
    assert _status(env) != "done"


def test_already_merged_branch_accepts_normally(env):
    wt = env.card(commit=True)
    _git(env.repo, "merge", "-q", "--no-edit", "plangraph/test/mine")   # merged by hand
    env.write(extra=f"worktree:: {wt}")
    service.accept(P, "mine")
    assert _status(env) == "done"
    assert not wt.exists() and not _branch_exists(env)


def test_node_without_any_branch_still_accepts(env):
    env.write(opt="", ws="dir:" + str(env.repo))
    service.accept(P, "mine")
    assert _status(env) == "done"


def test_cleanup_never_deletes_an_unmerged_branch(env):
    wt = env.card(commit=True)
    service._remove_card_worktree(str(env.repo), str(wt), "master")
    assert not wt.exists() and _branch_exists(env)            # worktree gone, the unmerged work survives


def test_factory_landing_does_not_mark_done_when_the_merge_fails(env, monkeypatch):
    from plangraph import factory
    wt = env.card(commit=True)
    (env.repo / "a.py").write_text("A = 99\n")
    _git(env.repo, "commit", "-qam", "base moved")
    env.write(extra=f"worktree:: {wt}")
    n = load_plan(env.vault, P).nodes["mine"]
    d = {"tier": "T0", "action": "land", "reasons": []}
    r = factory._lane_land(P, n, "t_1", d, {"summary": "s"}, 1, str(wt))
    assert r["did"] == "land failed" and _status(env) != "done"
    r = factory._land(P, "mine", "t_1", d, {"summary": "s"}, {"verdict": "approve"})
    assert r["did"] != "landed" and _status(env) != "done"
