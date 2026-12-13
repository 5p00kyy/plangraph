"""A task that failed two review rounds on one role moves to another role (the plan's `reroute` node).

`factory.reroute` reads the rounds a card burned on the role its send froze (`factory.role_rounds`),
picks another role -- a different carrier profile, a `max_size` at least the task's size, the builder
first when the failing role is not the builder -- and then either applies the `role::` edit itself
(`autonomy: auto`, journalled as `factory.reroute` with both role names) or writes a proposal through
proposals.py for the owner (off, shadow, and auto when a gate fires). The task is then sent fresh: the card
goes to the new role's profile and a fresh `card.dispatched` freezes the new role snapshot, so the new
role's round count starts at zero.

A proposed move is settled the same way, later: while the proposal is open the card is held (blocked, so
the role that just failed it twice cannot take it a third time), accepting it sends the task fresh on the
role the proposal set, and dropping it leaves the card held for the owner.

With no row that fits, the card is held with the reason "failed 2 rounds on <role>, no other role fits".

Adversarial: under `autonomy: off` the edit is never applied directly -- the plan file is untouched, the
card is not moved, and only a proposal exists.
"""
import pytest

from plangraph import dispatch, factory, journal, proposals, settings

from test_reconciler import P, FakeKanban, env  # noqa: F401  (fixtures)

DESIGNER = "plangraph-designer"


def _row(name, profile, size="L"):
    """One Settings > Roles row."""
    return {"name": name, "purpose": f"{name} work.", "max_size": size,
            "carrier": {"kind": "hermes", "profile": profile}}


def _builder_row():
    return {"name": "builder", "purpose": settings.BUILDER_PURPOSE,
            "carrier": {"kind": "hermes", "profile": "builder"}}


def _profile(home, name):
    """A stand-in Hermes profile."""
    d = home / "profiles" / name
    d.mkdir(parents=True, exist_ok=True)
    (d / "config.yaml").write_text("model: {default: m, provider: lan}\n")


class Kanban(FakeKanban):
    """FakeKanban plus `fail` (one verb fails the way the real CLI would) and `unblock`.

    `unblock` returns a blocked card to `ready`, which is what Kanban does and what an accepted reroute
    proposal needs (`factory._reroute_unblock`).
    """

    def __init__(self, board):
        super().__init__(board)
        self.fail = set()

    def __call__(self, *args, timeout=60, input=None):
        a = list(args)
        if a[:1] == ["--board"]:
            a = a[2:]
        if a[0] in self.fail:
            self.calls.append({"args": list(args), "input": input})
            return type("R", (), {"returncode": 1, "stdout": "", "stderr": f"cannot {a[0]}"})()
        if a[0] == "unblock":
            self.calls.append({"args": list(args), "input": input})
            self.board.set(a[1], "ready")
            self.board.ev(a[1], "unblocked", {"status": "ready"})
            return type("R", (), {"returncode": 0, "stdout": "", "stderr": ""})()
        return super().__call__(*args, timeout=timeout, input=input)


def _setup(env, monkeypatch, rows, role="", profiles=()):
    """Settings > Roles saved, the profiles made, alpha sent on `role` and running."""
    k = Kanban(env.board)
    monkeypatch.setattr(dispatch, "_hermes", k)
    env.k = k
    settings.save_roles(rows)
    for p in profiles:
        _profile(env.repo.parent / "hermes", p)
    if role:
        env.edit("id:: alpha\n", f"id:: alpha\nrole:: {role}\n")
    r = env.tick()
    assert [a["did"] for a in r["actions"]] == ["sent"], r
    env.board.set(env.card(), "running")
    env.k.calls.clear()
    return env


@pytest.fixture()
def designer(env, monkeypatch):
    """Alpha sent on the 'designer' role, carried by its own profile, running."""
    return _setup(env, monkeypatch, [_builder_row(), _row("designer", DESIGNER)], role="designer",
                  profiles=[DESIGNER])


