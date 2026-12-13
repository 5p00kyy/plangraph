"""Acceptance proof for the finding: a working copy was removed with a live process in it.

A card's copy is removed when a send replaces the leftover copy of an earlier round
(`dispatch._card_worktree`: `git worktree remove` + `shutil.rmtree`) and when a landed pull request's
copy goes (`factory._lane_pr_landed`: `git worktree remove`). A process still working in the copy - a
shell the worker left behind, a dev server the owner opened - had the ground deleted from under it.

What this file proves, with real processes (`sleep 300`), the real /proc and real git worktrees:

- `factory.procs_in(path)` finds the pids whose cwd resolves to `path` or to a directory inside it,
  comparing resolved paths and never a string prefix: a process in `wt-10` is not one in `wt-1`;
- unreadable /proc entries are skipped, and an empty or unknown path matches nothing;
- at each removal site a copy with a process in it is KEPT, `factory.kept_copy` says how many are still
  running, and the send / the landing is retried on a later tick;
- the first tick after the process exits removes the copy (and lands the pull request, when that is what
  was waiting).

The board, the repo and the card worktrees come from the reconciler fixture; the GitHub fake is
test_land_pr's, because a `land: pr` plan is where the factory removes a copy itself.
"""
import subprocess
import time
from pathlib import Path

import pytest

from test_land_pr import FakeGitHub
from test_reconciler import P, _git, env  # noqa: F401  (env is a fixture)


def spawn_sleep(cwd):
    """A real process in a real directory: the shell a card leaves in its copy."""
    return subprocess.Popen(["sleep", "300"], cwd=str(cwd))


def reap(*procs):
    for p in procs:
        if p is not None and p.poll() is None:
            p.kill()
            p.wait(timeout=10)


def still_running(proc, limit=0.5):
    """True when the process is alive `limit` seconds later: nothing deleted its working directory."""
    end = time.monotonic() + limit
    while time.monotonic() < end:
        if proc.poll() is not None:
            return False
        time.sleep(0.05)
    return True


def dids(r):
    return [a["did"] for a in r["actions"]]


# ------------------------------------------------------------ the reader itself --
def test_a_copy_named_wt_1_does_not_match_a_process_in_wt_10(tmp_path):
    """Resolved paths, never a string prefix: `wt-1` is not `wt-10`. An empty path, and one no process can be
    in, match nothing."""
    from plangraph import factory
    (tmp_path / "wt-1").mkdir()
    (tmp_path / "wt-10").mkdir()
    p10 = spawn_sleep(tmp_path / "wt-10")
    try:
        assert p10.pid not in factory.procs_in(tmp_path / "wt-1")
        assert factory.procs_in(tmp_path / "wt-1") == []
        assert factory.procs_in(tmp_path / "wt-10") == [p10.pid]
        assert factory.procs_in("") == [] and factory.procs_in(tmp_path / "nope") == []
    finally:
        reap(p10)


def test_procs_in_matches_the_copy_and_a_directory_inside_it(tmp_path):
    """`path` or a path inside it: a shell in the copy's own subdirectory holds the copy, one beside the copy
    does not, and a cwd reached through a symlink is the copy (both sides resolved)."""
    from plangraph import factory
    copy, beside = tmp_path / "copy", tmp_path / "beside"
    (copy / "sub").mkdir(parents=True)
    beside.mkdir()
    alias = tmp_path / "alias"
    alias.symlink_to(copy, target_is_directory=True)
    inside, below, outside, through = (spawn_sleep(copy), spawn_sleep(copy / "sub"),
                                       spawn_sleep(beside), spawn_sleep(alias))
    try:
        assert sorted(factory.procs_in(copy)) == sorted([inside.pid, below.pid, through.pid])
        assert factory.procs_in(copy / "sub") == [below.pid]
        assert factory.procs_in(beside) == [outside.pid]
        assert factory.procs_in(alias) == sorted([inside.pid, below.pid, through.pid])
    finally:
        reap(inside, below, outside, through)


def test_unreadable_proc_entries_are_skipped(tmp_path, monkeypatch):
    """A pid /proc will not answer for - gone between the listing and the read, or no cwd to read - is skipped,
    not an error: the rest of the table is still read."""
    from plangraph import factory
    copy = tmp_path / "copy"
    copy.mkdir()
    good = spawn_sleep(copy)
    real = factory._PROC
    gone, silent = 999_999_998, 999_999_999

    class Table:
        def pids(self):
            return sorted([*real.pids(), gone, silent])

        def cwd(self, pid):
            if pid == gone:
                raise OSError(f"/proc/{pid}/cwd is gone")
            return None if pid == silent else real.cwd(pid)

    monkeypatch.setattr(factory, "_PROC", Table())
    try:
        assert factory.procs_in(copy) == [good.pid]
    finally:
        reap(good)


