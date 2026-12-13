"""`plangraph factory status` and `plangraph next` say why nothing is moving.

The status line used to report only mode, flow and pause level, so a plan whose only in-flight card was
approved and waiting for the owner looked exactly like a running factory. `factory.autopilot`'s idle
reason is now printed under the mode line, and it names the tasks waiting on the owner: a card the factory
raised for them (see `test_land_failure_raise`) and, new here, a card a reviewer approved whose newest
decision is a T2 hold -- `policy.decide` gave it to the owner (`action` you): a middle risk score, an
accept line only a person can check, an existing test the build changed. The factory will not land it and
nothing of the plan moves behind it, so it is why nothing is being sent.

A lane plan never journals an idle entry at all (its reconciler sends and lands task by task), so the
approved card is read live from the journal. A plan that genuinely has nothing to send keeps the dry run's
own reason, and an old-flow plan's `flow old` line is untouched.

Uses the lane fixture board and repo from the reconciler tests.
"""
from plangraph import cli, factory

from test_reconciler import P, env  # noqa: F401  (the lane fixture board, repo and vault)


def _write_plan(env, *tasks):
    """A lane plan whose leaves are `tasks` ((title, id, file, accept line) each), each one independent.

    Every leaf carries a `you:` accept line, so `policy.decide` holds it at T2 with `action` you: a person
    has to check part of it. That is the "approved, waiting for you" hold this card is about."""
    body = "".join(f"\n## {title}\nid:: {nid}\ncode:: {f}\nsize:: S\naccept:: {accept}\n"
                   f"accept:: you: check it by eye\n"
                   for title, nid, f, accept in tasks)
    (env.vault / P).write_text(
        f"---\ntype: plan\nrepo: {env.repo}\nboard: plans\nflow: lane\nautonomy: auto\nassignee: builder\n"
        f"reviewer: reviewer\nworkspace: worktrees:master\ncommit_on_accept: true\n---\n# Lane\n" + body)


def _approved(env, nid, f, text="3"):
    """Build `nid`'s card and get the reviewer's approval: it sits in `done`, waiting for its landing."""
    c = env.card(nid)
    env.board.set(c, "running")
    (env.wt(nid) / f).write_text(f"A = {text}\n")
    env.board.builder_ships(c)
    env.board.reviewer_approves(c)
    return c


def _held(env, *tasks):
    """Send a lane plan's leaves, approve every one of them, and tick: each is now held for the owner."""
    _write_plan(env, *tasks)
    sent = [a["node"] for a in env.tick()["actions"] if a["did"] == "sent"]
    assert sent == [t[1] for t in tasks], sent
    for _title, nid, f, _accept in tasks:
        _approved(env, nid, f)
    return env.tick()


# ------------------------------------------------------- one card, held for you --


def test_an_approved_card_waiting_for_the_owner_is_named_by_title(env, capsys):
    """The adversarial case: the plan's only in-flight card is an approved T2 card held for the owner. The
    status line reports it by title with the reason it waits, and never a bare running line."""
    r = _held(env, ("Wait on the owner", "alpha", "a.py", 'run: grep -q "A = 3" a.py'))

    dec = env.kinds("decision.made")[-1]
    assert (dec["tier"], dec["action"], dec["verdict"]) == ("T2", "you", "approve"), dec
    assert [a["did"] for a in r["actions"]] == ["verified", "decided"], r
    assert env.kinds("factory.landed") == []            # the owner's turn: nothing lands
    assert env.kinds("factory.raised") == []            # and it is not a failure: nothing was raised

    idle = factory.autopilot(P)["idle"]
    assert idle["node"] == "alpha"
    assert "Wait on the owner" in idle["why"] and "waiting for you" in idle["why"]
    assert dec["reasons"][0] in idle["why"]             # the reason it waits, as the decision recorded it

    assert cli.main(["factory", "status", P]) == 0
    out = capsys.readouterr().out
    assert out.splitlines()[0] == "mode auto, flow lane, running"   # the mode line, intact
    assert out.strip() != "mode auto, flow lane, running"           # not a bare running line
    assert "Wait on the owner" in out and "waiting for you" in out

    assert cli.main(["next", P]) == 0
    out = capsys.readouterr().out
    assert "Wait on the owner" in out and "waiting for you" in out  # `next` says the same


# ------------------------------------------- nothing to send keeps its own reason --


def test_a_plan_with_nothing_to_send_still_reports_its_normal_idle_reason(env):
    """A plan that genuinely has nothing to send keeps the dry run's own reason, and the mode line says
    `flow old`: the live owner-wait check must not stand in for a recorded idle reason."""
    env.edit("flow: lane\n", "")                            # the old flow idles as a whole
    env.edit('accept:: run: grep -q "A = 3" a.py\n', "")    # nothing a machine can check: refused
    assert factory.tick(P)["actions"] == []

    entry = env.kinds("factory.idle")[-1]
    assert entry["reasons"][0]["node"] == "alpha" and "no accept" in entry["reasons"][0]["why"]
    idle = factory.autopilot(P)["idle"]
    assert idle["node"] == "alpha" and "no accept" in idle["why"]
    assert "waiting for you" not in idle["why"]
    assert factory._owner_waits(P) == []                    # nothing waits on the owner
    # and the status line still prints it, under its own `flow old` mode line
    out = cli._status_line(factory.autopilot(P)).splitlines()
    assert out[0] == "mode auto, flow old, running" and "no accept" in out[1]


# ------------------------------------------------- two held cards, in plan order --


def test_two_cards_waiting_for_the_owner_both_appear_in_plan_order(env):
    r = _held(env, ("Wait on the owner", "alpha", "a.py", 'run: grep -q "A = 3" a.py'),
                    ("Second held card", "beta", "b.py", "run: test -f b.py"))
    assert [a["did"] for a in r["actions"]] == ["verified", "decided", "verified", "decided"], r
    assert env.kinds("factory.landed") == []

    waits = factory._owner_waits(P)
    assert [w["node"] for w in waits] == ["alpha", "beta"]
    assert "Wait on the owner" in waits[0]["why"] and "Second held card" in waits[1]["why"]
    # both reach the idle report, in plan order, and the status line shows the first
    reasons = factory._idle_reasons(P, {"cards": []}, set(), set())
    assert [x["node"] for x in reasons] == ["alpha", "beta"]
    assert factory.autopilot(P)["idle"]["node"] == "alpha"
