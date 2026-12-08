"""A review card made outside the tick (owner note, a hand dispatch, the web's send to review) is the tick's
business too: its verdict must be journaled and its fixes sent, not left sitting on the board.

The owner sent a stopped task to review by hand (`dispatch_review(owner_note=...)`,
builder card t_927be2f7). The reviewer answered `changes` with three numbered fixes at 01:08, but the next
ticks journaled nothing for that card (`round: null` on the card) and the fixes never went out; the owner
applied them by hand three hours later. The tick only ever looked up the review card the journal keyed to
the plan's current `card::`, so a card that was created outside it - or that named the build the owner had
in hand rather than the one the plan points at - was invisible, and the node's already-decided review made
every tick skip it.
"""
import pytest
from test_factory import Env, did

from plangraph import dispatch, factory, journal


@pytest.fixture()
def env(tmp_path, monkeypatch):
    return Env(tmp_path, monkeypatch)


CHANGES = ("VERDICT: changes\n"
           "PROBLEM: the ship does not turn.\n"
           "ADD-CHECK: run: grep -q 'X = 3' src/ship.py\n"
           "1. src/ship.py: set X = 3 (proves it: run: grep -q 'X = 3' src/ship.py)\n")


def stopped(env):
    """build -> verify -> review -> block: the task is stopped and the owner steps in."""
    env.write_plan(autonomy="auto")
    env.build_done()
    factory.tick(env.plan)                                          # verified, review requested
    env.reviewer_says("VERDICT: block\n- tampered | `git status` | exit 0, outside the owned files")
    r = factory.tick(env.plan)
    assert did(r)[-1] == "decided" and env.node()["pipeline"]["stage"] == "stopped"
    return env.node()["card"]


def hand_review(env, builder_card, text, note=""):
    """A review card dispatched by hand, outside the tick, the way the owner's MCP call does it."""
    r = dispatch.dispatch_review(env.plan, "ship", "game", assignee="reviewer", builder_card=builder_card,
                                 dry_run=False, hold=False, owner_note=note)
    assert r.get("created"), r
    rc = r["created"]["card"]
    env.cards[rc].update(status="done", result=text)
    return rc


def verdicts(env, card=None):
    ev = journal.read_entries(env.plan, kinds=["review.verdict"])
    return [e for e in ev if card is None or e.get("card") == card]


def test_owner_note_review_naming_another_build_is_acted_on(env):
    """The owner's note names the build they had in hand (t_927be2f7), not the card the plan points at."""
    plan_card = stopped(env)
    rc = hand_review(env, "t_handbuild", CHANGES, note="the ship does not turn")
    r = factory.tick(env.plan)
    assert verdicts(env, rc) and verdicts(env, rc)[-1]["verdict"] == "changes"
    rw = [a for a in r["actions"] if a["did"] == "rework"]
    assert rw and rw[-1]["reason_by"] == "owner" and rw[-1]["round"] is not None
    assert env.node()["accept"] == ["run: true", "run: grep -q 'X = 3' src/ship.py"]   # its ADD-CHECK went in
    assert "1. src/ship.py: set X = 3" in env.created[-1]["input"]                    # its numbered fixes went out
    assert journal.read_entries(env.plan, kinds=["factory.rework"])[-1]["lead_card"] == rc
    assert plan_card != "t_handbuild"


def test_owner_note_review_is_read_once(env):
    stopped(env)
    rc = hand_review(env, "t_handbuild", CHANGES, note="the ship does not turn")
    factory.tick(env.plan)
    assert did(factory.tick(env.plan)) == []                       # idempotent: no second rework, no second read
    assert len(verdicts(env, rc)) == 1 and len(env.builds()) == 1  # the seeded build is not a card; one rework is


def test_review_card_made_by_hand_is_read_though_the_nodes_review_was_decided(env):
    """A plain review card (no owner note) dispatched outside the tick is read rather than ignored because the
    build's own review card has already been decided."""
    stopped(env)
    rc = hand_review(env, env.node()["card"], CHANGES)
    assert env.node()["card"] == "t_build1"
    r = factory.tick(env.plan)
    assert verdicts(env, rc) and verdicts(env, rc)[-1]["verdict"] == "changes"
    assert did(r)[-1] == "rework" and len(env.builds()) == 1
    assert "1. src/ship.py: set X = 3" in env.created[-1]["input"]
    assert did(factory.tick(env.plan)) == []                       # read once


def test_no_second_review_card_is_made_while_a_hand_one_is_unread(env):
    """The tick must not spend a reviewer on work the owner has already put in front of one."""
    env.write_plan(autonomy="auto")
    env.build_done()
    rc = hand_review(env, "t_build1", CHANGES)
    reviews_before = len(env.reviews())
    r = factory.tick(env.plan)
    assert len(env.reviews()) == reviews_before                    # no review card of its own was created
    assert verdicts(env, rc) and did(r)[-1] == "rework"


def test_two_hand_reviews_are_both_read_newest_first(env):
    """Nothing is dropped: the owner's latest note is acted on first, the older card on a later tick.
    The older lead's fixes wait for the first rework card to finish instead of stacking a second rework on it."""
    stopped(env)
    first = hand_review(env, "t_handbuild", CHANGES, note="first note")
    second = hand_review(env, "t_handbuild", CHANGES.replace("X = 3", "X = 4"), note="second note")
    factory.tick(env.plan)
    assert verdicts(env, second) and not verdicts(env, first)
    factory.tick(env.plan)                                         # the first rework card is still running
    assert verdicts(env, first)
    assert len(journal.read_entries(env.plan, kinds=["factory.rework"])) == 1