def _two_rounds(env, card):
    """Two real review rounds on the card, each journaled by a tick: the state the trigger reads.

    The pass that journals the second answer still reads the count from before it (the reconciler's Index
    is built at the top of the pass), so the move happens on the next tick, not this one. The card comes
    back to the profile that carries its role (the fixture hands a `changes` card to the builder).
    """
    for _ in (1, 2):
        env.board.set(card, "running")
        env.board.builder_ships(card)
        env.board.reviewer_asks(card, "another round")
        assert env.tick()["actions"] == []
    assert env.factory.role_rounds(P, card) == {env.factory.card_role(P, card).name: 2}
    env.board.set(card, "ready", env.factory.card_role_profile(P, card) or None)
    return card


# ------------------------------------------------------------- the trigger --
def test_the_tick_moves_a_card_that_failed_twice_on_its_role(designer):
    """Two review rounds on the designer card: the next pass moves it to the builder and sends it fresh."""
    c = _two_rounds(designer, designer.card())
    r = designer.tick()
    assert [a["did"] for a in r["actions"]] == ["rerouted"], r
    assert r["actions"][0]["from_role"] == "designer" and r["actions"][0]["to_role"] == "builder"
    assert designer.plan().nodes["alpha"].f("role").strip() == "builder"
    assert designer.board.get(c) == ("ready", "builder")
    assert designer.factory.card_role(P, c).name == "builder"
    assert designer.factory.reroute_rounds(P, c) == ("builder", 0)
    assert designer.tick()["actions"] == []            # once: the fresh snapshot is the marker


def test_one_round_is_not_enough(designer):
    c = designer.card()
    designer.board.set(c, "running")
    designer.board.builder_ships(c)
    designer.board.reviewer_asks(c, "another round")
    designer.tick()
    assert designer.factory.role_rounds(P, c) == {"designer": 1}
    r = designer.factory.reroute(P, "alpha")
    assert r["did"] == "no reroute" and r["rounds"] == 1 and "1 of 2" in r["why"], r
    assert designer.plan().nodes["alpha"].f("role").strip() == "designer"
    assert not designer.kinds("factory.reroute") and proposals.list_proposals(P) == []


def test_a_card_is_moved_once_per_role(designer):
    """Asked twice, the card is moved once: the fresh snapshot is the second answer's input."""
    c = _two_rounds(designer, designer.card())
    assert designer.factory.reroute(P, "alpha")["did"] == "rerouted"
    again = designer.factory.reroute(P, "alpha")
    assert again["did"] == "no reroute" and again["from_role"] == "builder", again
    assert len(designer.kinds("factory.reroute")) == 1 and len(designer.k.verbs("assign")) == 1
    assert designer.factory.card_role(P, c).name == "builder"


# --------------------------------------------------- autonomy: auto (applies) --
def test_auto_moves_the_task_and_journals_both_role_names(designer):
    c = _two_rounds(designer, designer.card())
    r = designer.factory.reroute(P, "alpha")
    assert r["did"] == "rerouted" and r["applied"] is True and r["mode"] == "auto", r
    assert r["from_role"] == "designer" and r["to_role"] == "builder" and r["rounds"] == 2
    assert "role:: builder" in (designer.vault / P).read_text()
    assert designer.plan().nodes["alpha"].f("role").strip() == "builder"
    e = designer.kinds("factory.reroute")[-1]
    assert e["card"] == c and e["from_role"] == "designer" and e["to_role"] == "builder"
    assert e["rounds"] == 2 and e["applied"] is True and e["mode"] == "auto" and not e.get("held")


def test_the_task_is_sent_fresh_on_the_new_role(designer):
    """The card goes to the new role's profile and a fresh `card.dispatched` freezes the new snapshot."""
    c = _two_rounds(designer, designer.card())
    assert designer.factory.card_role(P, c).name == "designer"
    designer.factory.reroute(P, "alpha")
    assert designer.board.get(c) == ("ready", "builder")
    (args,) = designer.k.verbs("assign")
    assert args[:5] == ["--board", "plans", "assign", c, "builder"]
    e = designer.kinds("factory.reassigned")[-1]
    assert e["card"] == c and e["from_profile"] == DESIGNER and e["to"] == "builder"
    assert designer.factory.card_role(P, c).name == "builder"
    assert designer.factory.card_role_profile(P, c) == "builder"
    assert designer.factory.role_rounds(P, c) == {"designer": 2}       # the new role starts at zero
    assert designer.factory.reroute_rounds(P, c) == ("builder", 0)
    fresh = designer.kinds("card.dispatched")[-1]
    assert fresh["card"] == c and fresh["task_role"] == "builder" and fresh["flow"] == "lane"
    assert fresh["reroute"] is True and fresh["reroute_from"] == "designer"
    assert fresh["role_snapshot"]["name"] == "builder"


