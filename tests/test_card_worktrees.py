"""One git worktree per card (workspace: worktrees:<base>).

Dispatch forks each card's worktree off the CURRENT tip of the base branch (never stale),
the brief names only that worktree as the editing root, verify sees only that card's
worktree (siblings' half-done files can't blame it), and landing (commit_owned) commits in
the worktree and merges its branch back into the plan repo. dir: mode is unchanged, and a
dir: workspace whose branch is far behind repo HEAD refuses dispatch.
"""
import json
import os
import subprocess
from pathlib import Path

import pytest

from plangraph import verify
from plangraph.model import load_plan

P = "Projects/Demo/Plan.md"

PLAN = """---
type: plan
repo: {repo}
workspace: {ws}
commit_on_accept: true
---
# Demo

## Mine
id:: mine
code:: {mine_code}
accept:: run: true

## Theirs
id:: theirs
code:: {theirs_code}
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
    (repo / "tip.txt").write_text("tip\n")  # dispatch must fork off THIS commit, not init
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "tip")
    monkeypatch.setenv("GIT_AUTHOR_NAME", "t")
    monkeypatch.setenv("GIT_AUTHOR_EMAIL", "t@t")
    monkeypatch.setenv("GIT_COMMITTER_NAME", "t")
    monkeypatch.setenv("GIT_COMMITTER_EMAIL", "t@t")
    vault = tmp_path / "vault"
    (vault / "Projects" / "Demo").mkdir(parents=True)
    (vault / P).write_text(PLAN.format(repo=repo, ws="worktrees:master", mine_code="a.py", theirs_code="b.py"))
    home = tmp_path / "hermes"
    for cfg, text in (("config.yaml", "model: {default: m, provider: lan}\n"),
                      ("profiles/builder/config.yaml", "model: {default: m, provider: lan}\n"),
                      ("profiles/reviewer/config.yaml", "model: {default: m, provider: lan}\n")):
        f = home / cfg
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(text)
    (home / "kanban" / "boards" / "plans").mkdir(parents=True)
    from plangraph import dispatch, overlays, registry, service
    monkeypatch.setattr(registry, "HERMES", home)
    monkeypatch.setattr(overlays, "HERMES", home)
    monkeypatch.setattr(service, "VAULT", vault)
    monkeypatch.setenv("PLANGRAPH_JOURNAL_DIR", str(tmp_path / "j"))
    calls = []

    def fake(*args, timeout=60, input=None):
        calls.append({"args": list(args), "input": input})
        return type("R", (), {"returncode": 0, "stdout": json.dumps({"id": f"t_{len(calls):08x}"}), "stderr": ""})()

    monkeypatch.setattr(dispatch, "_hermes", fake)
    return type("E", (), {"calls": calls, "dispatch": dispatch, "service": service, "verify": verify,
                          "repo": repo, "vault": vault, "tmp": tmp_path})()


def _plan(env):
    return load_plan(env.service.VAULT, P)


def _worktree_of(env, nid):
    wt = _plan(env).nodes[nid].f("worktree").strip()
    assert wt, f"{nid} has no worktree::"
    return wt


def _call_for(env, title):
    return next(c for c in env.calls if title in c["args"])


def test_dispatch_creates_one_worktree_per_card_off_current_tip(env):
    r = env.dispatch.dispatch(P, "plans", "builder", dry_run=False, hold=True)
    assert not r["errors"] and len(r["created"]) == 2
    tip = _git(env.repo, "rev-parse", "HEAD")
    branches = set()
    for nid in ("mine", "theirs"):
        wt = _worktree_of(env, nid)
        assert Path(wt).is_dir()
        assert _git(wt, "rev-parse", "HEAD") == tip          # current tip, never a stale base
        assert (Path(wt) / "tip.txt").exists()
        branches.add(_git(wt, "branch", "--show-current"))
        # the card was told to work in its own worktree, not in the repo
        call = _call_for(env, nid.title())
        i = call["args"].index("--workspace")
        assert call["args"][i + 1] == "dir:" + wt                 # the real kanban CLI rejects bare paths
    # branches are named the way a person names them: <type>/<task id> (neither task asks for docs/test)
    assert len(branches) == 2 and branches == {"feat/mine", "feat/theirs"}


def test_brief_names_the_worktree_as_the_only_editing_root(env):
    env.dispatch.dispatch(P, "plans", "builder", dry_run=False, hold=True)
    body = _call_for(env, "Mine")["input"]
    wt = _worktree_of(env, "mine")
    assert wt in body and "Worktree:" in body
    assert f"Repo: `{env.repo}`" not in body                 # repo: is not offered as the editing root
    assert "do not touch" in body


def test_verify_sees_only_this_cards_worktree(env):
    env.dispatch.dispatch(P, "plans", "builder", dry_run=False, hold=True)
    wm, wother = _worktree_of(env, "mine"), _worktree_of(env, "theirs")
    Path(wm, "a.py").write_text("A = 2\n")                   # my half-done work
    Path(wother, "b.py").write_text("B = 2\n")               # the sibling's half-done work
    r = verify.run(P, "mine", journal_result=False)
    assert r["ok"] is True, r["summary"]
    assert r["scope"]["owned_changed"] == ["a.py"]
    assert r["scope"]["outside"] == []                       # the sibling's file cannot blame me
    r2 = verify.run(P, "theirs", journal_result=False)
    assert r2["ok"] is True, r2["summary"]
    assert r2["scope"]["owned_changed"] == ["b.py"]


def test_verify_without_card_worktree_errors_clearly(env):
    with pytest.raises(ValueError, match="worktree"):
        verify.run(P, "mine", journal_result=False)


def test_landing_commits_in_card_worktree_and_merges_it_back(env):
    env.dispatch.dispatch(P, "plans", "builder", dry_run=False, hold=True)
    wm = _worktree_of(env, "mine")
    branch = _git(wm, "branch", "--show-current")
    Path(wm, "a.py").write_text("A = 2\n")
    sha = env.service.commit_owned(P, "mine")
    assert isinstance(sha, str) and sha
    assert _git(env.repo, "log", "-1", "--format=%s", "master") == "Mine"
    assert not Path(wm).exists()                             # the worktree is removed after landing
    assert wm not in _git(env.repo, "worktree", "list")
    assert _gitq(env.repo, "rev-parse", "--verify", "-q", branch).returncode != 0  # branch deleted


def test_landing_with_nothing_to_commit_still_cleans_up(env):
    env.dispatch.dispatch(P, "plans", "builder", dry_run=False, hold=True)
    wm = _worktree_of(env, "mine")
    assert env.service.commit_owned(P, "mine") is None
    assert not Path(wm).exists()
    assert wm not in _git(env.repo, "worktree", "list")


def test_landing_conflict_stops_with_a_plain_reason_and_keeps_the_work(env):
    vault_plan = env.vault / P
    vault_plan.write_text(PLAN.format(repo=env.repo, ws="worktrees:master", mine_code="a.py", theirs_code="a.py"))
    env.dispatch.dispatch(P, "plans", "builder", nodes=["mine", "theirs"], dry_run=False, hold=True)
    wm, wother = _worktree_of(env, "mine"), _worktree_of(env, "theirs")
    Path(wm, "a.py").write_text("A = 1\nA += 1\n")
    assert isinstance(env.service.commit_owned(P, "mine"), str)
    Path(wother, "a.py").write_text("A = 1\nA += 2\n")       # same file, landed after mine
    r = env.service.commit_owned(P, "theirs")
    assert isinstance(r, dict) and "conflict" in r["error"].lower()
    assert Path(wother).exists()                             # the work is kept for a rework
    assert _git(env.repo, "log", "-1", "--format=%s", "master") == "Mine"  # merge aborted, nothing half-merged


def test_stale_dir_workspace_refuses_dispatch(env):
    ws = env.tmp / "shared"
    _git(env.repo, "worktree", "add", "-q", "-b", "factory", ws)
    for i in range(6):                                       # the repo moves on while the workspace sits
        (env.repo / f"c{i}.txt").write_text("x\n")
        _git(env.repo, "add", "-A")
        _git(env.repo, "commit", "-qm", f"c{i}")
    (env.vault / P).write_text(PLAN.format(repo=env.repo, ws=f"dir:{ws}", mine_code="a.py", theirs_code="b.py"))
    r = env.dispatch.dispatch(P, "plans", "builder", dry_run=True)
    assert r.get("refused") and any("behind" in e["error"] for e in r["errors"]) and not r["cards"]
    # a workspace on the current tip is fine
    fresh = env.tmp / "fresh"
    _git(env.repo, "worktree", "add", "-q", "-b", "fresh", fresh)
    (env.vault / P).write_text(PLAN.format(repo=env.repo, ws=f"dir:{fresh}", mine_code="a.py", theirs_code="b.py"))
    r = env.dispatch.dispatch(P, "plans", "builder", dry_run=True)
    assert not r.get("refused") and r["cards"]


def test_rework_reuses_the_card_worktree(env):
    env.dispatch.dispatch(P, "plans", "builder", dry_run=False, hold=True)
    from plangraph import factory
    wm = _worktree_of(env, "mine")
    out = factory._rework(P, "mine", ["1. a.py: fix it (proves it: run: true)"], reason_by="reviewer")
    assert out.get("card"), out
    call = env.calls[-1]
    i = call["args"].index("--workspace")
    assert call["args"][i + 1] == "dir:" + wm                          # builds on the same worktree, not a new one
    assert wm in call["input"]
    assert "worktrees:master" not in call["args"]            # the mode string is never passed as a path


def test_review_brief_diffs_in_the_card_worktree(env):
    env.dispatch.dispatch(P, "plans", "builder", dry_run=False, hold=True)
    wm = _worktree_of(env, "mine")
    body = env.dispatch.review_brief(P, "mine")
    assert f"git -C {wm} status" in body and f"git -C {wm} diff HEAD" in body
    assert f"git -C {env.repo} " not in body
    # the review card itself is pointed at the card worktree
    from plangraph import dispatch as d
    r = d.dispatch_review(P, "mine", "plans", builder_card=_plan(env).nodes["mine"].f("card"), dry_run=False)
    assert not r["errors"]
    i = env.calls[-1]["args"].index("--workspace")
    assert env.calls[-1]["args"][i + 1] == "dir:" + wm


def test_kanban_ws_accepts_only_cli_forms():
    from plangraph.dispatch import kanban_ws
    assert kanban_ws("/x/wt") == "dir:/x/wt"
    for ok in ("dir:/x", "worktree", "worktree:/x", "scratch", ""):
        assert kanban_ws(ok) == ok


# ---- the card worktree gets the repo's ignored .venv / web/node_modules ---------------------------------------------

def _dispatch_one(env):
    r = env.dispatch.dispatch(P, "plans", "builder", dry_run=False, hold=True)
    assert not r["errors"]
    return _worktree_of(env, "mine")


def test_ignored_venv_and_node_modules_are_symlinked_into_the_card_worktree(env):
    (env.repo / ".gitignore").write_text(".venv\nnode_modules\n")
    _git(env.repo, "add", ".gitignore")
    _git(env.repo, "commit", "-qm", "ignore")
    (env.repo / ".venv" / "bin").mkdir(parents=True)
    (env.repo / ".venv" / "bin" / "python").write_text("#!/bin/sh\n")
    (env.repo / "web" / "node_modules" / ".bin").mkdir(parents=True)
    wt = Path(_dispatch_one(env))
    for rel in (".venv", "web/node_modules"):
        link = wt / rel
        assert link.is_symlink() and link.resolve() == (env.repo / rel).resolve()
    assert (wt / ".venv" / "bin" / "python").is_file()  # what `.venv/bin/python -m pytest` needs
    assert _git(wt, "status", "--porcelain") == ""     # ignored: the link is not an untracked change
    # a second dispatch recreates the worktree and relinks it
    wt2 = Path(_dispatch_one(env))
    assert (wt2 / ".venv").is_symlink()


def test_venv_not_ignored_by_git_is_not_linked(env):
    (env.repo / ".venv" / "bin").mkdir(parents=True)  # no .gitignore: git would show it as untracked
    wt = Path(_dispatch_one(env))
    assert not (wt / ".venv").exists() and not os.path.lexists(wt / ".venv")


def test_no_venv_in_the_repo_links_nothing(env):
    (env.repo / ".gitignore").write_text(".venv\nnode_modules\n")
    _git(env.repo, "add", ".gitignore")
    _git(env.repo, "commit", "-qm", "ignore")
    wt = Path(_dispatch_one(env))
    assert not os.path.lexists(wt / ".venv") and not os.path.lexists(wt / "web" / "node_modules")


def test_a_tracked_venv_directory_in_the_worktree_is_left_alone(env):
    (env.repo / ".gitignore").write_text(".venv\n")
    (env.repo / ".venv").mkdir()
    (env.repo / ".venv" / "marker").write_text("x")
    _git(env.repo, "add", "-f", ".venv/marker", ".gitignore")
    _git(env.repo, "commit", "-qm", "tracked venv")
    wt = Path(_dispatch_one(env))
    assert (wt / ".venv").is_dir() and not (wt / ".venv").is_symlink()