def test_a_lead_applied_by_hand_is_not_resent(env):
    """The owner applied a lead's fixes by hand: a `factory.rework` no lead card caused. The tick must not send
    those same fixes again as a second builder card."""
    stopped(env)
    rc = hand_review(env, "t_handbuild", CHANGES, note="the ship does not turn")
    fixed = factory._rework(env.plan, "ship", ["1. src/ship.py: set X = 3"], reason_by="owner")
    assert fixed.get("did") == "rework", fixed
    assert journal.read_entries(env.plan, kinds=["factory.rework"])[-1].get("lead_card") in (None, "")
    env.built("X = 3\n", card=fixed["card"])                        # the hand-fixed build comes back finished
    r = factory.tick(env.plan)
    assert "rework" not in did(r)
    assert not verdicts(env, rc)
    assert len(env.builds()) == 1                                   # only the hand one: no duplicate card


def test_a_tick_review_of_a_superseded_build_never_decides_the_new_one(env):
    """The tick's own review for the build a rework replaced must not decide the new build. It finishes
    with `block` only after the rework is verified, so its verdict is about work that is already gone."""
    env.write_plan(autonomy="auto")
    env.build_done()
    factory.tick(env.plan)                                          # the tick's own review, still running
    old = env.review_card()
    factory.send_back(env.plan, "ship", "the ship does not turn")
    env.reviewer_says("VERDICT: changes\nPROBLEM: it does not turn.\n"
                      "1. src/ship.py: set X = 3 (proves it: run: true)")
    rw = [a for a in factory.tick(env.plan)["actions"] if a["did"] == "rework"][0]
    env.built("X = 3\n", card=rw["card"])
    env.cards[old].update(status="done",
                          result="VERDICT: block\n- tampered | `git status` | exit 0, outside the owned files")
    r = factory.tick(env.plan)
    assert "review requested" in did(r) and did(r)[0] == "verified"
    assert not [e for e in journal.read_entries(env.plan, kinds=["decision.made"])
                if e.get("review_card") == old]


def test_a_review_of_another_build_never_lands_this_one(env):
    """A hand review that names a different build can send fixes, but the owner decides: it is not a licence
    to land the card the plan points at."""
    env.write_plan(autonomy="auto")
    env.build_done()
    rc = dispatch.dispatch_review(env.plan, "ship", "game", assignee="reviewer", builder_card="t_handbuild",
                                  dry_run=False, hold=False)
    env.cards[rc["created"]["card"]].update(
        status="done", result="VERDICT: approve\n- run: true | `true` | exit 0, fine\n- probe | `git diff HEAD` | exit 0, one line")
    r = factory.tick(env.plan)
    dec = next(a for a in r["actions"] if a["did"] == "decided")
    assert dec["action"] == "you" and dec["would"] in ("land", "digest")
    assert "landed" not in did(r) and env.node()["status"] != "done"


def test_an_owner_note_is_acted_on_even_when_the_plan_lost_its_card(env):
    """The plan's `card::` can drift (a hand rework wrote the journal, the plan file was not rewritten): a note
    the owner sent for the build they had in hand still has to reach a builder."""
    (env.vault / env.plan).write_text(
        f"---\ntype: plan\nrepo: {env.repo}\nworkspace: dir:{env.repo}\nboard: game\nassignee: builder\n"
        f"commit_on_accept: true\nautonomy: auto\n---\n# Game\n\n"
        f"## Ship\nid:: ship\ncode:: src/ship.py\naccept:: run: true\n")
    env.cards["t_build1"] = {"status": "done"}
    rc = hand_review(env, "t_build1", CHANGES, note="the ship does not turn")
    r = factory.tick(env.plan)
    assert verdicts(env, rc) and verdicts(env, rc)[-1]["verdict"] == "changes"
    rw = [a for a in r["actions"] if a["did"] == "rework"]
    assert rw and env.node()["card"] == rw[-1]["card"]              # the plan follows the card it was sent


def test_an_abandoned_review_card_does_not_block_the_next_builds_review(env):
    """A review card for an older build that never got an answer (the owner's lead took over) must not stop the
    next build from being reviewed."""
    env.write_plan(autonomy="auto")
    env.build_done()
    factory.tick(env.plan)                                         # review card for t_build1, never answered
    factory.send_back(env.plan, "ship", "the ship does not turn")
    env.reviewer_says("VERDICT: changes\nPROBLEM: it does not turn.\n1. src/ship.py: set X = 3 (proves it: run: true)")
    rw = [a for a in factory.tick(env.plan)["actions"] if a["did"] == "rework"][0]
    env.built("X = 3\n", card=rw["card"])
    r = factory.tick(env.plan)
    assert "review requested" in did(r) and did(r)[0] == "verified"
    assert len(env.reviews()) == 3                                 # the abandoned one, the lead, the new one


def test_review_brief_keeps_add_checks_inside_the_repo(env):
    """ADD-CHECK lines are re-run later, from the repo: a reviewer's scratch script is pruned and the check would
    rot. Both review formats have to say so."""
    env.write_plan(autonomy="auto")
    env.build_done()
    factory.tick(env.plan)
    plain = env.reviews()[-1]["input"]
    assert "do not point it at a script" in plain and "pruned once idle" in plain
    r = dispatch.dispatch_review(env.plan, "ship", "game", assignee="reviewer", builder_card="t_build1",
                                 dry_run=False, hold=False, owner_note="the ship does not turn")
    lead = [c for c in env.created if c["id"] == r["created"]["card"]][0]["input"]
    assert "not a path to a script in your scratch" in lead and "pruned once idle" in lead
