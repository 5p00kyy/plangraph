"""The stall check counts activity, not just file writes: a card in `review` status, or one held by the plan's
reviewer or light reviewer, is never judged, and the clock resets on the card's newest Kanban event that is not a
`heartbeat` - while a builder that only heartbeats for the limit with an unchanged worktree is still parked.

Harness: the reconciler's lane env (a fixture Kanban board + a scratch git repo, see test_reconciler.py). The
Kanban events these tests write carry explicit epoch timestamps (`_ev_at`), the way the real board writes them:
the fixture's own `Board.ev` stamps a synthetic counter that would read as ancient activity and reset nothing.
"""
import time

import pytest

from test_light_reviewer import _light_profile
from test_reconciler import _progress, env, sent  # noqa: F401  (fixtures)


def _ev_at(board, card, kind, ts):
    """A task_events row with an explicit created_at (epoch seconds), the way the real board writes them."""
    board.con.execute("insert into task_events(task_id, run_id, kind, payload, created_at) values (?, NULL, ?, NULL, ?)",
                      (card, kind, int(ts)))
    board.con.commit()


# ------------------------------------------------------------- who is judged --
def test_a_card_in_review_status_is_never_judged(sent):
    # the worktree has stood still for 40 minutes, but the card is in review: a review run writes no files
    c = sent.card()
    fp = sent.factory._tree_fingerprint(str(sent.wt()))["id"]
    _progress(sent, c, fp, 40 * 60)
    sent.board.builder_ships(c)                            # handed to the plan's reviewer
    r = sent.tick()
    assert r["actions"] == [] and not sent.kinds("card.stalled")
    assert sent.board.get(c)[0] == "review"                # untouched, not parked


def test_a_running_card_held_by_the_reviewer_is_never_judged(sent):
    # a reviewer's run keeps the card `running` (Kanban claims it like any run): judging it would park the
    # reviewer mid-run, because a review never changes a file
    c = sent.card()
    fp = sent.factory._tree_fingerprint(str(sent.wt()))["id"]
    _progress(sent, c, fp, 40 * 60)
    sent.board.set(c, assignee="reviewer")
    r = sent.tick()
    assert r["actions"] == [] and not sent.kinds("card.stalled")
    assert sent.board.get(c) == ("running", "reviewer")    # untouched, not parked


@pytest.fixture()
def light_sent(sent):
    """The sent env whose plan also names a light reviewer, with the stand-in profile present."""
    from plangraph import registry
    _light_profile(registry.HERMES)
    sent.edit("reviewer: reviewer", "reviewer: reviewer\nreviewer_light: sonnet")
    return sent


def test_a_running_card_held_by_the_light_reviewer_is_never_judged(light_sent):
    c = light_sent.card()
    fp = light_sent.factory._tree_fingerprint(str(light_sent.wt()))["id"]
    _progress(light_sent, c, fp, 40 * 60)
    light_sent.board.set(c, assignee="sonnet")
    r = light_sent.tick()
    assert r["actions"] == [] and not light_sent.kinds("card.stalled")
    assert light_sent.board.get(c) == ("running", "sonnet")


def test_a_builder_is_still_judged_when_a_light_reviewer_exists(light_sent):
    # the skip is the reviewer's, not the plan's: the builder's own stalled run is parked as always
    c = light_sent.card()
    fp = light_sent.factory._tree_fingerprint(str(light_sent.wt()))["id"]
    _progress(light_sent, c, fp, 40 * 60)
    r = light_sent.tick()
    assert [a["did"] for a in r["actions"]] == ["stalled"], r
    assert light_sent.kinds("card.stalled")[-1]["blocked"] is False


# ---------------------------------------------------------- what resets clock --
def test_fresh_worker_activity_resets_the_clock(sent):
    # the worktree has stood still for 40 minutes, but the worker commented 5 minutes ago: it is doing
    # something, so the clock runs from the comment, not from the last file write
    c = sent.card()
    fp = sent.factory._tree_fingerprint(str(sent.wt()))["id"]
    _progress(sent, c, fp, 40 * 60)
    _ev_at(sent.board, c, "commented", time.time() - 5 * 60)
    r = sent.tick()
    assert r["actions"] == [] and not sent.kinds("card.stalled")
    assert sent.board.get(c)[0] == "running"


def test_a_fresh_run_resets_the_clock(sent):
    # the work is old but the task was re-sent 10 minutes ago: the run working on it just started, and a
    # builder re-running its tests on finished work is not idle
    c = sent.card()
    fp = sent.factory._tree_fingerprint(str(sent.wt()))["id"]
    _progress(sent, c, fp, 40 * 60)
    _ev_at(sent.board, c, "worker_bound", time.time() - 10 * 60)
    r = sent.tick()
    assert r["actions"] == [] and not sent.kinds("card.stalled")


def test_heartbeats_alone_do_not_reset_the_clock(sent):
    # a builder that only sends heartbeats for the limit with an unchanged worktree must still be parked:
    # heartbeats prove a live process, not progress, so the clock still runs from the last file write
    c = sent.card()
    fp = sent.factory._tree_fingerprint(str(sent.wt()))["id"]
    _progress(sent, c, fp, 40 * 60)
    for ago in (35, 25, 15, 5):
        _ev_at(sent.board, c, "heartbeat", time.time() - ago * 60)
    r = sent.tick()
    assert [a["did"] for a in r["actions"]] == ["stalled"], r
    a = r["actions"][0]
    assert a["node"] == "alpha" and a["card"] == c and a["blocked"] is False
    assert a["minutes"] >= 30                             # from the worktree, not from the last heartbeat
    assert sent.kinds("card.stalled")[-1]["minutes"] >= 30