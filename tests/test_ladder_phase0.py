"""Loop redesign phase 0: declared test changes land in the digest, holds a stronger machine
step can clear climb to it instead of the owner, a newer verify re-decides a held card, and replay reads a
journal without writing to it."""
import json

import pytest

from plangraph import factory, journal, overlays, policy, replay, service
from test_factory import APPROVE, Env, did  # noqa: F401  (the faked Kanban + hermes env)

GREEN_DECLARED = {"ok": True, "criteria": [{"kind": "run", "ok": True}], "manual": [],
                  "scope": {"ok": True, "owned_changed": ["src/a.py", "tests/test_a.py"], "outside": []},
                  "tamper": {"ok": True, "files": [], "declared": ["tests/test_a.py"], "why": []},
                  "regression": {"ok": True}}
PROBED = {"verdict": "approve", "lines": ["ran `pytest -q`", "exit 0"], "card": "t_r", "probes": 1}
NO_PROBE = {"verdict": "approve", "lines": ["looks good"], "card": "t_r", "probes": 0}


def node(score=10, code=("src/a.py",)):
    return {"id": "n7", "plan": "", "kind": "task", "code": list(code), "accept": ["run: pytest -q"],
            "risk": {"score": score, "floors": []}}


def decide(v, r, meta=None, score=10):
    return policy.decide(node(score), v, r, {"autonomy": "auto", **(meta or {})}, record=False)


@pytest.fixture()
def clean(tmp_path, monkeypatch):
    monkeypatch.setenv("PLANGRAPH_JOURNAL_DIR", str(tmp_path / "j"))


# ----------------------------------------------------------------- policy --
def test_declared_test_change_with_suite_holding_lands_in_the_digest(clean):
    d = decide(GREEN_DECLARED, PROBED)
    assert d["tier"] == "T1" and d["action"] == "digest", d
    assert any("declared test change" in r and "full suite holds" in r for r in d["reasons"])


def test_declared_test_change_without_a_suite_result_still_goes_to_the_owner(clean):
    v = {**GREEN_DECLARED, "regression": {"ok": None}}
    d = decide(v, PROBED)
    assert d["tier"] == "T2" and d["action"] == "you" and d["escalate"] is None, d


def test_undeclared_test_edit_still_goes_to_the_owner(clean):
    v = {**GREEN_DECLARED, "tamper": {"ok": True, "files": [], "extended": ["tests/test_a.py"], "why": []}}
    d = decide(v, PROBED)
    assert d["tier"] == "T2" and d["escalate"] is None
    assert any(r.startswith("changed tests:") for r in d["reasons"])


def test_probe_less_approval_escalates_once_then_reaches_the_owner(clean):
    d = decide(GREEN_DECLARED, NO_PROBE)
    assert (d["tier"], d["action"], d["escalate"]) == ("T2", "you", "review_retry"), d
    d2 = decide(GREEN_DECLARED, {**NO_PROBE, "retried": True})
    assert d2["escalate"] is None and any("asked twice" in r for r in d2["reasons"])


def test_high_risk_alone_goes_to_the_senior_reviewer_when_the_plan_names_one(clean):
    d = decide(GREEN_DECLARED, PROBED, score=61)
    assert d["escalate"] is None, "no reviewer_heavy: the owner, as before"
    d = decide(GREEN_DECLARED, PROBED, meta={"reviewer_heavy": "reviewer"}, score=61)
    assert (d["tier"], d["escalate"]) == ("T2", "heavy_review"), d
    d = decide(GREEN_DECLARED, {**PROBED, "heavy": True}, meta={"reviewer_heavy": "reviewer"}, score=61)
    assert d["tier"] == "T1" and d["action"] == "digest", d


def test_a_hold_with_any_owner_reason_never_escalates(clean):
    n = node()
    n["accept"] = ["run: pytest -q", "you: the copy reads well"]
    d = policy.decide(n, GREEN_DECLARED, NO_PROBE, {"autonomy": "auto"}, record=False)
    assert d["tier"] == "T2" and d["escalate"] is None


def test_red_checks_never_escalate(clean):
    v = {**GREEN_DECLARED, "ok": False, "criteria": [{"kind": "run", "ok": False}]}
    d = decide(v, NO_PROBE)
    assert d["tier"] == "T3" and d["escalate"] is None


def test_escalate_is_journaled_when_recorded(clean):
    d = policy.decide({**node(), "plan": "P/x.md"}, GREEN_DECLARED, NO_PROBE, {"autonomy": "auto"})
    e = journal.read_entries("P/x.md", kinds=["decision.made"])[-1]
    assert d["escalate"] == "review_retry" and e["escalate"] == "review_retry"


# ---------------------------------------------------------------- factory --
NO_PROBE_TEXT = "VERDICT: approve\nlooks right to me"


@pytest.fixture()
def env(tmp_path, monkeypatch):
    return Env(tmp_path, monkeypatch)


def test_probe_less_approval_asks_the_reviewer_again_instead_of_the_owner(env):
    env.write_plan(meta="reviewer: reviewer\n")
    env.build_done()
    factory.tick(env.plan)
    first = env.reviewer_says(NO_PROBE_TEXT)
    r = factory.tick(env.plan)
    assert "escalated" in did(r), r
    esc = next(a for a in r["actions"] if a["did"] == "escalated")
    assert esc["step"] == "review_retry" and esc["card"] != first
    body = env.reviews()[-1]["input"]
    assert "Why you are asked again" in body
    dec = journal.read_entries(env.plan, kinds=["decision.made"])[-1]
    assert dec["action"] == "escalate" and dec["escalated_to"] == esc["card"]
    assert did(factory.tick(env.plan)) == []                      # waiting on the new review: idempotent
    env.reviewer_says(APPROVE)                                     # this time with probes
    r = factory.tick(env.plan)
    assert did(r)[-1] == "landed", r


