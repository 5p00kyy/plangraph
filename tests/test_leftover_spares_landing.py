"""Acceptance proof: the leftover sweep spares a landing that is running in the card's copy.

The failure: a card reached `done` while a landing was running in its copy - the script that pushed the
branch and was waiting on the pull request, with the copy as its working directory. The sweep that ends
what a finished card left behind found it by working directory and SIGTERMed it, twice in one day. A
landing is not a leftover, so `_end_in_tree` now leaves alone a `git push`, a `gh` command and anything
holding the repo's landing lock, with the processes in the copy that share their tree.

What this file proves, with real child processes and the real /proc:

- the `git push` and the shell that started it are left running, and the pids are named under `spared`;
- an ordinary process working in the copy is still ended, and a process outside the copy is not touched;
- a `gh` command, and a process holding the repo's landing lock, are spared the same way;
- a `git` command that is not a push is a leftover like any other;
- a finished card's sweep journals the spared pids in `factory.leftover_ended`, beside the count ended;
- the worker Kanban recorded for the card is still stopped, whatever it is running.

A stand-in is a program named `git` (or `gh`) whose first argument is `push` (or `pr`): `exec -a` renames
argv[0], which is exactly what /proc/<pid>/cmdline shows, and a stdin nobody writes to keeps it alive without
doing anything. The fixture plan, board and card worktree come from `test_reconciler`; the real-process
helpers from `test_end_leftover`. Every process this file spawns is killed in a finally.
"""
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

from plangraph import factory
from test_end_leftover import bind, gone, reap, send_and_finish, spawn_sleep, still_running  # noqa: F401
from test_reconciler import env  # noqa: F401  (env is a fixture)

HOLDER = """
import fcntl, sys, time
fh = open(sys.argv[1], "a")
fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
time.sleep(300)
"""


# ------------------------------------------------------------------ real processes --
def in_copy(copy, want, limit=10.0):
    """The pids working in `copy`, once at least `want` of them are there: a script's child takes a moment to
    appear, and the sweep must not run before it does."""
    end = time.monotonic() + limit
    while time.monotonic() < end:
        pids = factory.procs_in(copy)
        if len(pids) >= want:
            return pids
        time.sleep(0.05)
    raise AssertionError(f"only {factory.procs_in(copy)} working in {copy}")


def pid_of(copy, cmd):
    """The pid whose /proc cmdline is exactly `cmd` (0 when there is none)."""
    return next((p for p in factory.procs_in(copy) if factory._PROC.cmdline(p) == cmd), 0)


def gone_by_pid(pid, limit=6.0):
    """True once `pid` is dead (or a zombie), waiting up to `limit` for it."""
    end = time.monotonic() + limit
    while time.monotonic() < end and factory._PROC.alive(pid):
        time.sleep(0.05)
    return not factory._PROC.alive(pid)


def alive_by_pid(pid, limit=0.5):
    """True when `pid` is still alive `limit` seconds later: nothing signalled it."""
    end = time.monotonic() + limit
    while time.monotonic() < end and factory._PROC.alive(pid):
        time.sleep(0.05)
    return factory._PROC.alive(pid)


def spawn_landing(copy, argv0="git", first="push"):
    """A landing running in `copy`: a shell script in the copy that starts a stand-in and waits for it, the way
    a landing script runs `git push` and waits on the pull request.

    The stand-in is a program named `argv0` whose first argument is `first` (`exec -a` renames argv[0], which
    is exactly what /proc/<pid>/cmdline shows) reading a stdin nobody writes, so it blocks and stays alive
    without doing anything. `<&0` is what keeps that stdin: bash sends a background job's stdin to /dev/null
    otherwise, and the stand-in would exit at once. Returns the script's process and the script's path (the
    caller removes it once the stand-in is up, see `landing_in`)."""
    script = Path(copy) / f"landing-{argv0}-{first}.sh"
    script.write_text(f"#!/bin/bash\nexec -a {argv0} grep {first} <&0 &\nwait\n")
    return subprocess.Popen(["bash", str(script)], cwd=str(copy), stdin=subprocess.PIPE), script


