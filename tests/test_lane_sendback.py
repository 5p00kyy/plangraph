"""Owner Send back on a `flow: lane` plan: the owner's note goes onto the SAME Kanban card as a comment and the card
goes back to its builder (p-lane: `reopen-review` is the out-of-run verb for a card sitting in `review`;
`request-changes` only works inside an active reviewer run). No new card. A card the reconciler blocked (round cap)
or raised (a worker stop) is unblocked with the note, and the round cap counts again from the send-back.

Fixtures come from test_reconciler (fixture sqlite board, real scratch repo, faked `hermes kanban` runner); this file
only adds the verbs Send back uses (comment / unblock / reopen-review) to the fake.
"""
import json

import pytest

from test_reconciler import P, FakeKanban, build, env, sent  # noqa: F401  (fixtures)

NOTE = "keep the old --verbose flag\nand add a test"


class Kanban(FakeKanban):
    """FakeKanban plus the verbs Send back uses, acting on the fixture board the way Kanban does."""

    def __init__(self, board):
        super().__init__(board)
        self.unblock_to = "ready"       # where `unblock` puts the card (Kanban resumes a block raised from review)
        self.fail = set()

    def __call__(self, *args, timeout=60, input=None):
        a = list(args)
        if a[:1] == ["--board"]:
            a = a[2:]
        if a[0] not in ("unblock", "reopen-review", "comment") or a[0] in self.fail:
            if a[0] in self.fail:
                self.calls.append({"args": list(args), "input": input})
                return type("R", (), {"returncode": 1, "stdout": "", "stderr": f"cannot {a[0]}"})()
            return super().__call__(*args, timeout=timeout, input=input)
        self.calls.append({"args": list(args), "input": input})
        card = a[1]
        if a[0] == "unblock":
            self.board.set(card, self.unblock_to)
            self.board.ev(card, "unblocked", {"status": self.unblock_to})
        elif a[0] == "reopen-review":
            self.board.set(card, "ready", "builder")
        return type("R", (), {"returncode": 0, "stdout": "", "stderr": ""})()


@pytest.fixture()
def lane(sent, monkeypatch):
    k = Kanban(sent.board)
    from plangraph import dispatch
    monkeypatch.setattr(dispatch, "_hermes", k)
    sent.k = k
    return sent


def _asks(env, c, n):
    for i in range(n):
        env.board.builder_ships(c)
        env.board.reviewer_asks(c, f"round {i + 1} fixes")


def _args(env, verb):
    return [c["args"] for c in env.k.calls if verb in c["args"][:3]]


def _text(args):
    return " ".join(args)


def test_review_card_goes_back_to_the_builder_with_the_note_as_a_comment(lane):
    c = lane.card()
    lane.board.builder_ships(c)                                     # in review with the reviewer
    r = lane.factory.send_back(P, "alpha", NOTE)
    assert r["ok"] is True and r["card"] == c and r["node"] == "alpha" and r["did"] == "sent back", r
    (args,) = _args(lane, "reopen-review")
    assert args[:4] == ["--board", "plans", "reopen-review", c] and f"--reason={NOTE}" in args
    assert not _args(lane, "create") and lane.card() == c           # no new card, the plan still points at this one
    assert lane.board.get(c) == ("ready", "builder")
    e = lane.kinds("factory.sent_back")[-1]
    assert e["card"] == c and e["node"] == "alpha" and e["note"] == NOTE and e["from_status"] == "review"
    a = lane.kinds("owner.action")[-1]
    assert a["action"] == "changes" and a["reason"] == NOTE


def test_sending_back_does_not_start_the_old_flow(lane, monkeypatch):
    lane.board.builder_ships(lane.card())
    monkeypatch.setattr(lane.factory, "_rework", lambda *a, **k: pytest.fail("old-flow rework"))
    from plangraph import dispatch
    monkeypatch.setattr(dispatch, "dispatch_review", lambda *a, **k: pytest.fail("old-flow lead card"))
    assert lane.factory.send_back(P, "alpha", "x")["ok"] is True
    assert not lane.kinds("factory.rework") and not _args(lane, "create")