def test_an_assign_that_fails_is_reported_and_the_move_still_journals(designer):
    """The card did not move: the result says where it really is, and the move is still recorded."""
    c = _two_rounds(designer, designer.card())
    designer.k.fail.add("assign")
    r = designer.factory.reroute(P, "alpha")
    assert r["did"] == "rerouted" and r["errors"] and "not builder" in r["errors"][0], r
    assert designer.kinds("factory.reroute")[-1]["errors"]
    assert designer.factory.card_role(P, c).name == "builder"          # the snapshot still records the move


# ----------------------------------------------- autonomy: off (proposes only) --
def test_under_autonomy_off_the_edit_is_never_applied(designer):
    """Adversarial: off proposes and stops there -- no plan edit, no card move, no fresh snapshot.

    The card is held (blocked) while the proposal is open: the role that just failed it twice must not take
    it a third time before the owner decides.
    """
    c = _two_rounds(designer, designer.card())
    designer.edit("autonomy: auto", "autonomy: off")
    r = designer.factory.reroute(P, "alpha")
    assert r["did"] == "proposed" and r["applied"] is False and r["to_role"] == "builder", r
    text = (designer.vault / P).read_text()
    assert "role:: designer" in text and "role:: builder" not in text
    assert designer.plan().nodes["alpha"].f("role").strip() == "designer"
    assert designer.board.get(c) == ("blocked", DESIGNER)      # held, never left for the failing worker
    assert not designer.k.verbs("assign") and not designer.k.verbs("unblock")
    assert [e["card"] for e in designer.kinds("card.dispatched")] == [c]      # the send, and nothing else
    assert designer.factory.card_role(P, c).name == "designer"
    items = proposals.list_proposals(P)
    assert len(items) == 1 and items[0]["id"] == r["proposal"] and items[0]["status"] == "open"
    assert items[0]["ops"] == [{"op": "set", "node": "alpha", "field": "role", "value": "builder"}]
    assert items[0]["actor"] == "factory"
    e = designer.kinds("factory.reroute")[-1]
    assert e["applied"] is False and e["proposal"] == r["proposal"] and e["to_role"] == "builder"
    assert e["waiting"] is True and not e["held"] and e["blocked"] is True
    args = designer.k.verbs("block")[-1]
    assert args[:3] == ["--board", "plans", "block"] and c in args and "needs_input" in args
    assert r["proposal"] in " ".join(args)                     # the block names the proposal it waits on


def test_under_autonomy_shadow_the_edit_is_only_a_proposal(designer):
    """Shadow decides but never writes: the same proposal as off."""
    designer.edit("autonomy: auto", "autonomy: shadow")
    c = _two_rounds(designer, designer.card())
    r = designer.factory.reroute(P, "alpha")
    assert r["did"] == "proposed" and r["mode"] == "shadow", r
    assert "role:: designer" in (designer.vault / P).read_text()
    assert [i["id"] for i in proposals.list_proposals(P)] == [r["proposal"]]
    assert designer.board.get(c) == ("blocked", DESIGNER)


# ------------------------------------- the proposal the owner decides (the wait) --
def _proposed(env):
    """Two rounds, then autonomy off and one tick: the reroute is a proposal and the card waits on it."""
    c = _two_rounds(env, env.card())
    env.edit("autonomy: auto", "autonomy: off")
    r = env.tick()
    assert [a["did"] for a in r["actions"]] == ["proposed"], r
    return c, r["actions"][0]