# ------------------------------------------------------------------ the send --
def test_a_send_keeps_the_copy_of_a_live_process_and_goes_through_after_it_exits(env):
    """The leftover copy of an earlier round with a shell still in it is kept: the send is refused (never a card
    into a copy that is being written in) and the journal says how many processes are still running. The first
    tick after the process exits sends the task into a fresh copy."""
    from plangraph import dispatch
    p = env.vault / P
    p.write_text(p.read_text() + "\n## Gamma\nid:: gamma\ncode:: g.py\nsize:: S\naccept:: run: true\n")
    (env.repo / "g.py").write_text("G = 1\n")
    _git(env.repo, "add", "-A")
    _git(env.repo, "commit", "-qm", "g")
    copy = Path(dispatch._card_worktree(str(env.repo), "master", P, "gamma")["path"])
    proc = spawn_sleep(copy)
    try:
        r = env.tick()
        assert [a["node"] for a in r["actions"] if a["did"] == "sent"] == ["alpha"]
        failed = [a for a in r["actions"] if a["did"] == "send failed"]
        assert [a["node"] for a in failed] == ["gamma"] and "still in use" in failed[0]["errors"][0], r
        assert env.card("gamma") == "" and copy.is_dir() and still_running(proc)
        ev = env.kinds("factory.kept_copy")[-1]
        assert ev["node"] == "gamma" and ev["worktree"] == str(copy) and ev["where"] == "send", ev
        assert ev["pids"] == [proc.pid] and ev["processes"] == 1, ev
        assert ev["message"] == "kept working copy, 1 process still running", ev
        assert env.kinds("card.dispatched") and "gamma" not in str(env.kinds("card.dispatched")), "gamma got a card"
    finally:
        reap(proc)
    r2 = env.tick()                                            # the first tick after the process exited
    assert [a["node"] for a in r2["actions"] if a["did"] == "sent"] == ["gamma"], r2
    assert env.card("gamma") and copy.is_dir()
    assert [k["node"] for k in env.kinds("card.dispatched")] == ["alpha", "gamma"]
    assert len(env.kinds("factory.kept_copy")) == 1             # said once: the copy went the moment it was free


def test_a_failed_setup_keeps_the_half_made_copy_a_process_is_still_in(env, monkeypatch):
    """`setup:` failed and the half-made worktree is normally removed so the retry starts clean; a process the
    setup left behind (a dev server) keeps the copy and its branch. The next attempt, once that process is gone,
    drops the kept copy and builds a fresh one."""
    from plangraph import dispatch
    started: dict = {}

    def failing_setup(cmd, wt):
        started["wt"] = wt
        started["proc"] = spawn_sleep(wt)
        raise RuntimeError(f"setup command failed (1): {cmd}")

    monkeypatch.setattr(dispatch, "_run_setup", failing_setup)
    try:
        with pytest.raises(RuntimeError, match="setup command failed"):
            dispatch._card_worktree(str(env.repo), "master", P, "gamma", "false")
        assert Path(started["wt"]).is_dir() and still_running(started["proc"])
        assert _git(env.repo, "branch", "--list", "plangraph/*/gamma"), "the kept copy lost its branch"
        ev = env.kinds("factory.kept_copy")[-1]
        assert ev["node"] == "gamma" and ev["worktree"] == started["wt"] and ev["where"] == "send", ev
        assert ev["processes"] == 1 and ev["message"] == "kept working copy, 1 process still running", ev
    finally:
        reap(started.get("proc"))
    monkeypatch.setattr(dispatch, "_run_setup", lambda cmd, wt: None)
    w = dispatch._card_worktree(str(env.repo), "master", P, "gamma", "false")
    assert w["path"] == started["wt"] and Path(w["path"]).is_dir()      # the kept copy went, a fresh one is here
    assert _git(w["path"], "rev-parse", "--abbrev-ref", "HEAD") == w["branch"]
    assert len(env.kinds("factory.kept_copy")) == 1


# --------------------------------------------------------------- the landing --
def test_a_pr_landing_keeps_the_copy_of_a_live_process_and_lands_after_it_exits(env, monkeypatch):
    """`land: pr`: the merged pull request removes the card worktree. A process still in the copy keeps it, and
    the card is not written as finished while its copy is in use - the landing is retried on the next tick, and
    the first tick after the process exits lands, removes the copy and journals `factory.landed` once."""
    env.edit("commit_on_accept: true\n", "commit_on_accept: true\nland: pr\n")
    gh = FakeGitHub(monkeypatch)
    assert dids(env.tick()) == ["sent"]
    card = env.card()
    env.board.set(card, "running")
    (env.wt() / "a.py").write_text("A = 3\n")
    env.board.builder_ships(card)
    env.board.reviewer_approves(card)
    assert dids(env.tick())[:3] == ["verified", "decided", "pr opened"]
    gh.checks()                                                # green: the next tick merges and lands
    copy = env.wt()
    proc = spawn_sleep(copy)                                   # a shell opened in the copy after the cleanup ran
    try:
        r = env.tick()
        assert dids(r) == ["kept copy"], r
        assert env.status() != "done" and copy.is_dir() and still_running(proc)
        assert not env.kinds("factory.landed")
        ev = env.kinds("factory.kept_copy")[-1]
        assert ev["card"] == card and ev["node"] == "alpha" and ev["where"] == "landing", ev
        assert ev["worktree"] == str(copy) and ev["pids"] == [proc.pid] and ev["processes"] == 1, ev
        assert ev["message"] == "kept working copy, 1 process still running", ev
        assert gh.merged == [7]                                # the merge happened once, at origin, either way
    finally:
        reap(proc)
    r2 = env.tick()                                            # the first tick after the process exited
    assert dids(r2)[:1] == ["landed"], r2
    assert env.status() == "done" and not copy.is_dir() and gh.merged == [7]
    assert len(env.kinds("factory.landed")) == 1 and len(env.kinds("factory.kept_copy")) == 1
