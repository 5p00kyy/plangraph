"""Owner Send back on a card stopped in triage: the stop's question gets its answer on the card as a comment
(`OWNER ANSWER:`, author owner), and the card stays in triage with `needs_promote: true` — no `hermes kanban`
verb moves triage -> todo without a model (`specify` rewrites title/body with the auxiliary LLM), so the gap is
named in a plain error instead of being papered over. `factory.stop_question` exposes the newest stop question
(block / block-loop / gave-up) for the web card.

`_kanban`, `ov.kanban_lookup` and `ov.card_events` are monkeypatched: hermes is never called.

Adversarial: a triage card with no stop event (a human put it there) is refused as today, not answered; a `done`
card is still refused.
"""
import pytest

from plangraph import factory
from plangraph import overlays as ov


class _Node:
    def __init__(self, status="active", card="c1"):
        self.status, self._card = status, card

    def f(self, key):
        return self._card if key == "card" else ""


class _Plan:
    def __init__(self, node, board="plans"):
        self.nodes = {"alpha": node}
        self.meta = {"board": board}


class Kanban:
    """Records `_kanban` calls; returns (True, "") unless the verb is in `fail`."""

    def __init__(self):
        self.calls = []
        self.fail = set()

    def __call__(self, board, *args):
        self.calls.append([board, *args])
        if args[0] in self.fail:
            return False, f"cannot {args[0]}"
        return True, ""


class Journal:
    """Records the journal calls `_lane_send_back` makes."""

    def __init__(self):
        self.owner_actions = []
        self.emitted = []

    def owner_action(self, rel, nid, action, **kw):
        self.owner_actions.append({"node": nid, "action": action, **kw})

    def emit(self, kind, rel, actor, nid, **kw):
        self.emitted.append({"kind": kind, "node": nid, **kw})


def ev(kind, reason="", at=1, **extra):
    """A normalised `ov.card_events` row."""
    return {"id": at, "board": "plans", "card": "c1", "kind": kind, "raw_kind": kind, "run_id": None,
            "at": at, "reason": reason, "summary": "", **extra}


@pytest.fixture()
def env(monkeypatch):
    e = {"kanban": Kanban(), "journal": Journal(), "events": [], "status": "triage"}
    monkeypatch.setattr(factory, "_kanban", e["kanban"])
    monkeypatch.setattr(ov, "kanban_lookup", lambda cards: {c: {"status": e["status"], "board": "plans"} for c in cards})
    monkeypatch.setattr(ov, "card_events", lambda board, cards, since_id=0: list(e["events"]))
    monkeypatch.setattr(factory, "journal", e["journal"])
    return e


def send_back(e, note, status=None, events=None, plan_status="active"):
    if status is not None:
        e["status"] = status
    if events is not None:
        e["events"] = list(events)
    return factory._lane_send_back("Projects/Demo Plan/Plan.md", _Plan(_Node(status=plan_status), board="plans"),
                                   "alpha", note)


def test_a_stopped_triage_card_is_answered_not_promoted(env):
    # The worker's stop escalated to triage (block loop): the question is the newest stop event, the loop.
    env["events"] = [ev("blocked", "which colour?", at=1), ev("changes_requested", "round 1", at=2),
                     ev("routed_to_triage", "kept asking which colour", at=3)]
    r = send_back(env, "blue")
    assert r["ok"] is True and r["did"] == "answered" and r["card"] == "c1" and r["from_status"] == "triage", r
    assert r["needs_promote"] is True and r["question"]["kind"] == "routed_to_triage" \
        and r["question"]["reason"] == "kept asking which colour"
    assert "specify" in r["errors"][0] and "model" in r["errors"][0]      # the plain error names the gap
    # the answer goes on the card as a comment, author owner; nothing else is called, never `specify`
    assert env["kanban"].calls == [["plans", "comment", "c1", "OWNER ANSWER: blue", "--author", "owner"]]
    e = env["journal"].emitted[-1]
    assert e["kind"] == "factory.sent_back" and e["from_status"] == "triage" and e["did"] == "answered" \
        and e["needs_promote"] is True and e["note"] == "blue" and e["rounds"] == 1 and e["card"] == "c1", e
    a = env["journal"].owner_actions[-1]
    assert a["action"] == "changes" and a["reason"] == "blue" and a["card"] == "c1"
    # an empty note still answers, with the usual placeholder
    env["kanban"].calls.clear()
    assert send_back(env, "   ")["did"] == "answered"
    assert env["kanban"].calls == [["plans", "comment", "c1", "OWNER ANSWER: (sent back with no note)",
                                    "--author", "owner"]]


def test_a_triage_card_with_a_plain_block_is_answered(env):
    env["events"] = [ev("blocked", "which colour?", at=1)]
    r = send_back(env, "blue")
    assert r["ok"] is True and r["did"] == "answered" and r["needs_promote"] is True
    assert r["question"] == {"reason": "which colour?", "kind": "blocked", "at": 1}


def test_a_triage_card_with_no_stop_event_is_refused_as_today(env):
    # A human put the card in triage: no question on it, so nothing is answered and nothing is written.
    env["events"] = [ev("changes_requested", "round 1", at=1)]
    r = send_back(env, "blue")
    assert r["ok"] is False and r["did"] == "send back failed" and "triage" in r["errors"][0], r
    assert env["kanban"].calls == [] and env["journal"].emitted == [] and env["journal"].owner_actions == []


def test_a_done_card_is_still_refused(env):
    env["status"] = "done"
    r = send_back(env, "blue")
    assert r["ok"] is False and "done" in r["errors"][0], r
    assert env["kanban"].calls == [] and env["journal"].emitted == []


def test_a_failed_answer_comment_is_reported_and_not_journaled(env):
    env["events"] = [ev("blocked", "which colour?", at=1)]
    env["kanban"].fail.add("comment")
    r = send_back(env, "blue")
    assert r["ok"] is False and "cannot comment" in r["errors"][0] and r["from_status"] == "triage"
    assert env["journal"].emitted == [] and env["journal"].owner_actions == []


def test_stop_question_returns_the_newest_stop_event(env):
    env["events"] = [ev("blocked", "old question", at=1), ev("completed", at=2),
                     ev("gave_up", "gave up after three failures", at=3)]
    assert factory.stop_question("plans", "c1") == {"reason": "gave up after three failures", "kind": "gave_up",
                                                    "at": 3}
    env["events"] = [ev("gave_up", "first", at=1), ev("blocked", "second", at=2)]
    assert factory.stop_question("plans", "c1") == {"reason": "second", "kind": "blocked", "at": 2}
    env["events"] = [ev("blocked", "which colour?", at=1)]
    assert factory.stop_question("plans", "c1") == {"reason": "which colour?", "kind": "blocked", "at": 1}
    # non-question events (a crash carries no question) never answer
    env["events"] = [ev("review_requested", at=1), ev("changes_requested", "x", at=2), ev("crashed", at=3)]
    assert factory.stop_question("plans", "c1") is None