def test_second_probe_less_approval_goes_to_the_owner(env):
    env.write_plan(meta="reviewer: reviewer\n")
    env.build_done()
    factory.tick(env.plan)
    env.reviewer_says(NO_PROBE_TEXT)
    factory.tick(env.plan)
    env.reviewer_says(NO_PROBE_TEXT)
    r = factory.tick(env.plan)
    dec = next(a for a in r["actions"] if a["did"] == "decided")
    assert dec["action"] == "you" and "escalated" not in did(r)
    assert len(env.reviews()) == 2


def test_a_newer_verify_re_decides_a_held_card(env):
    env.write_plan(accept=["run: true", "you: it reads well"])
    env.build_done()
    factory.tick(env.plan)
    env.reviewer_says(APPROVE)
    r = factory.tick(env.plan)
    assert next(a for a in r["actions"] if a["did"] == "decided")["action"] == "you"
    assert did(factory.tick(env.plan)) == []                      # held: nothing new, nothing happens
    card = env.node()["card"]
    rep = journal.read_entries(env.plan, kinds=["verify.result"])[-1]["report"]
    journal.verify_result(env.plan, "ship", True, report=rep, card=card, actor="web", recheck=True)
    r = factory.tick(env.plan)
    assert "decided" in did(r), "a recheck is newer evidence: the hold is decided again"


# ----------------------------------------------------------------- replay --
def test_replay_reads_the_journal_and_writes_nothing(env):
    env.write_plan(meta="reviewer: reviewer\n")
    env.build_done()
    factory.tick(env.plan)
    env.reviewer_says(NO_PROBE_TEXT)
    factory.tick(env.plan)
    env.reviewer_says(NO_PROBE_TEXT)
    factory.tick(env.plan)                                          # held for the owner (asked twice)
    service.accept(env.plan, "ship", actor="cli")                   # and accepted unchanged
    before = journal.plan_file(env.plan).read_text()
    r = replay.replay(env.plan)
    assert journal.plan_file(env.plan).read_text() == before
    s = r["summary"]
    assert s["first_holds"] == 1 and s["accepted"] == 1 and s["unsafe"] == 0, s
    assert "replayed" in replay.text(r)
    json.loads(replay.main_json(r))


# --------------------------------------------- probes counted from the session (tool-43) --
def _session_db(env, sid, calls):
    import sqlite3
    db = overlays.HERMES / "profiles" / "reviewer" / "state.db"
    db.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(db)
    con.executescript("create table if not exists sessions(id text, model text, input_tokens int, output_tokens int,"
                      " cache_read_tokens int, actual_cost_usd real, estimated_cost_usd real);"
                      "create table if not exists messages(id integer primary key, session_id text, role text,"
                      " tool_calls text);")
    con.execute("insert into sessions(id) values(?)", (sid,))
    con.execute("insert into messages(session_id, role, tool_calls) values(?, 'assistant', ?)",
                (sid, json.dumps([{"function": {"name": n, "arguments": "{}"}} for n in calls])))
    con.commit()
    con.close()


def test_session_probes_counts_only_commands(env):
    _session_db(env, "s1", ["terminal", "read_file", "execute_code", "kanban_complete", "browser_exec"])
    assert overlays.session_probes("reviewer", "s1") == 3
    assert overlays.session_probes("reviewer", "nope") is None
    assert overlays.session_probes("../x", "s1") is None


def test_a_short_summary_with_commands_in_the_session_lands(env, monkeypatch):
    """The reviewer ran playwright, the diff and a grep, but its 1-3 sentence Kanban summary
    showed none, so it was asked again and then held for the owner. The session count now stands in."""
    monkeypatch.setattr(factory, "card_probes", lambda c: 3)
    env.write_plan(meta="reviewer: reviewer\n")
    env.build_done()
    factory.tick(env.plan)
    env.reviewer_says(NO_PROBE_TEXT)
    r = factory.tick(env.plan)
    assert "escalated" not in did(r) and did(r)[-1] == "landed", r
    v = journal.read_entries(env.plan, kinds=["review.verdict"])[-1]
    assert v["probes"] == 3 and v["ran"] == 3


def test_a_session_that_ran_nothing_is_still_asked_again(env, monkeypatch):
    monkeypatch.setattr(factory, "card_probes", lambda c: 0)
    env.write_plan(meta="reviewer: reviewer\n")
    env.build_done()
    factory.tick(env.plan)
    env.reviewer_says(NO_PROBE_TEXT)
    assert "escalated" in did(factory.tick(env.plan))


def test_replay_re_reads_old_probe_less_verdicts_from_the_session(env, monkeypatch):
    monkeypatch.setattr(factory, "card_probes", lambda c: None)       # as journalled before the fix
    env.write_plan(meta="reviewer: reviewer\n")
    env.build_done()
    factory.tick(env.plan)
    env.reviewer_says(NO_PROBE_TEXT)
    factory.tick(env.plan)
    env.reviewer_says(NO_PROBE_TEXT)
    factory.tick(env.plan)
    service.accept(env.plan, "ship", actor="cli")
    monkeypatch.setattr(factory, "card_probes", lambda c: 2)          # the sessions show commands
    s = replay.replay(env.plan)["summary"]
    assert s["accepted_still_owner"] == 0 and s["unsafe"] == 0, s
    s0 = replay.replay(env.plan, session_probes=False)["summary"]
    assert s0["accepted_still_owner"] == 1, s0