def spawn_lock_holder(copy, lock):
    """A process working in `copy` and holding `lock` (the repo's landing lock) the way `LandingLock` holds it:
    an flock on the lock file, then it waits. Returns its process, once the lock reads as held."""
    lock.parent.mkdir(parents=True, exist_ok=True)
    script = Path(copy) / "hold.py"
    script.write_text(HOLDER)
    p = subprocess.Popen([sys.executable, str(script), str(lock)], cwd=str(copy))
    end = time.monotonic() + 10.0
    while time.monotonic() < end:
        if p.pid in factory._landing_lock_holders(str(copy)):
            return p
        time.sleep(0.05)
    raise AssertionError("the holder never took the landing lock")


def clear(copy):
    """Kill whatever is still working in `copy`: a script's stand-in does not die with the script, so the test
    has to end it itself."""
    for pid in factory.procs_in(copy):
        try:
            os.kill(pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError, ValueError):
            pass


def landing_in(copy, argv0="git", first="push"):
    """The landing a test just started: (the script's process, the stand-in's pid, the script's pid).

    The script is removed once its stand-in is up: bash reads it through the open fd, so removing it does not
    disturb the landing, and the copy is left holding no file of the test's own (a card's own verify reads an
    untracked file as the task's change)."""
    proc, script = spawn_landing(copy, argv0, first)
    in_copy(copy, 2)
    stand_in = pid_of(copy, f"{argv0} {first}")
    assert stand_in, f"the {argv0} {first} stand-in never showed up"
    shell = factory._PROC.ppid(stand_in)
    assert shell and shell in factory.procs_in(copy), f"the stand-in's parent {shell} is not in the copy"
    script.unlink(missing_ok=True)
    return proc, stand_in, shell


# ------------------------------------------------------------------ the finding --
def test_a_landing_in_the_copy_is_spared_with_the_shell_that_started_it(tmp_path):
    """The finding, fixed: the `git push` and the shell that started it are left running, an ordinary process
    working in the copy is still ended, and a process working outside the copy is not touched."""
    copy, elsewhere = tmp_path / "copy", tmp_path / "elsewhere"
    copy.mkdir()
    elsewhere.mkdir()
    landing = ordinary = outside = None
    try:
        landing, git, shell = landing_in(copy)
        ordinary = spawn_sleep(copy)
        outside = spawn_sleep(elsewhere)
        in_copy(copy, 3)
        out = factory._end_in_tree(str(copy))
        assert out["spared"] == sorted([shell, git]), out
        assert out["ended"] == [ordinary.pid] and out["left"] == [], out
        assert alive_by_pid(shell) and alive_by_pid(git), "the landing was ended"
        assert gone(ordinary), "an ordinary process in the copy was spared"
        assert still_running(outside), "a process working outside the copy was touched"
    finally:
        reap(landing, ordinary, outside)
        clear(copy)


def test_a_gh_command_in_the_copy_is_spared(tmp_path):
    """The other half of a landing's wait: a `gh` command is spared too, and the shell it runs in with it."""
    copy = tmp_path / "copy"
    copy.mkdir()
    landing = ordinary = None
    try:
        landing, gh, shell = landing_in(copy, "gh", "pr")
        ordinary = spawn_sleep(copy)
        in_copy(copy, 3)
        out = factory._end_in_tree(str(copy))
        assert out["spared"] == sorted([shell, gh]), out
        assert out["ended"] == [ordinary.pid], out
        assert alive_by_pid(gh) and gone(ordinary)
    finally:
        reap(landing, ordinary)
        clear(copy)


def test_a_git_command_that_is_not_a_push_is_still_ended(tmp_path):
    """The rule is `git push`, not `git`: a stand-in named git doing something else is a leftover like any
    other process in the copy, and so is the shell that started it."""
    copy = tmp_path / "copy"
    copy.mkdir()
    landing = None
    try:
        landing, git, shell = landing_in(copy, "git", "status")
        out = factory._end_in_tree(str(copy))
        assert out["spared"] == [], out
        assert sorted(out["ended"]) == sorted([shell, git]), out
        assert gone_by_pid(git) and gone_by_pid(shell)
    finally:
        reap(landing)
        clear(copy)