def test_round_capped_card_is_unblocked_with_the_note_and_gets_more_rounds(lane):
    c = lane.card()
    _asks(lane, c, 3)                                               # three asks, default cap two
    assert [a["did"] for a in lane.tick()["actions"]] == ["round cap"]
    assert lane.board.get(c)[0] == "blocked"
    r = lane.factory.send_back(P, "alpha", NOTE)
    assert r["ok"] is True and r["card"] == c and r["from_status"] == "blocked"
    (args,) = _args(lane, "unblock")
    assert args[:4] == ["--board", "plans", "unblock", c] and f"--reason={NOTE}" in args
    assert not _args(lane, "reopen-review")                         # unblocked straight to ready: already with the builder
    assert lane.board.get(c)[0] == "ready"
    assert lane.kinds("factory.sent_back")[-1]["rounds"] == 3       # the rounds the reviewer had asked for so far
    # the same history must not block it again, and two more asks are within the cap...
    assert lane.tick()["actions"] == []
    _asks(lane, c, 2)
    assert lane.tick()["actions"] == []
    assert lane.stage()["stage"] != "stopped"
    # ...the third one since the send-back is over it
    _asks(lane, c, 1)
    r = lane.tick()
    assert [a["did"] for a in r["actions"]] == ["round cap"] and r["actions"][0]["rounds"] == 6
    cap = lane.kinds("factory.round_cap")[-1]
    assert cap["rounds"] == 6 and cap["counted"] == 3 and "3 times" in cap["reason"]
    assert lane.board.get(c)[0] == "blocked" and len(lane.kinds("factory.round_cap")) == 2


def test_round_cap_counts_from_the_latest_send_back(lane):
    c = lane.card()
    _asks(lane, c, 3)
    lane.tick()
    lane.factory.send_back(P, "alpha", "one")
    _asks(lane, c, 3)
    assert [a["did"] for a in lane.tick()["actions"]] == ["round cap"]
    lane.factory.send_back(P, "alpha", "two")
    _asks(lane, c, 2)
    assert lane.tick()["actions"] == []                             # 2 since the last send-back: within the cap


def test_card_the_worker_stopped_is_sendable_back_with_the_note(lane):
    c = lane.card()
    lane.board.ev(c, "blocked", {"kind": "needs_input", "reason": "which colour?"})
    lane.board.set(c, "blocked")
    assert [a["did"] for a in lane.tick()["actions"]] == ["raised"]
    r = lane.factory.send_back(P, "alpha", "blue")
    assert r["ok"] is True and r["from_status"] == "blocked"
    assert _args(lane, "unblock")[0][3] == c and "--reason=blue" in _args(lane, "unblock")[0]
    assert lane.stage()["stage"] != "stopped"


def test_a_block_that_resumes_in_review_is_reopened_for_the_builder(lane):
    c = lane.card()
    lane.board.ev(c, "blocked", {"kind": "needs_input", "reason": "?"})
    lane.board.set(c, "blocked")
    lane.k.unblock_to = "review"                                    # Kanban resumes a block raised from review
    r = lane.factory.send_back(P, "alpha", NOTE)
    assert r["ok"] is True
    assert [a[2] for a in _args(lane, "unblock") + _args(lane, "reopen-review")] == ["unblock", "reopen-review"]
    assert lane.board.get(c) == ("ready", "builder")


def test_a_card_the_builder_already_has_gets_the_note_as_a_comment_only(lane):
    c = lane.card()                                                 # running
    r = lane.factory.send_back(P, "alpha", "mind the tests")
    assert r["ok"] is True and r["did"] == "commented" and r["card"] == c
    (args,) = _args(lane, "comment")
    assert args[:4] == ["--board", "plans", "comment", c] and any("mind the tests" in x for x in args[4:])
    assert not _args(lane, "reopen-review") and not _args(lane, "unblock")
    assert lane.board.get(c)[0] == "running"
    assert lane.kinds("factory.sent_back")[-1]["from_status"] == "running"