def test_the_card_waits_while_the_proposal_is_open(designer):
    """Off: the tick proposes, blocks the card for the owner, and sends nothing to either role."""
    c, a = _proposed(designer)
    assert a["blocked"] is True and a["to_role"] == "builder" and a["proposal"], a
    assert designer.board.get(c) == ("blocked", DESIGNER)
    assert not designer.k.verbs("assign") and not designer.k.verbs("unblock")
    assert [e["card"] for e in designer.kinds("card.dispatched")] == [c]
    assert designer.factory.card_role(P, c).name == "designer"
    assert designer.factory.reroute_rounds(P, c) == ("designer", 2)
    assert [x["did"] for x in designer.tick()["actions"]] == ["raised"]   # the owner is told it waits
    assert len(designer.kinds("factory.reroute")) == 1                    # the wait is recorded once


def test_a_card_the_owner_starts_again_is_not_blocked_twice(designer):
    """The owner puts the card back in front of its worker: the lead records the wait, but does not block a
    second time -- Kanban routes a repeat block of the same kind to triage, and the owner's own action stands
    (the same way an owner Send back starts the round cap again). The pass reports nothing: the round cap is
    what a further failed round gets."""
    c, a = _proposed(designer)
    designer.board.set(c, "ready", DESIGNER)             # Kanban's Start, or an unblock by hand
    designer.k.calls.clear()
    r = designer.tick()
    assert r["actions"] == [], r
    assert designer.board.get(c) == ("ready", DESIGNER)  # the owner's action stands
    assert not designer.k.verbs("block") and not designer.k.verbs("assign")
    e = designer.kinds("factory.reroute")[-1]
    assert e["waiting"] is True and not e["held"] and e["proposal"] == a["proposal"]
    assert e["restarted"] is True                        # the one record of the owner's own action
    assert designer.factory.card_role(P, c).name == "designer"


def test_a_restarted_card_is_recorded_once_and_then_left_to_the_round_cap(designer):
    """The wait is recorded once, never once per tick, and the round cap still stops a further failed round.

    A ready card whose proposal is open is the owner's: the lead notes it once, then leaves the card alone.
    So the journal stops growing, and a third round on the failing role is stopped by the round cap the same
    way a plan with no reroute at all stops it.
    """
    c, a = _proposed(designer)
    designer.board.set(c, "ready", DESIGNER)
    designer.k.calls.clear()
    for _ in range(4):
        assert designer.tick()["actions"] == []              # nothing left to say, tick after tick
    assert designer.factory.reroute_rounds(P, c) == ("designer", 2)
    assert len(designer.kinds("factory.reroute")) == 2       # the proposal, and the one record
    assert not designer.k.verbs("block") and not designer.k.verbs("assign")
    assert designer.board.get(c) == ("ready", DESIGNER)      # the owner's action stands
    designer.board.set(c, "running", DESIGNER)               # a third failed round on the same role
    designer.board.builder_ships(c)
    designer.board.reviewer_asks(c, "a third round")
    r = designer.tick()
    assert [x["did"] for x in r["actions"]] == ["round cap"], r
    assert "round cap" in " ".join(designer.k.verbs("block")[0])   # the cap's block, never a second hold
    assert len(designer.kinds("factory.reroute")) == 2             # the reroute said nothing more
    assert [x["did"] for x in designer.tick()["actions"]] == []    # and it stays said


def test_an_accepted_proposal_after_the_owner_restarted_the_card_still_sends_it(designer):
    """The one record of the owner's restart does not eat the decision: accepting still sends the task fresh."""
    c, a = _proposed(designer)
    designer.board.set(c, "ready", DESIGNER)
    designer.tick()                                          # the restart is recorded
    designer.k.calls.clear()
    proposals.accept(P, a["proposal"])
    r = designer.tick()
    assert [x["did"] for x in r["actions"]] == ["rerouted"], r
    assert designer.board.get(c) == ("ready", "builder")
    assert designer.factory.card_role(P, c).name == "builder"
    assert designer.factory.reroute_rounds(P, c) == ("builder", 0)
    assert not designer.k.verbs("unblock")                   # the owner's card was not blocked to begin with
    assert designer.kinds("card.dispatched")[-1]["role_snapshot"]["name"] == "builder"


