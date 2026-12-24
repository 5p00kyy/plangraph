"""A new task starts from the newest code on GitHub.

Dispatch cuts each card's worktree from the local tip of the plan's base branch, so a task used to miss
whatever someone else merged on GitHub since this machine last fetched. `prland.freshen` brings the
local base up to date with origin once per batch, before the first card worktree is cut; a batch it
could not update still goes out from the local tip with `stale_base` in plain words. Local commits are
never overwritten, and a base that has split from origin is left exactly as it is.
"""
import json
import subprocess
from pathlib import Path

import pytest

from plangraph import dispatch, overlays, prland, registry, service
from plangraph.model import load_plan

P = "Projects/Demo/Plan.md"

PLAN = """---
type: plan
repo: {repo}
workspace: worktrees:master
commit_on_accept: true
---
# Demo

## Mine
id:: mine
code:: a.py
accept:: run: true

## Theirs
id:: theirs
code:: b.py
accept:: run: true
"""


def _git(d, *a, check=True):
    r = subprocess.run(["git", "-C", str(d), "-c", "user.email=t@t", "-c", "user.name=t", *a],
                       capture_output=True, text=True)
    assert not check or r.returncode == 0, (a, r.stderr, r.stdout)
    return r.stdout.strip()


def _commit(d, name, text="x\n", msg=None):
    (Path(d) / name).write_text(text)
    _git(d, "add", "-A")
    _git(d, "commit", "-qm", msg or f"add {name}")
    return _git(d, "rev-parse", "HEAD")


@pytest.fixture()
def lab(tmp_path, monkeypatch):
    monkeypatch.setenv("GIT_AUTHOR_NAME", "t")
    monkeypatch.setenv("GIT_AUTHOR_EMAIL", "t@t")
    monkeypatch.setenv("GIT_COMMITTER_NAME", "t")
    monkeypatch.setenv("GIT_COMMITTER_EMAIL", "t@t")
    origin = tmp_path / "origin.git"
    _git(tmp_path, "init", "-q", "--bare", "-b", "master", "origin.git")
    seed = tmp_path / "seed"
    seed.mkdir()
    _git(seed, "init", "-q", "-b", "master")
    _commit(seed, "a.py", "A = 1\n", "init")
    (seed / "b.py").write_text("B = 1\n")
    _git(seed, "add", "-A")
    _git(seed, "commit", "-qm", "add b")
    _git(seed, "remote", "add", "origin", str(origin))
    _git(seed, "push", "-q", "origin", "master")
    repo = tmp_path / "repo"
    _git(tmp_path, "clone", "-q", str(origin), str(repo))
    peer = tmp_path / "peer"
    _git(tmp_path, "clone", "-q", str(origin), str(peer))
    for d in (repo, peer):
        _git(d, "config", "user.email", "t@t")
        _git(d, "config", "user.name", "t")
    vault = tmp_path / "vault"
    (vault / "Projects" / "Demo").mkdir(parents=True)
    (vault / P).write_text(PLAN.format(repo=repo))
    home = tmp_path / "hermes"
    for cfg in ("config.yaml", "profiles/builder/config.yaml", "profiles/reviewer/config.yaml"):
        f = home / cfg
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text("model: {default: m, provider: lan}\n")
    (home / "kanban" / "boards" / "plans").mkdir(parents=True)
    monkeypatch.setattr(registry, "HERMES", home)
    monkeypatch.setattr(overlays, "HERMES", home)
    monkeypatch.setattr(service, "VAULT", vault)
    monkeypatch.setattr(dispatch, "MAP_REFRESH_ENABLED", False)
    monkeypatch.setenv("PLANGRAPH_JOURNAL_DIR", str(tmp_path / "j"))
    calls = []

    def fake(*args, timeout=60, input=None):
        calls.append({"args": list(args), "input": input})
        return type("R", (), {"returncode": 0, "stdout": json.dumps({"id": f"t_{len(calls):08x}"}),
                              "stderr": ""})()

    monkeypatch.setattr(dispatch, "_hermes", fake)
    lab = type("Lab", (), {})()
    lab.tmp, lab.origin, lab.repo, lab.peer = tmp_path, origin, repo, peer
    lab.vault, lab.calls, lab.monkeypatch = vault, calls, monkeypatch
    return lab


def _peer_pushes(lab, name="new.txt", text="new\n"):
    """Another person merges a commit on origin, which this machine has not fetched yet."""
    sha = _commit(lab.peer, name, text, f"add {name}")
    _git(lab.peer, "push", "-q", "origin", "master")
    return sha


def _dispatch(lab, **kw):
    return dispatch.dispatch(P, "plans", "builder", dry_run=False, hold=True, **kw)


