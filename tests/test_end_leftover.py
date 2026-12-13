"""Acceptance proof for the finding: a finished card left its processes running.

The failure: a card reached `done` (or landed, or was held for the owner) and the
`kanban_worker_client` that built it - and whatever shell it had started in the card's
working copy - kept running. Nothing in the factory ever stopped them, so they held the
copy, kept writing to it, and piled up across a long run.

What this file proves, with real processes (`sleep 300` is exactly the leftover) and the
real /proc:

- when a card reaches done, the workers Kanban recorded for it (`task_runs.worker_pid`
  plus the `worker_bound` agent pid, through the existing `_stop_workers`) are stopped;
- every process whose /proc/<pid>/cwd resolves inside the card's working copy is ended
  too: SIGTERM, then SIGKILL after 5 s (`factory._end_in_tree`);
- a process working somewhere else is not touched;
- the count ended is journaled as `factory.leftover_ended`, once per card per finish (keyed on the
  finish hand-off event): a card that waits several ticks for the owner is cleaned up on the first
  tick and not again, so a shell opened in the held copy afterwards survives;
- a copy named `wt-1` does not match a process in `wt-10` (resolved paths, never a string
  prefix), and the factory never signals its own pid or its parent.

`factory._PROC` is left real here on purpose: the point of the finding is a real process
in a real copy. Every process this file spawns is killed in a finally.
"""
import os
import subprocess
import time

from test_reconciler import env  # noqa: F401  (env is a fixture)

TERM_GRACE = 6.0          # the factory's own SIGTERM -> 5 s -> SIGKILL, with a little room


def spawn_sleep(cwd):
    """A real process in a real directory: the thing a finished card leaves behind."""
    return subprocess.Popen(["sleep", "300"], cwd=str(cwd))


def gone(proc, limit=TERM_GRACE):
    """True once the process is dead (reaped or a zombie), waiting up to `limit` for it."""
    end = time.monotonic() + limit
    while time.monotonic() < end:
        if proc.poll() is not None:
            return True
        time.sleep(0.05)
    return proc.poll() is not None


def still_running(proc, limit=0.5):
    """True when the process is alive `limit` seconds later: nothing signalled it."""
    end = time.monotonic() + limit
    while time.monotonic() < end:
        if proc.poll() is not None:
            return False
        time.sleep(0.05)
    return True


def reap(*procs):
    for p in procs:
        if p is not None and p.poll() is None:
            p.kill()
            p.wait(timeout=10)


def bind(env, card, submitter, agent=None):
    """The run Kanban keeps while a card's worker is claimed: the submitter pid from the run row and, with
    `agent`, the `worker_bound` event pid - both with the spawn fingerprint the factory verifies before it
    signals. Written the way the pause tests write it. `submitter=None` is a run whose pid Kanban already
    cleared: only the agent is left."""
    fp = env.factory._Proc().fingerprint(submitter) if submitter else None
    con = env.board.con
    cur = con.execute("insert into task_runs(task_id,profile,status,started_at,worker_pid,worker_started_at) "
                      "values (?,?,?,?,?,?)", (card, "builder", "running", 1, submitter, fp))
    con.commit()
    if agent:
        env.board.ev(card, "worker_bound", {"pid": agent, "claim_lock": "h:1",
                                            "started_at": env.factory._Proc().fingerprint(agent)},
                     run=cur.lastrowid)
    return cur.lastrowid


def spawn_agent(cwd):
    """A process that looks like the gateway's agent: `exec -a` renames argv[0], which is exactly what
    /proc/<pid>/cmdline shows, and that is what `_stop_worker` checks an agent pid against."""
    from plangraph import factory
    return subprocess.Popen(["bash", "-c", f"exec -a {factory._AGENT_CMD} sleep 300"], cwd=str(cwd))


def send_and_finish(env, autonomy_off=False):
    """Alpha sent, built, reviewed and approved: the card is in `done` with a real worktree."""
    assert [(a["did"], a["node"]) for a in env.tick()["actions"]] == [("sent", "alpha")], env.tick()
    card = env.card()
    env.board.set(card, "running")
    (env.wt() / "a.py").write_text("A = 3\n")          # the landing check will pass
    env.board.builder_ships(card)
    env.board.reviewer_approves(card)
    if autonomy_off:
        env.edit("autonomy: auto", "autonomy: off")
    return card