def test_accepting_the_proposal_sends_the_task_fresh(designer):
    """The owner accepts: the next tick unblocks the card and sends it fresh on the new role."""
    c, a = _proposed(designer)
    proposals.accept(P, a["proposal"])
    assert designer.plan().nodes["alpha"].f("role").strip() == "builder"
    r = designer.tick()
    assert [x["did"] for x in r["actions"]] == ["rerouted"], r
    assert designer.board.get(c) == ("ready", "builder")
    assert designer.k.verbs("assign")[0][:5] == ["--board", "plans", "assign", c, "builder"]
    assert designer.k.verbs("unblock")[0][:4] == ["--board", "plans", "unblock", c]
    assert designer.factory.card_role(P, c).name == "builder"
    assert designer.factory.card_role_profile(P, c) == "builder"
    assert designer.factory.reroute_rounds(P, c) == ("builder", 0)        # the new role starts at zero
    fresh = designer.kinds("card.dispatched")[-1]
    assert fresh["card"] == c and fresh["task_role"] == "builder" and fresh["flow"] == "lane"
    assert fresh["reroute"] is True and fresh["reroute_from"] == "designer"
    assert fresh["role_snapshot"]["name"] == "builder"
    e = designer.kinds("factory.reroute")[-1]
    assert e["applied"] is True and e["via"] == "proposal" and e["proposal"] == a["proposal"]
    assert e["unblocked"] is True and e["to_role"] == "builder" and not e.get("held")
    assert designer.tick()["actions"] == []               # once: the fresh snapshot is the marker


def test_a_dropped_proposal_leaves_the_card_held(designer):
    """The owner drops it: no move, no send, and the card stays held for them."""
    c, a = _proposed(designer)
    proposals.drop(P, a["proposal"], "not that role")
    r = designer.tick()
    assert [x["did"] for x in r["actions"]] == ["held"], r
    assert r["actions"][0]["blocked"] is False            # it is already held: nothing new to block
    assert designer.plan().nodes["alpha"].f("role").strip() == "designer"
    assert designer.factory.card_role(P, c).name == "designer"
    assert not designer.k.verbs("assign") and not designer.k.verbs("unblock")
    assert designer.board.get(c)[0] == "blocked"
    e = designer.kinds("factory.reroute")[-1]
    assert e["held"] is True and e["refused"] == "dropped" and e["proposal"] == a["proposal"]
    assert [x["did"] for x in designer.tick()["actions"]] == ["raised"]   # still the owner's


def test_a_gated_auto_move_waits_for_the_owner_and_then_sends(designer, monkeypatch):
    """Auto, but the edit is gated: the lead proposes, the card waits, and accepting sends it fresh."""
    c = _two_rounds(designer, designer.card())

    def gated(rel, ops, **kw):
        p = proposals.create(rel, ops, reason=kw.get("reason", ""), actor=kw.get("actor", "factory"),
                             source="factory")
        return {"applied": False, "proposal": p, "gates": ["it edits finished work: 'alpha' is done"]}

    monkeypatch.setattr(designer.service, "apply_or_propose", gated)
    r = designer.tick()
    assert [a["did"] for a in r["actions"]] == ["proposed"], r
    a = r["actions"][0]
    assert a["gates"] == ["it edits finished work: 'alpha' is done"] and a["blocked"] is True, a
    assert designer.board.get(c) == ("blocked", DESIGNER)
    proposals.accept(P, a["proposal"])
    assert [x["did"] for x in designer.tick()["actions"]] == ["rerouted"]
    assert designer.board.get(c) == ("ready", "builder")
    assert designer.factory.card_role(P, c).name == "builder"
    assert designer.factory.reroute_rounds(P, c) == ("builder", 0)


# ------------------------------------------------------------- picking a role --
def test_the_builder_is_preferred_when_the_failing_role_is_not_the_builder(env, monkeypatch):
    """'painter' is listed before the builder and would fit too: designer failed, so the builder wins."""
    e = _setup(env, monkeypatch,
               [_row("painter", "plangraph-painter"), _row("designer", DESIGNER), _builder_row()],
               role="designer", profiles=[DESIGNER, "plangraph-painter"])
    c = _two_rounds(e, e.card())
    r = e.factory.reroute(P, "alpha")
    assert r["did"] == "rerouted" and r["to_role"] == "builder", r
    assert e.board.get(c) == ("ready", "builder")
    assert e.plan().nodes["alpha"].f("role").strip() == "builder"


