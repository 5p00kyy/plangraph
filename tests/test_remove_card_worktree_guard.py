"""The main landing path never deletes a working copy a process is running in.

`plangraph accept` and the factory's non-pull-request landing both end in `service._remove_card_worktree`
(`git worktree remove --force` + `git worktree prune`). A builder - or a shell it started - still working in
the copy had the ground deleted from under it: on Linux the directory is unlinked while the process keeps a
`(deleted)` working directory. The copy is now kept when any process's working directory is inside it, with the
factory's own `factory.kept_copy` journal line saying why - the same shape the factory's landing
(`factory._lane_pr_landed`) and its send path (`dispatch._card_worktree`) write.

What this file proves, with real processes (`sleep 300`), the real /proc and real git worktrees:

- a copy with a process whose cwd is inside it is not removed, the reason is journaled against the plan, node
  and card it belongs to, and the branch stays with the copy;
- a copy with no process in it is removed exactly as before, branch delete included, and nothing is journaled;
- a process in a sibling directory whose name shares a prefix (`alpha-10` beside `alpha`) is not matched:
  resolved paths are compared, never a string prefix.

The repo, the board and the card worktrees come from the reconciler fixture.
"""
import subprocess
import time
from pathlib import Path

import pytest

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


def branch_exists(env, branch):
    return subprocess.run(["git", "-C", str(env.repo), "rev-parse", "--verify", "-q", f"refs/heads/{branch}"],
                          capture_output=True).returncode == 0


def sent(env):
    """One card sent: its own worktree off master, and the branch it is on. The board card is put in `running`,
    the state a builder's claim leaves it in (and the one `accept` does not try to close over the live Kanban
    CLI)."""
    assert dids(env.tick()) == ["sent"]
    copy = env.wt()
    env.board.set(env.card(), "running")
    return copy, _git(copy, "rev-parse", "--abbrev-ref", "HEAD")


def kept(env):
    """The last `factory.kept_copy` line."""
    return env.kinds("factory.kept_copy")[-1]


# ------------------------------------------------------------ the removal site --
def test_a_copy_with_a_process_in_it_is_kept_and_the_reason_journaled(env):
    """The copy a `sleep` is working in is left alone - directory and branch - and `factory.kept_copy` says why,
    in the shape the factory's own landing writes. Once the process is gone the same call removes it as before,
    and the unmerged branch - the only copy of the work - survives that, as it always has."""
    copy, branch = sent(env)
    (copy / "a.py").write_text("A = 3\n")
    _git(copy, "add", "-A")
    _git(copy, "commit", "-qm", "built")                             # unmerged: the branch is the only copy
    proc = spawn_sleep(copy)
    try:
        env.service._remove_card_worktree(str(env.repo), str(copy), "master",
                                          rel=P, node="alpha", card=env.card())
        assert copy.is_dir() and still_running(proc)                 # the ground under the process is still there
        ev = kept(env)
        assert ev["kind"] == "factory.kept_copy" and ev["where"] == "landing", ev
        assert ev["plan"] == P and ev["node"] == "alpha" and ev["card"] == env.card(), ev
        assert ev["worktree"] == str(copy) and ev["pids"] == [proc.pid] and ev["processes"] == 1, ev
        assert ev["message"] == "kept working copy, 1 process still running", ev
        assert branch_exists(env, branch)                            # the branch stays with the kept copy
    finally:
        reap(proc)
    env.service._remove_card_worktree(str(env.repo), str(copy), "master",
                                      rel=P, node="alpha", card=env.card())
    assert not copy.exists() and branch_exists(env, branch)          # free again: gone, unmerged branch kept


def test_a_copy_with_no_process_in_it_is_removed_exactly_as_before(env):
    """No process anywhere in the copy: the worktree goes and the branch delete still runs (a merged branch goes
    with it). Nothing is journaled, so a normal landing leaves no litter behind."""
    copy, branch = sent(env)
    (copy / "a.py").write_text("A = 3\n")
    _git(copy, "add", "-A")
    _git(copy, "commit", "-qm", "built")
    _git(env.repo, "merge", "-q", "--no-edit", branch)               # the work is on master: the branch may go
    env.service._remove_card_worktree(str(env.repo), str(copy), "master",
                                      rel=P, node="alpha", card=env.card())
    assert not copy.exists() and not branch_exists(env, branch)
    assert env.kinds("factory.kept_copy") == []


def test_a_process_in_a_sibling_copy_with_a_shared_name_prefix_does_not_hold_it(env):
    """Resolved paths, never a string prefix: a shell in `alpha-10` beside `alpha` does not hold `alpha`, so the
    copy goes and nothing is journaled."""
    copy, _branch = sent(env)
    sibling = copy.parent / (copy.name + "-10")
    sibling.mkdir()
    proc = spawn_sleep(sibling)
    try:
        env.service._remove_card_worktree(str(env.repo), str(copy), "master",
                                          rel=P, node="alpha", card=env.card())
        assert not copy.exists() and still_running(proc)             # the neighbour's process held nothing
        assert env.kinds("factory.kept_copy") == []
    finally:
        reap(proc)


# --------------------------------------------------------------- the landings --
def test_accepting_a_card_keeps_the_copy_a_process_is_working_in(env):
    """`accept` is the main landing path: it merges the card branch and then removes the copy. A shell still in
    the copy keeps it - the work is landed and the copy is not ours to delete while a process is in it."""
    copy, branch = sent(env)
    (copy / "a.py").write_text("A = 3\n")
    proc = spawn_sleep(copy)
    try:
        env.service.accept(P, "alpha")
        assert (env.repo / "a.py").read_text() == "A = 3\n"          # the work landed
        assert env.status() == "done"
        assert copy.is_dir() and still_running(proc)                 # the copy a process is in stayed
        ev = kept(env)
        assert ev["where"] == "landing" and ev["plan"] == P, ev
        assert ev["node"] == "alpha" and ev["card"] == env.card(), ev
        assert ev["worktree"] == str(copy) and ev["pids"] == [proc.pid] and ev["processes"] == 1, ev
        assert ev["message"] == "kept working copy, 1 process still running", ev
        assert branch_exists(env, branch)                            # kept with the copy, not deleted under it
    finally:
        reap(proc)


def test_a_factory_landing_keeps_the_copy_a_writer_appeared_in_after_the_sweep(env, monkeypatch):
    """The factory's own non-pull-request landing reaches the same removal site (`_lane_land` ->
    `_commit_owned_retry` -> `svc.commit_owned` -> `_finish_card_branch`). It sweeps the copy before the merge
    (`_end_leftover`), so a writer that appears in the window that sweep leaves - the case the code names - is
    what the guard is for: the copy is kept, `factory.kept_copy` carries the card, and the work still lands."""
    copy, _branch = sent(env)
    card = env.card()
    (copy / "a.py").write_text("A = 3\n")
    env.board.builder_ships(card)
    env.board.reviewer_approves(card)
    monkeypatch.setattr(env.factory, "_end_leftover", lambda *a, **k: {"ended": 0, "left": []})
    proc = spawn_sleep(copy)
    try:
        r = env.tick()
        assert "landed" in dids(r), r
        assert (env.repo / "a.py").read_text() == "A = 3\n"
        assert copy.is_dir() and still_running(proc)
        ev = kept(env)
        assert ev["where"] == "landing" and ev["node"] == "alpha" and ev["card"] == card, ev
        assert ev["worktree"] == str(copy) and ev["pids"] == [proc.pid] and ev["processes"] == 1, ev
    finally:
        reap(proc)