# ------------------------------------------------------------------ the finding --
def test_a_finished_card_ends_its_workers_and_what_it_left_in_its_copy(env):
    """The failure, fixed: the card's recorded worker and the process left in its copy are both gone, and the
    process working somewhere else is untouched."""
    card = send_and_finish(env)
    submitter = spawn_sleep(env.vault)      # the worker Kanban still records as running
    inside = spawn_sleep(env.wt())          # a shell it left in the card's copy
    elsewhere = spawn_sleep(env.vault)      # nothing to do with this card
    bind(env, card, submitter.pid)
    try:
        dids = [a["did"] for a in env.tick()["actions"]]
        assert "landed" in dids, dids                       # the card reaches its end (auto: landed)
        assert gone(submitter), "the card's recorded worker is still running"
        assert gone(inside), "the process left in the card's copy is still running"
        assert still_running(elsewhere), "a process working elsewhere was killed"
        ev = env.kinds("factory.leftover_ended")[-1]
        assert ev["card"] == card and ev["ended"] == 2, ev
        assert sorted(ev["in_tree"]) == [inside.pid] and ev["left"] == [], ev
    finally:
        reap(submitter, inside, elsewhere)


def test_a_done_card_is_cleaned_up_and_journaled_once(env):
    """A card that waits for the owner (autonomy off: nothing lands) is cleaned up on the tick it is judged,
    and the next tick finds nothing left to do - one journal line, not one per tick."""
    card = send_and_finish(env, autonomy_off=True)
    inside = spawn_sleep(env.wt())
    try:
        assert env.tick()["actions"] == []                  # autonomy off: the factory lands nothing
        assert env.status() != "done"
        assert gone(inside), "the process left in the card's copy is still running"
        assert len(env.kinds("factory.leftover_ended")) == 1
        assert env.tick()["actions"] == []
        assert len(env.kinds("factory.leftover_ended")) == 1, "the cleanup was journaled again"
        assert card == env.card()
    finally:
        reap(inside)


def test_a_process_opened_after_the_cleanup_survives_the_next_tick(env):
    """Once per finish, not once per tick: a card that waits for the owner keeps its copy, so a shell or a dev
    server the owner opens in it to look at the work is not SIGKILLed by a later tick, and no second
    `factory.leftover_ended` is journaled. `_lane_done` runs on every tick while the card sits in Kanban
    `done` (autonomy off, or a tier that holds it for the owner), which is the bug this guards."""
    card = send_and_finish(env, autonomy_off=True)
    first = spawn_sleep(env.wt())
    try:
        assert env.tick()["actions"] == []                  # the finish tick: the leftover is ended
        assert gone(first)
        assert len(env.kinds("factory.leftover_ended")) == 1
        assert env.board.get(card)[0] == "done", "the card left the lane; the second tick would prove nothing"
        later = spawn_sleep(env.wt())                       # opened in the held copy after the cleanup ran
        try:
            assert env.tick()["actions"] == []
            assert still_running(later), "a later tick killed a process opened after the cleanup"
            assert len(env.kinds("factory.leftover_ended")) == 1, "the cleanup ran again"
        finally:
            reap(later)
    finally:
        reap(first)


def test_a_finish_that_left_nothing_behind_is_still_marked_cleaned(env):
    """The marker must be written even when nothing was running: the journal event keyed on the finish is what
    tells the next tick the copy has already been cleaned. Without it the tick rescans and ends whatever the
    owner opened in between - so a card that left nothing is still cleaned up once."""
    card = send_and_finish(env, autonomy_off=True)
    assert env.tick()["actions"] == []
    evs = env.kinds("factory.leftover_ended")
    assert len(evs) == 1 and evs[0]["ended"] == 0, evs
    assert evs[0]["event"] > 0, evs[0]                      # keyed on the finish hand-off event
    later = spawn_sleep(env.wt())
    try:
        assert env.board.get(card)[0] == "done"
        assert env.tick()["actions"] == []
        assert still_running(later), "a tick after the cleanup killed a process in the copy it had cleaned"
        assert len(env.kinds("factory.leftover_ended")) == 1
    finally:
        reap(later)


