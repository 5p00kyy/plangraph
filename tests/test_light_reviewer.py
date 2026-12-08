"""`reviewer_light:` on a `flow: lane` plan: T0 work at hand-off goes to the light profile instead of
`reviewer:`, anything T1+ stays with the main reviewer, and the journal says which reviewer answered.

The light profile itself (its model, its model) is set up by the owner — these tests prove the routing and
the journal with a stand-in `sonnet` profile in the test HERMES home.
"""
import pytest

from test_lane_send import P as SEND_P, edit, env as send_env, send
from test_reconciler import build, env as rec_env


def _light_profile(home):
    d = home / "profiles" / "sonnet"
    d.mkdir(parents=True, exist_ok=True)
    (d / "config.yaml").write_text("model: {default: small, provider: lan}\n")


# ------------------------------------------------------------- dispatch side --

@pytest.fixture()
def senv(send_env):
    """The lane-send env with `reviewer_light: sonnet` in the plan and the stand-in profile present."""
    _light_profile(send_env.home)
    edit(send_env, "reviewer: reviewer", "reviewer: reviewer\nreviewer_light: sonnet")
    return send_env


@pytest.fixture()
def tier(send_env, monkeypatch):
    """Pin the node's hand-off tier (tests that don't take this one use the real risk score)."""
    t = {}
    monkeypatch.setattr(send_env.dispatch, "handoff_tier", lambda rel, nid: t.get(nid))
    return t


def _sent(env, nid="alpha"):
    r = send(env, [nid])
    assert not r["errors"], r
    return r


def _last_dispatch(env):
    from plangraph import journal
    evs = journal.read_entries(SEND_P, kinds=["card.dispatched"])
    assert evs, "no card.dispatched in the journal"
    return evs[-1]


def test_a_t0_card_is_handed_to_the_light_reviewer(senv):
    # no tier pinning: the real risk score of this repo-less plan is T0 (score 12, no floors)
    _sent(senv)
    assert 'kanban_request_review with reviewer="sonnet"' in senv.calls[0]["input"]
    e = _last_dispatch(senv)
    assert e["flow"] == "lane" and e["reviewer"] == "sonnet"
    assert e["reviewer_model"] == "small" and e["reviewer_provider"] == "lan"
    assert e["model"] == "m"                              # the builder's own model still runs the build


@pytest.mark.parametrize("t", ["T1", "T2", "T3"])
def test_a_t1_or_higher_card_stays_with_the_main_reviewer(senv, tier, t):
    tier["alpha"] = t
    _sent(senv)
    assert 'kanban_request_review with reviewer="reviewer"' in senv.calls[0]["input"]
    e = _last_dispatch(senv)
    assert e["reviewer"] == "reviewer" and e["reviewer_model"] == "big" and e["reviewer_provider"] == "cloud"


def test_an_unscoreable_tier_never_uses_the_light_profile(senv, tier):
    tier["alpha"] = None                                  # the risk could not be scored: it is not T0
    _sent(senv)
    e = _last_dispatch(senv)
    assert e["reviewer"] == "reviewer"


def test_without_reviewer_light_even_t0_goes_to_the_main_reviewer(send_env):
    # the base plan names no light profile: T0 is not an excuse to skip the reviewer
    _sent(send_env)
    e = _last_dispatch(send_env)
    assert e["reviewer"] == "reviewer"


def test_the_light_reviewer_must_not_be_the_builder(senv):
    edit(senv, "reviewer_light: sonnet", "reviewer_light: builder")
    r = send(senv, ["alpha"])
    assert r["refused"] and senv.calls == []
    assert any("the light reviewer must not be the builder" in x["error"] for x in r["errors"]), r["errors"]


def test_an_unknown_light_reviewer_is_refused_before_any_card(senv):
    edit(senv, "reviewer_light: sonnet", "reviewer_light: ghost")
    r = send(senv, ["alpha"])
    assert r["refused"] and senv.calls == []
    assert any("unknown light reviewer profile 'ghost'" in x["error"] for x in r["errors"]), r["errors"]


# ------------------------------------------------------------------- routing --

def test_handoff_tier_is_the_risk_tier(monkeypatch):
    from plangraph import dispatch, risk
    cases = [
        ({"score": 12, "floors": []}, "T0"),
        ({"score": 30, "floors": []}, "T1"),
        ({"score": 60, "floors": []}, "T2"),
        ({"score": 12, "floors": [{"tier": "T2", "why": "shared file"}]}, "T2"),
        ({"score": 12, "floors": [{"tier": "T3", "why": "protected"}]}, "T3"),
        ({}, None),
        ({"score": None, "floors": []}, None),
    ]
    for r, want in cases:
        monkeypatch.setattr(risk, "score", lambda rel, nid, _r=r: _r)
        assert dispatch.handoff_tier("P", "n") == want, (r, want)
    monkeypatch.setattr(risk, "score", lambda rel, nid: (_ for _ in ()).throw(KeyError("no node")))
    assert dispatch.handoff_tier("P", "n") is None


