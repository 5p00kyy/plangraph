"""Rework, the review hand-off and the round counter all follow the card's role.

`_rework` sends the rework card to the profile that carries the role the card's send froze
(`card_role` -> `roles.carrier_profile`), and `_lane_send_back` puts the card back on that same
profile: a task sent on 'designer' is fixed by designer's profile, never by the plan's builder.

`_lane_done` judges the hand-off by the card's role too. The profile that built the card is its
role's carrier, so a designer card approved by designer is a self-review even when the hand-off
named no implementer and the plan's `assignee:` is the builder. The reviewer is the one chosen for
that card: one reviewer reviews every role, the plan's `reviewer_light:` for a T0 hand-off
and its `reviewer:` otherwise -- the tier logic of `dispatch.light_reviewer`, unchanged. A card
whose send froze a reviewer keeps it (its `card.dispatched.reviewer`); the same choice picks the
reviewer a stray `review` card is reassigned to.

The round counter is kept per card per role name, as `factory.role_rounds(rel, card)` ->
{role name: rounds}: the shape the reroute node reads.

The adversarial case the plan names: a card on 'designer' that fails review twice is sent back to
designer's profile both times, never to the builder.
"""
import json

import pytest

from plangraph import dispatch, factory, journal, roles, settings

from test_factory import Env, FIXES, did
from test_reconciler import P, FakeKanban, env  # noqa: F401  (fixtures)

NOTE = "the heading is wrong\nand add a test"


# ------------------------------------------------------------------ fixtures --
def _designer_profile(home):
    """A stand-in Hermes profile for the designer role."""
    d = home / "profiles" / "plangraph-designer"
    d.mkdir(parents=True, exist_ok=True)
    (d / "config.yaml").write_text("model: {default: d, provider: lan}\n")


def rows(designer="plangraph-designer"):
    """Settings > Roles: the builder, plus the designer row."""
    settings.save_roles([
        {"name": "builder", "purpose": settings.BUILDER_PURPOSE,
         "carrier": {"kind": "hermes", "profile": "builder"}},
        {"name": "designer", "purpose": "Designs the screens.",
         "carrier": {"kind": "hermes", "profile": designer}},
    ])


class Kanban(FakeKanban):
    """FakeKanban plus the verbs Send back uses, acting the way Kanban acts.

    `reopen-review` restores the implementer the hand-off named (the real one reads it from the
    `review_requested` event) and leaves the assignee alone when the hand-off named none -- which is
    how a card sent on a role comes back to the reviewer unless the factory says otherwise.
    """

    def __init__(self, board):
        super().__init__(board)
        self.unblock_to = "ready"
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
            self.board.set(card, "ready", self._implementer(card) or None)
        return type("R", (), {"returncode": 0, "stdout": "", "stderr": ""})()

    def _implementer(self, card) -> str:
        row = self.board.con.execute(
            "select payload from task_events where task_id=? and kind='review_requested' order by id desc limit 1",
            (card,)).fetchone()
        return str((json.loads(row[0]) if row else {}).get("implementer") or "").strip()


def _sent(env, monkeypatch, role=""):
    """The reconciler's lane env with this file's Kanban fake: alpha sent (on `role` when given), running."""
    k = Kanban(env.board)
    monkeypatch.setattr(dispatch, "_hermes", k)
    env.k = k
    if role:
        rows()
        _designer_profile(env.repo.parent / "hermes")
        env.edit("id:: alpha\n", f"id:: alpha\nrole:: {role}\n")
    r = env.tick()
    assert [a["did"] for a in r["actions"]] == ["sent"], r
    env.board.set(env.card(), "running")
    env.k.calls.clear()
    return env


@pytest.fixture()
def lane(env, monkeypatch):
    """Alpha was sent on the builder role and is running."""
    return _sent(env, monkeypatch)


@pytest.fixture()
def designer(env, monkeypatch):
    """The same, with a 'designer' row in Settings and alpha's plan line naming it."""
    return _sent(env, monkeypatch, role="designer")


def _handoff(env, card, implementer=None, reviewer="reviewer"):
    """The card's hand-off as Kanban records it: `implementer` is the profile that asked for the review,
    absent when the request named none (the assignee then stays whoever holds the card)."""
    rid = env.board.run(card, "review_requested", "built", profile=implementer or reviewer)
    payload = {"summary": "built"}
    if implementer:
        payload["implementer"] = implementer
    env.board.ev(card, "review_requested", payload, run=rid)
    env.board.set(card, "review", reviewer)


def _calls(env):
    """The fake `hermes kanban` calls of either env: the reconciler's `k`, the old flow's `created`."""
    return env.k.calls if hasattr(env, "k") else env.created


