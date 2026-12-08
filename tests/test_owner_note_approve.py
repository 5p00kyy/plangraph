"""An owner-note review answered with `approve` must not become a builder rework card.

The lead card a Send back creates asks for checks and fixes, but a reviewer may find nothing wrong and answer
`VERDICT: approve`. That answer used to fall through to the rework branch and made a
builder card out of the owner's own note. An approve now sends nothing and leaves the task with the owner.
"""
import pytest
from test_factory import APPROVE, Env, did, lead_cards

from plangraph import factory


@pytest.fixture()
def env(tmp_path, monkeypatch):
    return Env(tmp_path, monkeypatch)


APPROVE_NOTE = ("VERDICT: approve\n"
                "- note dealt with | `git diff HEAD` | exit 0, src/ship.py is the only file changed\n"
                "- nothing to fix: the build already does what the note asked\n")


def sent_back(env, note="the ship does not turn"):
    """build -> verify -> review (blocked, so the owner steps in) -> Send back with a note -> a lead card."""
    env.write_plan(autonomy="auto")
    env.build_done()
    factory.tick(env.plan)                                     # verified, review requested
    env.reviewer_says(APPROVE.replace("approve", "block"))      # stopped: the owner steps in
    factory.tick(env.plan)
    sb = factory.send_back(env.plan, "ship", note)
    assert sb["did"] == "lead asked" and sb["ok"]
    assert not env.builds()                                     # the note has not reached a builder
    return sb


def notes(env):
    """The lead cards Send back made (the normal review cards are not owner notes)."""
    return [c for c in lead_cards(env) if "(owner note)" in c["args"][3]]


def test_approve_on_an_owner_note_makes_no_rework_card(env):
    from plangraph import journal
    sent_back(env)
    lead = notes(env)[-1]["id"]
    env.cards[lead].update(status="done", result=APPROVE_NOTE)
    r = factory.tick(env.plan)
    assert did(r) == ["lead read", "lead approved"]
    assert "rework" not in did(r) and not env.builds()          # the owner's note did not become a builder card
    assert env.node()["card"] == "t_build1"                     # the plan still points at the built card
    ev = journal.read_entries(env.plan, kinds=["factory.lead_approved"])
    assert len(ev) == 1 and ev[0]["lead_card"] == lead and ev[0]["card"] == "t_build1"
    assert not journal.read_entries(env.plan, kinds=["factory.rework"])
    assert did(factory.tick(env.plan)) == []                    # idempotent: the answer is read once


def test_approve_hands_the_task_back_to_the_owner_to_accept(env):
    sent_back(env)
    env.reviewer_says(APPROVE_NOTE)
    factory.tick(env.plan)
    n = env.node()
    assert n["pipeline"]["stage"] == "reviewing" and n["pipeline"]["tier"] == "T2"
    assert n["pipeline"]["review"]["verdict"] == "approve"
    assert "found nothing to fix" in n["pipeline"]["reasons"][0]
    assert n["status"] != "done"                                # the owner still accepts it; nothing lands itself


def test_approve_installs_no_add_check_lines(env):
    """`parse_verdict` keeps ADD-CHECK lines for a `changes` verdict only, and accepting does not re-verify:
    an approve must not leave the plan with a check this build was never run against."""
    sent_back(env)
    env.reviewer_says("VERDICT: approve\nADD-CHECK: run: grep -q 'X = 2' src/ship.py\n- looks right\n")
    r = factory.tick(env.plan)
    assert did(r) == ["lead read", "lead approved"] and "checks added" not in did(r)
    assert env.node()["accept"] == ["run: true"]


def test_approve_then_send_back_again_still_asks_a_lead(env):
    sent_back(env)
    env.reviewer_says(APPROVE_NOTE)
    factory.tick(env.plan)
    factory.send_back(env.plan, "ship", "still wrong: it does not turn")
    assert len(notes(env)) == 2
    p = env.node()["pipeline"]
    assert p["stage"] == "reviewing" and "your note" in p["reasons"][0]
    assert did(factory.tick(env.plan)) == []                   # the new lead is still working


def test_changes_on_an_owner_note_still_makes_the_rework(env):
    from plangraph import journal
    sent_back(env)
    env.reviewer_says("VERDICT: changes\nPROBLEM: it does not turn.\n1. src/ship.py: add turning (proves it: run: true)\n")
    r = factory.tick(env.plan)
    assert did(r)[-1] == "rework" and r["actions"][-1]["reason_by"] == "owner"
    assert len(env.builds()) == 1                              # the rework card is the only one created here
    assert journal.read_entries(env.plan, kinds=["factory.rework"])[-1]["owner_note"] == "the ship does not turn"
    assert not journal.read_entries(env.plan, kinds=["factory.lead_approved"])