def _worktree_of(lab, nid):
    wt = load_plan(lab.vault, P).nodes[nid].f("worktree").strip()
    assert wt, f"{nid} has no worktree::"
    return Path(wt)


# ---- prland.freshen -----------------------------------------------------------------------------------


def test_freshen_is_true_without_an_origin_remote(tmp_path):
    repo = tmp_path / "plain"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "master")
    _commit(repo, "a.py", "A = 1\n", "init")
    before = _git(repo, "rev-parse", "master")
    assert prland.freshen(str(repo), "master") == (True, "")
    assert _git(repo, "rev-parse", "master") == before


def test_freshen_is_true_when_origin_has_no_such_branch(lab):
    assert prland.freshen(str(lab.repo), "feature-x") == (True, "")


def test_freshen_is_true_when_base_is_current(lab):
    assert prland.freshen(str(lab.repo), "master") == (True, "")


def test_freshen_fast_forwards_a_base_that_is_behind(lab):
    tip = _peer_pushes(lab, "new.txt", "new\n")
    assert _git(lab.repo, "rev-parse", "master") != tip           # this machine has not fetched it
    assert prland.freshen(str(lab.repo), "master") == (True, "")
    assert _git(lab.repo, "rev-parse", "master") == tip
    assert (lab.repo / "new.txt").read_text() == "new\n"


def test_freshen_fast_forwards_a_base_that_is_not_checked_out(lab):
    tip = _peer_pushes(lab, "new.txt", "new\n")
    _git(lab.repo, "checkout", "-q", "-b", "work")                # master is not checked out anywhere
    assert prland.freshen(str(lab.repo), "master") == (True, "")
    assert _git(lab.repo, "rev-parse", "refs/heads/master") == tip
    assert _git(lab.repo, "branch", "--show-current") == "work"   # the checkout was not switched


def test_a_base_that_is_only_ahead_is_current_and_keeps_its_local_commit(lab):
    local = _commit(lab.repo, "local.txt", "local\n", "never pushed")
    assert prland.freshen(str(lab.repo), "master") == (True, "")
    assert _git(lab.repo, "rev-parse", "master") == local
    assert (lab.repo / "local.txt").exists()
    # the same when the base is not checked out: sync_base itself would report an error here
    _git(lab.repo, "checkout", "-q", "-b", "work")
    assert prland.freshen(str(lab.repo), "master") == (True, "")
    assert _git(lab.repo, "rev-parse", "refs/heads/master") == local
    assert _git(lab.repo, "rev-parse", "HEAD") == local


def test_freshen_never_raises_when_the_fetch_times_out(lab, monkeypatch):
    _peer_pushes(lab, "new.txt", "new\n")
    before = _git(lab.repo, "rev-parse", "master")
    real = prland._git

    def slow(cwd, *a, timeout=120):
        if "fetch" in a:
            raise subprocess.TimeoutExpired(["git", *a], timeout)
        return real(cwd, *a, timeout=timeout)

    monkeypatch.setattr(prland, "_git", slow)
    ok, why = prland.freshen(str(lab.repo), "master")
    assert ok is False and "Couldn't reach GitHub" in why
    assert _git(lab.repo, "rev-parse", "master") == before


def test_freshen_never_raises_when_sync_base_times_out(lab, monkeypatch):
    _peer_pushes(lab, "new.txt", "new\n")
    before = _git(lab.repo, "rev-parse", "master")

    def slow(repo, base):
        raise subprocess.TimeoutExpired(["git", "fetch"], 120)

    monkeypatch.setattr(prland, "sync_base", slow)
    ok, why = prland.freshen(str(lab.repo), "master")
    assert ok is False and "Couldn't reach GitHub" in why
    assert _git(lab.repo, "rev-parse", "master") == before


def test_freshen_reports_github_unreachable_in_plain_words(lab):
    _git(lab.repo, "remote", "set-url", "origin", str(lab.tmp / "gone.git"))
    before = _git(lab.repo, "rev-parse", "master")
    ok, why = prland.freshen(str(lab.repo), "master")
    assert ok is False
    assert why == "Couldn't reach GitHub, so this started from the code already on this machine"
    assert _git(lab.repo, "rev-parse", "master") == before


