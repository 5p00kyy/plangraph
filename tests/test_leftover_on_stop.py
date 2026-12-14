"""Acceptance proof: a card Kanban stopped, and an old-flow landing, end the processes they left running.

`_lane_done` and `_lane_land` end what a finished lane card left in its copy, but two paths missed it:
`_lane_raise_stop` (a blocked / gave_up / triage-routed card raised for the owner) and the old (non-lane)
flow's `_land` (merge, then `status:: done`). Both leave the worker that was building the card, or a shell it
started, sitting in a copy nobody will work in again.

What this file proves, with real processes (`sleep 300`) and the real /proc:

- a blocked card ends the worker Kanban recorded for it and the process left in its copy when the stop is
  raised, and ends nothing working elsewhere;
- the raise itself is unchanged (one `factory.raised` on the stop event) and the cleanup is journaled once,
  keyed on that same stop event;
- the cleanup runs once per stop event: a process opened in the copy after the stop survives a later tick;
- a stopped card that left nothing running journals no `factory.leftover_ended` at all;
- an old-flow landing ends the process left in the card's worktree once the merge has gone through, and still
  lands the node; an old-flow landing that left nothing behind journals no cleanup either.

The fixture plan, board, repo and card worktree come from `test_reconciler`; the real-process helpers from
`test_end_leftover`. Every process this file spawns is killed in a finally.
"""
from test_end_leftover import bind, gone, reap, spawn_sleep, still_running  # noqa: F401
from test_reconciler import P, env, sent  # noqa: F401  (env/sent are fixtures: `sent` is built on `env`)

# the node the fixtures build, and the shape `policy.decide` hands the landing
NODE = "alpha"
DECISION = {"tier": "T0", "action": "land", "reasons": []}


def stop(sent, kind="blocked", payload=None, status="blocked"):
    """Kanban stops the card: the event the raise is keyed on, and the status the tick sees."""
    card = sent.card()
    eid = sent.board.ev(card, kind, payload or {"kind": "needs_input", "reason": "which colour?"})
    sent.board.set(card, status)
    return card, eid


# --------------------------------------------------------------- a stopped card --
def test_a_stopped_card_ends_its_worker_and_what_it_left_in_its_copy(sent):
    """The failure, fixed: the card's recorded worker and the process left in its copy are both gone when the
    stop is raised, the process working elsewhere is untouched, and the raise is the one it always was."""
    card = sent.card()
    worker = spawn_sleep(sent.vault)        # the run Kanban still records for the card
    bind(sent, card, worker.pid)
    inside = spawn_sleep(sent.wt())         # a shell the worker left in the card's copy
    elsewhere = spawn_sleep(sent.vault)     # nothing to do with this card
    try:
        _, eid = stop(sent)
        assert [a["did"] for a in sent.tick()["actions"]] == ["raised"]
        assert gone(worker), "the card's recorded worker is still running"
        assert gone(inside), "the process left in the card's copy is still running"
        assert still_running(elsewhere), "a process working elsewhere was killed"
        raised = sent.kinds("factory.raised")[-1]
        assert raised["card"] == card and raised["what"] == "blocked" and raised["event"] == eid, raised
        assert "which colour?" in raised["reason"]
        ev = sent.kinds("factory.leftover_ended")[-1]
        assert ev["card"] == card and ev["event"] == eid, ev      # keyed on the stop event
        assert ev["ended"] == 2 and ev["left"] == [], ev
        assert ev["in_tree"] == [inside.pid] and [w["pid"] for w in ev["workers"]] == [worker.pid], ev
    finally:
        reap(worker, inside, elsewhere)


def test_the_stop_cleanup_runs_once_per_stop_event(sent):
    """Once per stop event, not once per tick: a card that waits for the owner keeps its copy, so a shell the
    owner opens in it after the stop is not SIGKILLed by a later tick, and no second cleanup is journaled."""
    first = spawn_sleep(sent.wt())
    try:
        stop(sent)
        assert [a["did"] for a in sent.tick()["actions"]] == ["raised"]
        assert gone(first)
        assert len(sent.kinds("factory.leftover_ended")) == 1
        later = spawn_sleep(sent.wt())      # opened in the held copy after the cleanup ran
        try:
            assert sent.tick()["actions"] == []
            assert still_running(later), "a later tick cleaned the same stop again"
            assert len(sent.kinds("factory.leftover_ended")) == 1
        finally:
            reap(later)
    finally:
        reap(first)


def test_a_stopped_card_that_left_nothing_journals_no_cleanup(sent):
    """Nothing to end means nothing to record: the raise is the only line the stop writes."""
    stop(sent, kind="gave_up", payload={"failures": 2, "error": "pid 9 exited"})
    assert [a["did"] for a in sent.tick()["actions"]] == ["raised"]
    assert sent.kinds("factory.leftover_ended") == []
    assert sent.tick()["actions"] == []
    assert sent.kinds("factory.leftover_ended") == []


# ------------------------------------------------------------- the old flow's landing --
def old_flow_landing(sent):
    """The builder's work in the card worktree, the plan back on the old (non-lane) flow, then the landing the
    old flow runs: `_land` merges and writes `status:: done`, with no lane pass anywhere near it."""
    (sent.wt() / "a.py").write_text("A = 3\n")
    sent.edit("flow: lane\n", "")
    return sent.factory._land(P, NODE, sent.card(), DECISION, {"summary": "s"}, {"verdict": "approve"})


def test_an_old_flow_landing_ends_the_process_left_in_the_card_worktree(sent):
    """The other miss: a card merged and marked done with its worker's shell still sitting in the copy it was
    merged from."""
    inside = spawn_sleep(sent.wt())
    try:
        out = old_flow_landing(sent)
        assert out["did"] == "landed", out
        assert sent.status() == "done", "the landing result changed"
        assert gone(inside), "the process left in the card's worktree is still running"
        ev = sent.kinds("factory.leftover_ended")[-1]
        assert ev["card"] == sent.card() and ev["ended"] == 1 and ev["left"] == [], ev
        assert ev["in_tree"] == [inside.pid] and ev["worktree"] == str(sent.wt()), ev
    finally:
        reap(inside)


def test_an_old_flow_landing_that_left_nothing_journals_no_cleanup(sent):
    """The same landing with nothing running: it lands exactly as before and writes no cleanup line."""
    out = old_flow_landing(sent)
    assert out["did"] == "landed", out
    assert sent.status() == "done"
    assert sent.kinds("factory.leftover_ended") == []