def test_a_role_carried_by_the_reviewer_profile_is_no_move(env, monkeypatch):
    """The plan's reviewer reviews every role: a row it carries would sign off its own work, so it is skipped."""
    e = _setup(env, monkeypatch, [_builder_row(), _row("checker", "reviewer")])
    c = _two_rounds(e, e.card())                    # a builder card that failed twice
    r = e.factory.reroute(P, "alpha")
    assert r["did"] == "held" and r["from_role"] == "builder", r
    assert "reviewer must not be the builder profile" in e.kinds("factory.reroute")[-1]["skipped"][0]
    assert e.board.get(c)[0] == "blocked"


# ------------------------------------------------------------- held (nothing fits) --
def test_a_role_carried_by_the_same_profile_is_no_move(env, monkeypatch):
    """The only other row is carried by the profile that already failed the task: the card is held."""
    e = _setup(env, monkeypatch, [_builder_row(), _row("painter", "builder")])
    c = _two_rounds(e, e.card())                    # a builder card that failed twice
    r = e.factory.reroute(P, "alpha")
    assert r["did"] == "held" and r["from_role"] == "builder" and r["blocked"] is True, r
    assert r["reason"] == "failed 2 rounds on builder, no other role fits"
    assert e.board.get(c)[0] == "blocked"
    args = e.k.verbs("block")[-1]
    assert args[:3] == ["--board", "plans", "block"] and c in args and "needs_input" in args
    assert "no other role fits" in " ".join(args)
    e2 = e.kinds("factory.reroute")[-1]
    assert e2["held"] is True and e2["to_role"] is None and e2["reason"].endswith("no other role fits")
    assert e2["skipped"] and "the profile that already failed it" in e2["skipped"][0]
    assert [a["did"] for a in e.tick()["actions"]] == ["raised"]     # the owner is told it needs a decision
    assert len(e.kinds("factory.reroute")) == 1


def test_a_role_too_small_for_the_task_is_no_move(env, monkeypatch):
    """A builder card that failed twice: the only other row takes size S and the task is M, so it is held."""
    e = _setup(env, monkeypatch, [_builder_row(), _row("painter", "plangraph-painter", "S")],
               profiles=["plangraph-painter"])
    e.edit("id:: alpha\ncode:: a.py\nsize:: S\n", "id:: alpha\ncode:: a.py\nsize:: M\n")
    c = _two_rounds(e, e.card())
    assert e.factory.card_role(P, c).name == "builder"
    r = e.factory.reroute(P, "alpha")
    assert r["did"] == "held" and r["from_role"] == "builder", r
    assert r["reason"] == "failed 2 rounds on builder, no other role fits"
    assert "max size S" in e.kinds("factory.reroute")[-1]["skipped"][0]


def test_the_hold_never_blocks_a_running_card(env, monkeypatch):
    """A worker has the card: blocking would orphan it, so the hold is recorded and the card is left alone."""
    e = _setup(env, monkeypatch, [_builder_row(), _row("painter", "builder")])
    c = _two_rounds(e, e.card())
    e.board.set(c, "running", "builder")
    r = e.factory.reroute(P, "alpha")
    assert r["did"] == "held" and r["blocked"] is False and not e.k.verbs("block"), r
    assert e.board.get(c)[0] == "running"
    assert e.kinds("factory.reroute")[-1]["held"] is True


def test_a_plan_with_only_the_builder_role_keeps_its_round_cap(env, monkeypatch):
    """No row to move to: the tick never moves a twice-failed card, and the round cap still stops it."""
    e = _setup(env, monkeypatch, [_builder_row()])
    c = _two_rounds(e, e.card())
    assert e.tick()["actions"] == []                    # nothing to move it to: the tick leaves it alone
    assert not e.kinds("factory.reroute") and e.board.get(c)[0] == "ready"
    e.board.set(c, "running")                           # a third failed round: the round cap, as before roles
    e.board.builder_ships(c)
    e.board.reviewer_asks(c, "a third round")
    assert [a["did"] for a in e.tick()["actions"]] == ["round cap"]