def test_light_reviewer_routes_t0_only():
    from plangraph import dispatch
    cfg = {"reviewer": "opus", "reviewer_light": "sonnet"}
    assert dispatch.light_reviewer(cfg, "T0") == "sonnet"
    for t in ("T1", "T2", "T3", None):
        assert dispatch.light_reviewer(cfg, t) == "opus", t
    assert dispatch.light_reviewer({"reviewer": "opus"}, "T0") == "opus"
    assert dispatch.light_reviewer({"reviewer": "opus", "reviewer_light": ""}, "T0") == "opus"


def test_lane_settings_carries_reviewer_light():
    from plangraph import dispatch
    cfg, problems = dispatch.lane_settings({"flow": "lane", "reviewer": "opus", "reviewer_light": "sonnet"})
    assert not problems and cfg["reviewer"] == "opus" and cfg["reviewer_light"] == "sonnet"
    cfg, _ = dispatch.lane_settings({"flow": "lane", "reviewer": "opus"})
    assert cfg["reviewer_light"] == ""


# --------------------------------------------------------------- factory side --

@pytest.fixture()
def light(rec_env):
    """The reconciler env with `reviewer_light: sonnet`. Alpha's real risk there is T0 (it lands in
    test_reconciler), so its card is the light reviewer's at hand-off."""
    from plangraph import registry
    _light_profile(registry.HERMES)
    rec_env.edit("reviewer: reviewer", "reviewer: reviewer\nreviewer_light: sonnet")
    r = rec_env.tick()
    assert [a["did"] for a in r["actions"]] == ["sent"], r
    rec_env.body = rec_env.k.calls[0]["input"]
    rec_env.k.calls.clear()
    rec_env.board.set(rec_env.card(), "running")
    return rec_env


def test_a_t0_card_is_dispatched_to_the_light_reviewer(light):
    assert 'kanban_request_review with reviewer="sonnet"' in light.body
    e = light.kinds("card.dispatched")[-1]
    assert e["flow"] == "lane" and e["reviewer"] == "sonnet"
    assert e["reviewer_model"] == "small" and e["reviewer_provider"] == "lan"
    assert e["model"] == "m"                              # the builder's own model still runs the build
    assert light.card("beta") == ""                       # beta still waits on alpha


def test_a_card_in_review_stays_with_its_light_reviewer(light):
    c = light.card()
    light.board.builder_ships(c, reviewer="sonnet")       # the builder handed it where the body said
    assert light.tick()["actions"] == [] and light.k.calls == []
    assert light.board.get(c) == ("review", "sonnet")
    st = light.stage()
    assert st["lane_stage"] == "reviewing" and "waiting for a reviewer" in st["reasons"][0]


def test_a_card_stayed_with_the_main_reviewer_is_pulled_back_to_the_light_one(light):
    c = light.card()
    light.board.builder_ships(c, reviewer="reviewer")     # the builder named the main one instead
    assert "assigned to reviewer, not sonnet" in light.stage()["reasons"][0]
    r = light.tick()
    assert [(a["did"], a.get("to")) for a in r["actions"]] == [("reassigned", "sonnet")]
    assert light.board.get(c) == ("review", "sonnet")
    e = light.kinds("factory.reassigned")[-1]
    assert e["card"] == c and e["from_profile"] == "reviewer" and e["to"] == "sonnet"
    light.k.calls.clear()
    assert light.tick()["actions"] == [] and light.k.calls == []     # once


def test_a_card_stayed_with_the_builder_is_pulled_back_too(light):
    c = light.card()
    light.board.builder_ships(c, reviewer=None)           # the builder forgot to name a reviewer
    assert light.board.get(c) == ("review", "builder")
    assert "assigned to builder, not sonnet" in light.stage()["reasons"][0]
    r = light.tick()
    assert [(a["did"], a.get("to")) for a in r["actions"]] == [("reassigned", "sonnet")]
    assert light.board.get(c) == ("review", "sonnet")


def test_the_light_reviewer_s_answer_is_journaled_and_lands(light):
    c = light.card()
    light.board.builder_ships(c, reviewer="sonnet")
    build(light, 3)
    light.board.reviewer_approves(c, profile="sonnet")
    r = light.tick()
    dids = [(a["did"], a["node"]) for a in r["actions"]]
    assert dids == [("verified", "alpha"), ("decided", "alpha"), ("landed", "alpha"), ("sent", "beta")], dids
    assert light.status() == "done"
    a = light.kinds("review.answered")[-1]
    assert a["card"] == c and a["node"] == "alpha"
    assert a["reviewer"] == "sonnet" and a["light"] is True
    assert a["verdict"] == "approve"
    ev_id = light.board.con.execute("select id from task_events where task_id=? and kind='completed'", (c,)).fetchone()[0]
    assert a["event"] == ev_id                            # the hand-off event this answer closed
    assert light.kinds("factory.landed")[-1]["node"] == "alpha"
    light.board.set(light.card("beta"), "running")
    assert light.tick()["actions"] == [] and len(light.kinds("review.answered")) == 1   # once