def _args(env, verb):
    return [c["args"] for c in _calls(env) if verb in c["args"][:3]]


def _assignees(env):
    """`--assignee` of every BUILD card the fake CLI created (a review card is the reviewer's own run)."""
    return [a[a.index("--assignee") + 1] for a in _args(env, "create") if not a[3].startswith("Review:")]


# ----------------------------------------------- owner Send back (lane flow) --
def test_a_designer_cards_send_back_goes_back_to_designer(designer):
    """The card comes back to the role's profile, not to the reviewer that held it or the plan's builder."""
    c = designer.card()
    _handoff(designer, c)                                  # named no implementer
    r = designer.factory.send_back(P, "alpha", NOTE)
    assert r["ok"] is True and r["did"] == "sent back" and r["to"] == "plangraph-designer", r
    assert designer.board.get(c) == ("ready", "plangraph-designer")
    (args,) = _args(designer, "assign")
    assert args[:5] == ["--board", "plans", "assign", c, "plangraph-designer"]
    e = designer.kinds("factory.sent_back")[-1]
    assert e["card"] == c and e["from_status"] == "review" and e["to"] == "plangraph-designer"
    re_ = designer.kinds("factory.reassigned")[-1]
    assert re_["card"] == c and re_["from_profile"] == "reviewer" and re_["to"] == "plangraph-designer"
    assert not _args(designer, "create") and designer.card() == c          # no new card


def test_a_designer_card_that_fails_review_twice_is_never_sent_back_to_the_builder(designer):
    """The adversarial case the plan names: two review rounds on the designer card, both send-backs to
    designer's profile -- never to the builder."""
    c = designer.card()
    for _round in (1, 2):
        designer.board.set(c, "running")
        _handoff(designer, c)
        r = designer.factory.send_back(P, "alpha", NOTE)
        assert r["ok"] is True and r["to"] == "plangraph-designer", r
        assert designer.board.get(c) == ("ready", "plangraph-designer")
    targets = [a[4] for a in _args(designer, "assign")]
    assert targets == ["plangraph-designer", "plangraph-designer"]
    assert "builder" not in targets
    assert [e["to"] for e in designer.kinds("factory.sent_back")] == ["plangraph-designer"] * 2


def test_a_builder_cards_send_back_is_left_where_the_hand_off_put_it(lane):
    """No role row is in play: the reopen restores the builder's own hand-off, so nothing is assigned."""
    c = lane.card()
    _handoff(lane, c, implementer="builder")
    r = lane.factory.send_back(P, "alpha", NOTE)
    assert r["ok"] is True and r["to"] == "builder", r
    assert lane.board.get(c) == ("ready", "builder")
    assert not _args(lane, "assign")


def test_a_running_card_keeps_its_worker(designer):
    """A card a worker is running is only commented on: `assign` refuses a running card, and it has the card."""
    c = designer.card()
    designer.board.set(c, "running", "someone-else")
    r = designer.factory.send_back(P, "alpha", "mind the tests")
    assert r["ok"] is True and r["did"] == "commented" and r["to"] == "plangraph-designer", r
    assert not _args(designer, "assign")
    assert designer.board.get(c) == ("running", "someone-else")


def test_an_assign_that_fails_is_reported_and_the_send_back_still_journals(designer):
    """The card moved and the note is on it: the result says where it really is, and the send back is recorded."""
    c = designer.card()
    _handoff(designer, c)
    designer.k.fail.add("assign")
    r = designer.factory.send_back(P, "alpha", NOTE)
    assert r["ok"] is True and r["did"] == "sent back" and r["to"] == "plangraph-designer", r
    assert r["errors"] and "not plangraph-designer" in r["errors"][0]
    assert designer.kinds("factory.sent_back")[-1]["to"] == "plangraph-designer"


# --------------------------------------------------- the review hand-off --
def test_a_designer_card_approved_by_designer_is_raised_as_a_self_review(designer):
    """The card's builder is its ROLE's carrier, so the designer's own sign-off is a self-review even when
    the hand-off named no implementer and the plan's `assignee:` is the builder."""
    c = designer.card()
    _handoff(designer, c)
    designer.board.reviewer_approves(c, profile="plangraph-designer")
    r = designer.tick()
    raised = [a for a in r["actions"] if a["did"] == "raised"]
    assert raised and raised[0]["kind"] == "self_review", r
    assert "role 'designer'" in raised[0]["reason"]
    assert designer.status() != "done" and not designer.kinds("factory.landed")