def test_a_finished_card_cannot_be_reopened_and_nothing_is_written(lane):
    c = lane.card()
    lane.board.builder_ships(c)
    lane.board.reviewer_approves(c)
    lane.k.calls.clear()
    r = lane.factory.send_back(P, "alpha", NOTE)
    assert r["ok"] is False and "done" in r["errors"][0] and lane.k.calls == []
    assert not lane.kinds("factory.sent_back", "owner.action")
    assert lane.board.get(c)[0] == "done"


def test_a_failed_kanban_verb_is_reported_and_not_journaled(lane):
    c = lane.card()
    lane.board.builder_ships(c)
    lane.k.fail.add("reopen-review")
    r = lane.factory.send_back(P, "alpha", NOTE)
    assert r["ok"] is False and "cannot reopen-review" in r["errors"][0]
    assert not lane.kinds("factory.sent_back") and lane.board.get(c)[0] == "review"


def test_unblock_failure_leaves_the_card_blocked_and_the_cap_unchanged(lane):
    c = lane.card()
    _asks(lane, c, 3)
    lane.tick()
    lane.k.fail.add("unblock")
    assert lane.factory.send_back(P, "alpha", NOTE)["ok"] is False
    assert not lane.kinds("factory.sent_back") and lane.board.get(c)[0] == "blocked"


def test_a_held_card_is_not_unblocked_by_a_send_back(lane):
    c = lane.card()
    lane.board.set(c, "blocked")                                    # held until sent: no stop event on it
    r = lane.factory.send_back(P, "alpha", "x")
    assert r["ok"] is False and "held" in r["errors"][0] and lane.k.calls == [] and lane.board.get(c)[0] == "blocked"


def test_unknown_node_no_card_and_a_triage_card(lane):
    with pytest.raises(KeyError):
        lane.factory.send_back(P, "nope", "x")
    r = lane.factory.send_back(P, "beta", "x")                      # beta has not been sent: no card
    assert r["ok"] is False and "no ticket" in r["errors"][0]
    c = lane.card()
    lane.board.set(c, "triage")
    r = lane.factory.send_back(P, "alpha", "x")
    assert r["ok"] is False and "triage" in r["errors"][0] and lane.k.calls == []


def test_an_empty_note_still_returns_the_card(lane):
    c = lane.card()
    lane.board.builder_ships(c)
    assert lane.factory.send_back(P, "alpha", "  ")["ok"] is True
    assert "--reason=(sent back with no note)" in _args(lane, "reopen-review")[0]


def test_a_note_that_starts_with_a_dash_stays_one_argument(lane):
    lane.board.builder_ships(lane.card())
    lane.factory.send_back(P, "alpha", "--force it")
    assert "--reason=--force it" in _args(lane, "reopen-review")[0]


def test_old_flow_plans_keep_their_send_back(lane, monkeypatch):
    lane.edit("flow: lane\n", "")
    seen = []
    monkeypatch.setattr(lane.factory, "_lane_send_back", lambda *a, **k: pytest.fail("lane path on an old-flow plan"))
    monkeypatch.setattr(lane.factory, "_rework", lambda *a, **k: seen.append(k.get("reason_by")) or {"node": "alpha"})
    lane.edit("autonomy: auto", "autonomy: off")
    assert lane.factory.send_back(P, "alpha", "x")["ok"] is True and seen == ["owner"]


def test_the_api_reaches_the_lane_path(lane):
    from fastapi.testclient import TestClient
    from plangraph import api
    import sqlite3                              # the API runs the handler in another thread: let the fake board follow
    db = lane.board.con.execute("pragma database_list").fetchone()[2]
    lane.board.con = sqlite3.connect(db, check_same_thread=False)
    lane.board.builder_ships(lane.card())
    r = TestClient(api.app, client=("127.0.0.1", 50000)).post(
        "/api/send-back", json={"path": P, "node": "alpha", "reason": NOTE})
    assert r.status_code == 200 and r.json()["ok"] is True and r.json()["did"] == "sent back", r.text
    assert json.dumps(_args(lane, "reopen-review")[0]).count("reopen-review") == 1