def test_a_changes_ask_by_the_light_reviewer_is_journaled_once(light):
    c = light.card()
    light.board.builder_ships(c, reviewer="sonnet")
    rid = light.board.run(c, "changes_requested", "a.py: set A to 3", profile="sonnet")
    light.board.ev(c, "changes_requested",
                   {"reason": "a.py: set A to 3", "implementer": "builder", "reviewer": "sonnet", "status": "ready"}, run=rid)
    light.board.set(c, "ready", "builder")
    assert light.tick()["actions"] == []                 # journaling is a side effect, like the approval path
    a = light.kinds("review.answered")[-1]
    assert a["card"] == c and a["node"] == "alpha"
    assert a["reviewer"] == "sonnet" and a["light"] is True
    assert a["verdict"] == "changes"
    ev_id = light.board.con.execute("select id from task_events where task_id=? and kind='changes_requested'", (c,)).fetchone()[0]
    assert a["event"] == ev_id                           # the hand-off event this answer was
    assert light.tick()["actions"] == [] and len(light.kinds("review.answered")) == 1   # once
    assert light.status() != "done" and not light.kinds("factory.landed")   # an ask lands nothing


def test_a_changes_ask_by_the_main_reviewer_is_not_light(rec_env):
    r = rec_env.tick()
    assert [a["did"] for a in r["actions"]] == ["sent"], r     # no reviewer_light in this plan
    c = rec_env.card()
    rec_env.board.set(c, "running")
    build(rec_env, 2)
    rec_env.board.builder_ships(c)                            # handed to the plan's reviewer
    rec_env.board.reviewer_asks(c, "a.py: set A to 3")        # the main one asks for changes
    rec_env.k.calls.clear()
    assert rec_env.tick()["actions"] == []
    a = rec_env.kinds("review.answered")[-1]
    assert a["card"] == c and a["node"] == "alpha"
    assert a["reviewer"] == "reviewer" and a["light"] is False
    assert a["verdict"] == "changes"
    assert rec_env.tick()["actions"] == [] and len(rec_env.kinds("review.answered")) == 1   # once


def test_a_card_answered_by_the_wrong_reviewer_is_raised(light):
    c = light.card()
    light.board.builder_ships(c, reviewer="sonnet")
    build(light, 3)
    light.board.run(c, "completed", "approved", profile="reviewer")   # the main one answered anyway
    light.board.ev(c, "completed", {"summary": "approved"})
    light.board.set(c, "done", "reviewer")
    r = light.tick()
    raised = [a for a in r["actions"] if a["did"] == "raised"]
    assert raised and raised[0]["kind"] == "wrong_reviewer"
    assert raised[0]["reason"] == "approved by reviewer, not this task's reviewer (sonnet)"
    assert light.status() != "done" and not light.kinds("review.answered") and not light.kinds("factory.landed")
    assert light.tick()["actions"] == []                  # raised once


def test_a_builder_self_approval_is_raised_naming_the_light_reviewer(light):
    c = light.card()
    light.board.builder_ships(c, reviewer=None)           # no hand-off at all
    build(light, 3)
    light.board.run(c, "completed", "done", profile="builder")
    light.board.ev(c, "completed", {"summary": "done"})
    light.board.set(c, "done", "builder")
    r = light.tick()
    raised = [a for a in r["actions"] if a["did"] == "raised"]
    assert raised and raised[0]["kind"] == "self_review"
    assert "the reviewer (sonnet) has not looked at it" in raised[0]["reason"]
    assert light.status() != "done"


def test_rebuild_generated_runs_the_plan_rebuild_in_the_card_worktree(tmp_path):
    """a card that changed web source landed a stale web_dist; the landing check now rebuilds first."""
    from plangraph import factory

    class P:
        meta = {"rebuild": "echo built > out.txt"}
    assert factory._rebuild_generated(P(), str(tmp_path)) is True
    assert (tmp_path / "out.txt").read_text().strip() == "built"
    P.meta = {"rebuild": "exit 3"}
    assert factory._rebuild_generated(P(), str(tmp_path)) is False
    P.meta = {}
    assert factory._rebuild_generated(P(), str(tmp_path)) is False
    assert factory._rebuild_generated(type("Q", (), {"meta": {"rebuild": "true"}})(), str(tmp_path / "gone")) is False