def test_a_card_with_no_frozen_reviewer_goes_to_the_reviewer_chosen_for_it(env, monkeypatch):
    """A card whose entry named no reviewer (an older version's, or a hand-made one) is handed to the
    reviewer this release chooses for it now: the plan's quick reviewer for a T0 hand-off."""
    monkeypatch.setattr(dispatch, "handoff_tier", lambda rel, nid: "T0")
    env.edit("reviewer: reviewer", "reviewer: reviewer\nreviewer_light: quick")
    env.edit('accept:: run: grep -q "A = 3" a.py\n', 'accept:: run: grep -q "A = 3" a.py\ncard:: t_hand\n')
    env.board.add("t_hand", "review", "builder")
    journal.emit("card.dispatched", P, "dispatch", "alpha", card="t_hand", profile="builder", flow="lane")
    r = env.tick()
    assert [(a["did"], a.get("to")) for a in r["actions"]] == [("reassigned", "quick")], r
    assert env.board.get("t_hand") == ("review", "quick")


# ------------------------------------------------------- the round counter --
def test_the_round_counter_is_kept_per_card_per_role_name(designer):
    """Two review rounds on the designer card: {role name: rounds}, the shape the reroute node reads."""
    c = designer.card()
    assert factory.role_rounds(P, c) == {}
    for _round in (1, 2):
        designer.board.set(c, "running")
        designer.board.builder_ships(c)
        designer.board.reviewer_asks(c, "another round")
        designer.tick()
    assert factory.role_rounds(P, c) == {"designer": 2}


def test_the_round_counter_is_keyed_by_the_role_the_card_went_out_on(lane):
    c = lane.card()
    lane.board.builder_ships(c)
    lane.board.reviewer_asks(c)
    lane.tick()
    assert factory.role_rounds(P, c) == {"builder": 1}


def test_the_round_counter_is_empty_for_a_card_nobody_asked_changes_on(lane):
    assert factory.role_rounds(P, lane.card()) == {}
    assert factory.role_rounds(P, "t_never_sent") == {}


# ------------------------------------------------------- rework (old flow) --
def _designer_plan(env, meta="", card="t_build1"):
    """test_factory's one-task plan with `role:: designer` on the task. `card=None` leaves the card:: line
    out, so the send is what makes the card (and freezes the role on it)."""
    env.write_plan(meta=meta)
    p = env.vault / env.plan
    text = p.read_text().replace("id:: ship\n", "id:: ship\nrole:: designer\n")
    if card is None:
        text = text.replace("card:: t_build1\n", "")
    p.write_text(text)


def _entry(env, card):
    return {e["card"]: e for e in journal.read_entries(env.plan, kinds=["card.dispatched"])}.get(card, {})


@pytest.fixture()
def factory_env(tmp_path, monkeypatch):
    """The old-flow env (test_factory's Env) with a 'designer' row in Settings."""
    e = Env(tmp_path, monkeypatch)
    rows()
    _designer_profile(tmp_path / "hermes")
    return e


def test_a_designer_card_that_fails_review_twice_is_reworked_to_designer(factory_env):
    """The adversarial case on the old flow's rework path: both rework cards go to designer's profile."""
    env = factory_env
    _designer_plan(env, meta="lead_rounds: 3\n", card=None)
    sent = dispatch.dispatch(env.plan, "game", "builder", nodes=["ship"], dry_run=False, auto=True)
    assert not sent["errors"] and len(sent["created"]) == 1, sent
    card = sent["created"][0]["card"]
    assert sent["created"][0]["profile"] == "plangraph-designer"          # the send went to the role
    assert factory.card_role(env.plan, card).name == "designer"
    env.build_done(card)
    assert did(factory.tick(env.plan)) == ["verified", "review requested"]
    for rnd in (2, 3):
        env.reviewer_says(FIXES)
        r = factory.tick(env.plan)
        assert r["actions"][-1]["did"] == "rework", r
        env.built(f"X = {rnd}\n")
        assert did(factory.tick(env.plan)) == ["verified", "review requested"]
    assert _assignees(env) == ["plangraph-designer"] * 3     # the send and both reworks, never the builder
    assert len(journal.read_entries(env.plan, kinds=["factory.rework"])) == 2


def test_a_rework_follows_the_cards_role_not_the_profile_its_entry_recorded(factory_env):
    """`_rework` reads the card's role (`card_role`), not the `profile` its dispatch entry carries."""
    env = factory_env
    _designer_plan(env)
    journal.card_dispatched(env.plan, "ship", "t_build1", profile="builder",
                            sent_role=roles.Role(name="designer", purpose="Designs the screens.",
                                                 carrier={"kind": "hermes", "profile": "plangraph-designer"}))
    r = factory._rework(env.plan, "ship", ["1. src/ship.py: set X = 3"], reason_by="reviewer")
    assert r["did"] == "rework", r
    assert _assignees(env) == ["plangraph-designer"]
    assert _entry(env, r["card"])["task_role"] == "designer"