def test_a_split_base_is_left_alone_and_says_so(lab):
    local = _commit(lab.repo, "local.txt", "local\n", "never pushed")
    remote = _peer_pushes(lab, "remote.txt", "remote\n")
    ok, why = prland.freshen(str(lab.repo), "master")
    assert ok is False and "split" in why
    assert "never pushed" in why and "GitHub has moved on" in why
    # nothing local lost or overwritten: the local branch is exactly where it was
    assert _git(lab.repo, "rev-parse", "master") == local
    assert (lab.repo / "local.txt").read_text() == "local\n"
    assert not (lab.repo / "remote.txt").exists()
    assert _git(lab.repo, "log", "--format=%H", "-n", "1") == local
    assert _git(lab.repo, "status", "--porcelain") == ""
    # the fresh tracking ref is there for whoever reads origin/master next
    assert _git(lab.repo, "rev-parse", "refs/remotes/origin/master") == remote


# ---- dispatch -----------------------------------------------------------------------------------------


def test_dispatch_starts_from_the_newest_commit_on_origin_once_for_the_batch(lab, monkeypatch):
    tip = _peer_pushes(lab, "new.txt", "new\n")
    seen, real = [], prland.freshen

    def counting(repo, base):
        seen.append(base)
        return real(repo, base)

    monkeypatch.setattr(prland, "freshen", counting)
    r = _dispatch(lab)
    assert not r["errors"] and len(r["created"]) == 2
    assert "stale_base" not in r
    assert seen == ["master"]                                     # one fetch for the whole batch, not one per card
    for nid in ("mine", "theirs"):
        wt = _worktree_of(lab, nid)
        assert _git(wt, "rev-parse", "HEAD") == tip
        assert (wt / "new.txt").read_text() == "new\n"


def test_dry_run_and_plans_without_worktrees_never_call_freshen(lab, monkeypatch):
    seen = []
    monkeypatch.setattr(prland, "freshen", lambda repo, base: seen.append(base) or (True, ""))
    r = dispatch.dispatch(P, "plans", "builder", dry_run=True)
    assert r["dry_run"] and seen == []
    (lab.vault / P).write_text(PLAN.format(repo=lab.repo).replace("workspace: worktrees:master\n", ""))
    r = _dispatch(lab)
    assert not r["errors"] and len(r["created"]) == 2 and seen == []


def test_an_unreachable_origin_still_sends_the_batch_and_says_why(lab):
    before = _git(lab.repo, "rev-parse", "master")
    _git(lab.repo, "remote", "set-url", "origin", str(lab.tmp / "gone.git"))
    r = _dispatch(lab)
    assert not r["errors"] and len(r["created"]) == 2
    assert r["stale_base"] == "Couldn't reach GitHub, so this started from the code already on this machine"
    assert _git(lab.repo, "rev-parse", "master") == before
    for nid in ("mine", "theirs"):
        assert _git(_worktree_of(lab, nid), "rev-parse", "HEAD") == before


def test_a_fetch_that_times_out_still_sends_the_batch_and_says_why(lab, monkeypatch):
    tip = _peer_pushes(lab, "new.txt", "new\n")
    before = _git(lab.repo, "rev-parse", "master")
    real = prland._git

    def slow(cwd, *a, timeout=120):
        if "fetch" in a:
            raise subprocess.TimeoutExpired(["git", *a], timeout)
        return real(cwd, *a, timeout=timeout)

    monkeypatch.setattr(prland, "_git", slow)
    r = _dispatch(lab)
    assert not r["errors"] and len(r["created"]) == 2
    assert r["stale_base"] == "Couldn't reach GitHub, so this started from the code already on this machine"
    assert _git(lab.repo, "rev-parse", "master") == before
    for nid in ("mine", "theirs"):
        wt = _worktree_of(lab, nid)
        assert _git(wt, "rev-parse", "HEAD") == before                 # the local tip, not the unseen remote
        assert not (wt / "new.txt").exists()
    assert _git(lab.repo, "rev-parse", "refs/remotes/origin/master") != tip  # no tracking update either


def test_a_split_base_sends_the_batch_from_the_local_tip_and_loses_nothing(lab):
    local = _commit(lab.repo, "local.txt", "local\n", "never pushed")
    _peer_pushes(lab, "remote.txt", "remote\n")
    r = _dispatch(lab)
    assert not r["errors"] and len(r["created"]) == 2
    assert "split" in r["stale_base"]
    assert "Local master" in r["stale_base"] and "GitHub has moved on" in r["stale_base"]
    # local work is intact and the base itself was not moved
    assert _git(lab.repo, "rev-parse", "master") == local
    assert (lab.repo / "local.txt").read_text() == "local\n"
    assert not (lab.repo / "remote.txt").exists()
    assert _git(lab.repo, "status", "--porcelain") == ""
    # the tasks go out from the local tip
    for nid in ("mine", "theirs"):
        wt = _worktree_of(lab, nid)
        assert _git(wt, "rev-parse", "HEAD") == local
        assert (wt / "local.txt").exists()
        assert not (wt / "remote.txt").exists()