def test_a_process_holding_the_repo_landing_lock_is_spared(tmp_path, monkeypatch):
    """A landing need not look like one: a process holding the repo's landing lock is spared and named, while
    an ordinary process beside it in the copy is ended."""
    monkeypatch.setenv("PLANGRAPH_JOURNAL_DIR", str(tmp_path / "j"))
    copy = tmp_path / "copy"
    copy.mkdir()
    holder = ordinary = None
    try:
        lock = factory.repo_lock_file(factory.repo_of_checkout(str(copy)))
        holder = spawn_lock_holder(copy, lock)
        ordinary = spawn_sleep(copy)
        in_copy(copy, 2)
        out = factory._end_in_tree(str(copy))
        assert out["spared"] == [holder.pid] and out["ended"] == [ordinary.pid], out
        assert still_running(holder), "the landing lock's holder was ended"
        assert gone(ordinary)
    finally:
        reap(holder, ordinary)
        clear(copy)


def test_a_lock_that_nobody_holds_spares_nothing(tmp_path, monkeypatch):
    """The control for the test above: the lock file existing is not the lock being held, so a copy whose repo
    has a lock file on disk still has its ordinary processes ended."""
    monkeypatch.setenv("PLANGRAPH_JOURNAL_DIR", str(tmp_path / "j"))
    copy = tmp_path / "copy"
    copy.mkdir()
    lock = factory.repo_lock_file(factory.repo_of_checkout(str(copy)))
    lock.parent.mkdir(parents=True, exist_ok=True)
    lock.write_text("")
    ordinary = None
    try:
        ordinary = spawn_sleep(copy)
        in_copy(copy, 1)
        out = factory._end_in_tree(str(copy))
        assert out["spared"] == [] and out["ended"] == [ordinary.pid], out
        assert gone(ordinary)
    finally:
        reap(ordinary)
        clear(copy)


# ------------------------------------------------------------------ the card's own path --
def test_a_finished_card_spares_the_landing_and_journals_the_pids(env):
    """The whole path (`_lane_done`): the card finishes with a landing working in its copy, the landing is left
    running, the ordinary process in the copy is ended, and `factory.leftover_ended` names the spared pids
    beside the count ended."""
    card = send_and_finish(env)
    wt = env.wt()
    landing = ordinary = outside = None
    try:
        landing, git, shell = landing_in(wt)
        ordinary = spawn_sleep(wt)
        outside = spawn_sleep(env.vault)
        in_copy(wt, 3)
        dids = [a["did"] for a in env.tick()["actions"]]
        assert "landed" in dids, dids
        assert alive_by_pid(shell) and alive_by_pid(git), "the landing was ended"
        assert gone(ordinary), "an ordinary process in the copy was spared"
        assert still_running(outside), "a process working outside the copy was touched"
        ev = env.kinds("factory.leftover_ended")[-1]
        assert ev["card"] == card and ev["worktree"] == str(wt), ev
        assert ev["spared"] == sorted([shell, git]), ev
        assert ev["ended"] == 1 and ev["in_tree"] == [ordinary.pid] and ev["left"] == [], ev
    finally:
        reap(landing, ordinary, outside)
        clear(wt)


def test_the_worker_the_card_recorded_is_still_ended(env):
    """The boundary: the sweep spares a landing it finds by working directory, but the worker Kanban recorded
    for the card is stopped whatever it is running - here the `git push` stand-in itself, which the sweep
    would otherwise have spared."""
    card = send_and_finish(env)
    wt = env.wt()
    landing = None
    try:
        landing, git, _shell = landing_in(wt)
        bind(env, card, git)                      # Kanban recorded the stand-in as the run's worker
        assert "landed" in [a["did"] for a in env.tick()["actions"]]
        assert gone_by_pid(git), "the card's recorded worker is still running"
        ev = env.kinds("factory.leftover_ended")[-1]
        assert [w["pid"] for w in ev["workers"]] == [git], ev
        assert ev["workers"][0]["result"] in ("terminated", "killed"), ev
    finally:
        reap(landing)
        clear(wt)