def test_the_agent_pid_kanban_recorded_is_ended_too(env):
    """The other half of `_card_workers`: the agent pid from the card's `worker_bound` event, on a run whose
    own worker pid Kanban already cleared - the shape the long run left behind."""
    card = send_and_finish(env)
    agent = spawn_agent(env.vault)
    bind(env, card, None, agent.pid)
    try:
        assert "landed" in [a["did"] for a in env.tick()["actions"]]
        assert gone(agent), "the card's recorded agent is still running"
        assert env.kinds("factory.leftover_ended")[-1]["ended"] == 1
    finally:
        reap(agent)


# ------------------------------------------------------------- the copy, not a prefix --
def test_a_copy_named_wt_1_does_not_match_a_process_in_wt_10(tmp_path):
    """Resolved paths, never a string prefix: `wt-1` is not `wt-10`."""
    from plangraph import factory
    (tmp_path / "wt-1").mkdir()
    (tmp_path / "wt-10").mkdir()
    p10 = spawn_sleep(tmp_path / "wt-10")
    try:
        assert p10.pid not in factory._procs_in(str(tmp_path / "wt-1"))
        assert p10.pid in factory._procs_in(str(tmp_path / "wt-10"))
        assert factory._procs_in("") == [] and factory._procs_in(str(tmp_path / "nope")) == []
    finally:
        reap(p10)


def test_the_factory_never_signals_itself_or_its_parent():
    """A finished card must not take the factory down with its leftovers: this process and its parent are
    never in the set, even when their own working directory is the one being emptied."""
    from plangraph import factory
    here = factory._procs_in(os.getcwd())
    assert os.getpid() not in here and os.getppid() not in here and 1 not in here


def test_a_process_that_ignores_sigterm_is_killed_after_the_five_second_grace(tmp_path):
    """The escalation, on a real process: SIGTERM first, SIGKILL once the 5 s grace is up."""
    import sys

    from plangraph import factory
    copy = tmp_path / "copy"
    copy.mkdir()
    proc = subprocess.Popen([sys.executable, "-c",
                             "import signal, time\nsignal.signal(signal.SIGTERM, signal.SIG_IGN)\ntime.sleep(300)\n"],
                            cwd=str(copy))
    try:
        time.sleep(0.5)                          # let it install the handler before anything signals it
        started = time.monotonic()
        out = factory._end_in_tree(str(copy))
        took = time.monotonic() - started
        assert out["ended"] == [proc.pid] and out["left"] == [], out
        assert gone(proc, 1.0)
        assert 4.5 <= took <= 8.0, f"the grace was {took:.1f}s, not the 5s SIGTERM-then-KILL one"
    finally:
        reap(proc)


def test_another_uids_process_in_the_copy_is_left_alone(tmp_path, monkeypatch):
    """Only this uid's processes: a copy can hold a process the factory has no business signalling, and it is
    neither signalled nor counted."""
    from plangraph import factory
    copy = tmp_path / "copy"
    copy.mkdir()
    proc = spawn_sleep(copy)
    try:
        assert factory._procs_in(str(copy)) == [proc.pid]
        real = factory._PROC.uid
        monkeypatch.setattr(factory._PROC, "uid", lambda pid: 99999 if pid == proc.pid else real(pid))
        assert factory._procs_in(str(copy)) == []
        assert factory._end_in_tree(str(copy)) == {"pids": [], "ended": [], "left": []}
        assert still_running(proc)
    finally:
        reap(proc)


def test_a_real_process_in_a_real_copy_is_found(tmp_path):
    """The reader itself: a process is matched on its working directory, so a process in the copy is found
    when the copy is scanned and not when one of the copy's own subdirectories is."""
    from plangraph import factory
    copy = tmp_path / "copy"
    copy.mkdir()
    proc = spawn_sleep(copy)
    try:
        assert factory._procs_in(str(copy)) == [proc.pid]
        assert factory._procs_in(str(copy / "sub")) == []      # the copy's subdirectory is not the copy
    finally:
        reap(proc)
