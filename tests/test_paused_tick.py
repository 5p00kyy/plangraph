"""A paused factory still reviews and lands.

Under pause level "sending" (Stop sending), a lane plan's tick still processes its finished cards: the review
answer recorded, the landing checks, the policy decision and the merge through `_lane_done` / `_lane_land` -
while nothing new is sent and open cards wait. Pause level "now" (Stop now) keeps its current behaviour: it
parks open cards and processes nothing.

The board is the reconciler's fixture board and the `hermes kanban` CLI is faked (tests/test_reconciler.py);
no test here signals a real process.
"""
from test_reconciler import P, _git, build, env, sent   # noqa: F401  (env and sent are fixtures)


def _add_gamma(e):
    """An independent task that is ready and has no card yet: the ready task the pause must not send."""
    p = e.vault / P
    p.write_text(p.read_text() + "\n## Gamma\nid:: gamma\ncode:: c.py\nsize:: S\naccept:: run: true\n")
    (e.repo / "c.py").write_text("C = 1\n")
    _git(e.repo, "add", "-A")
    _git(e.repo, "commit", "-qm", "c")


def test_stop_sending_lands_the_finished_card_and_sends_nothing(sent):
    # one finished card (built, shipped, approved) and one ready task behind the pause
    _add_gamma(sent)
    c = sent.card()
    build(sent, 3)
    sent.board.builder_ships(c)
    sent.board.reviewer_approves(c)
    assert sent.board.get(c)[0] == "done" and sent.card("gamma") == ""
    sent.factory.set_paused(P, "sending")
    sent.k.calls.clear()

    r = sent.tick()
    assert r["paused"] is True
    assert [(a["did"], a["node"]) for a in r["actions"]] == [
        ("verified", "alpha"), ("decided", "alpha"), ("landed", "alpha")]
    assert sent.status() == "done"                       # the finished card has landed
    assert sent.card("gamma") == ""                      # the ready task is still unsent
    assert not [a for a in r["actions"] if a["did"] == "sent"]
    assert sent.kinds("factory.landed")[-1]["card"] == c
    # the landing is idempotent and the pause holds: a second paused tick does nothing at all
    sent.k.calls.clear()
    assert sent.tick() == {"mode": "auto", "paused": True, "actions": []} and sent.k.calls == []


def test_a_rework_asked_while_paused_is_not_resent_until_resume(sent):
    _add_gamma(sent)
    c = sent.card()
    build(sent, 2)
    sent.board.builder_ships(c)
    sent.board.reviewer_asks(c, "a.py: set A to 3")      # the review asks for rework: the card is back in ready
    assert sent.board.get(c) == ("ready", "builder")
    sent.factory.set_paused(P, "sending")
    sent.k.calls.clear()

    r = sent.tick()
    assert r["paused"] is True and r["actions"] == []    # the asked-for-rework card is not re-sent
    assert sent.k.calls == [] and sent.k.verbs("create") == []    # no new card: no rework, no send
    assert sent.card() == c and sent.board.get(c)[0] == "ready"   # it waits with its task
    assert sent.card("gamma") == ""                      # and nothing else went out behind the pause

    # resume: the factory sends again
    sent.factory.set_paused(P, False)
    sent.k.calls.clear()
    r = sent.tick()
    assert [(a["did"], a["node"]) for a in r["actions"]] == [("sent", "gamma")]
    assert sent.card("gamma") and sent.board.get(sent.card("gamma"))[0] == "ready"


def test_stop_sending_moves_only_the_finished_lane(sent):
    # alpha: built, shipped, approved - the finished lane
    c = sent.card()
    build(sent, 3)
    sent.board.builder_ships(c)
    sent.board.reviewer_approves(c)
    # beta: a stray review card sitting with the builder - not finished, it must wait
    sent.board.add("t_beta", "review", "builder")
    sent.service.apply(P, [{"op": "set", "node": "beta", "field": "card", "value": "t_beta"}], actor="t")
    sent.factory.set_paused(P, "sending")
    sent.k.calls.clear()

    r = sent.tick()
    dids = [(a["did"], a.get("node")) for a in r["actions"]]
    assert ("landed", "alpha") in dids                  # the finished lane moved
    assert not [d for d in dids if d[0] in ("reassigned", "raised", "round cap", "sent", "stalled")]
    assert sent.board.get("t_beta") == ("review", "builder")   # the stray review card waits
    assert sent.card("beta") == "t_beta"
    assert sent.k.verbs("assign") == []


def test_pause_now_keeps_its_behaviour_the_finished_card_waits(sent):
    # the same setup as the Stop sending test: an approved done card ...
    c = sent.card()
    build(sent, 3)
    sent.board.builder_ships(c)
    sent.board.reviewer_approves(c)
    sent.factory.set_paused(P, "now")
    r = sent.tick()
    # ... and Stop now does not process it: it parks and stops, nothing more
    assert r == {"mode": "auto", "paused": True, "pause": "now", "actions": []}
    assert sent.status() != "done" and not sent.kinds("factory.landed")
    assert sent.board.get(c)[0] == "done"