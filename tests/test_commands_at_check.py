"""Changed commands never run at the checks either.

Covers the refusal in `verify.run` (and `service.verify`, `verify.gate` and `factory.recheck`), the rebuild
step (`factory._rebuild_generated`) and the landing `ci_check:` step (`service._land_card_branch`), and the
adversarial case: the commands change while the builder is working, the work is kept, nothing new runs, no
rework or round is used, and after `taking.seen` the landing carries on from where it stopped. A shared plan
only; an unshared plan still runs as `dispatch` does.
"""
from __future__ import annotations

import json
import shlex

import pytest

from plangraph import factory, journal, localnotes, model, people, service, shared, taking, verify
from tests.test_reconciler import P as LANE_P, _git, build, env  # noqa: F401

REL = "Shared/app.md"
SENTENCE = "The other person changed the commands this task runs. Look at them, then send it again"


def _share(rel: str, text: str, tmp_path) -> None:
    """Register `rel` as a shared plan on this machine (git is faked where the plan is used)."""
    from plangraph import paths
    clone = tmp_path / "clone"
    clone.mkdir(exist_ok=True)
    d = paths.state_dir()
    d.mkdir(parents=True, exist_ok=True)
    state = d / shared.STATE_NAME
    data = json.loads(state.read_text(encoding="utf-8")) if state.is_file() else {}
    data[rel] = {"url": "https://example.test/repo", "clone": str(clone), "seen": model.sha(text)}
    state.write_text(json.dumps(data), encoding="utf-8")
    shared._STATE_CACHE.clear()


def _fake_share(monkeypatch):
    monkeypatch.setattr(shared, "pull", lambda rel: False)
    monkeypatch.setattr(shared, "push", lambda rel, text, message: True)
    monkeypatch.setattr(service, "_push_wait", lambda: None)
    monkeypatch.setattr(service, "refresh_canvas", lambda rel: None)


class Small:
    pass


@pytest.fixture
def shared_plan(tmp_path, monkeypatch):
    """One machine with a shared plan: alice holds `first`, its commands kept in local notes."""
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("PLANGRAPH_JOURNAL_DIR", str(tmp_path / "journal"))
    vault = tmp_path / "vault"
    work = vault / "work"
    work.mkdir(parents=True)
    (work / "a.py").write_text("A = 1\n")
    monkeypatch.setattr(service, "VAULT", vault)
    monkeypatch.setattr(people, "me", lambda: "alice")
    _fake_share(monkeypatch)
    m = {k: tmp_path / f"ran_{k}" for k in ("accept", "test", "test_new", "rebuild", "ci", "ci_new")}

    def plan_text(*, test=None, ci=None) -> str:
        return (
            "---\n"
            "type: plan\n"
            "flow: lane\n"
            "autonomy: auto\n"
            f"workspace: dir:{work}\n"
            f"test: touch {shlex.quote(str(test or m['test']))}\n"
            f"rebuild: touch {shlex.quote(str(m['rebuild']))}\n"
            f"ci_check: touch {shlex.quote(str(ci or m['ci']))}\n"
            "---\n"
            "# Small\n\n"
            "## First\n"
            "id:: first\n"
            "status:: next\n"
            "code:: a.py\n"
            "card:: t_c1\n"
            f"accept:: run: touch {shlex.quote(str(m['accept']))}\n"
        )

    p = vault / REL
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(plan_text(), encoding="utf-8")
    _share(REL, plan_text(), tmp_path)
    # per-machine values live in the local notes on a shared plan (the shared text's own are dropped)
    localnotes.set_meta(REL, "flow", "lane")
    localnotes.set_meta(REL, "autonomy", "auto")
    localnotes.set_node(REL, "first", "card", "t_c1")
    res = taking.take(REL, "first")
    assert res["taken"] == "alice" and res["commands"]

    def swap(old: str, new: str) -> None:
        txt = p.read_text(encoding="utf-8")
        assert old in txt, old
        p.write_text(txt.replace(old, new, 1), encoding="utf-8")

    s = Small()
    s.vault, s.rel, s.markers = vault, REL, m
    s.plan_text = plan_text
    s.text = lambda: (vault / REL).read_text(encoding="utf-8")
    s.change_test = lambda: swap(f"test: touch {shlex.quote(str(m['test']))}",
                                 f"test: touch {shlex.quote(str(m['test_new']))}")
    s.change_ci = lambda: swap(f"ci_check: touch {shlex.quote(str(m['ci']))}",
                               f"ci_check: touch {shlex.quote(str(m['ci_new']))}")
    return s


# ---- verify.run, service.verify, verify.gate, recheck --------------------------------------------------

def test_verify_refuses_before_running_anything_and_is_not_a_red_result(shared_plan):
    shared_plan.change_test()
    with pytest.raises(verify.CommandsChanged) as exc:
        verify.run(shared_plan.rel, "first")
    assert str(exc.value) == SENTENCE
    assert not any(m.exists() for m in (shared_plan.markers["accept"], shared_plan.markers["test_new"],
                                        shared_plan.markers["ci"], shared_plan.markers["rebuild"]))
    assert journal.read_entries(shared_plan.rel, kinds=["verify.result"]) == []
    with pytest.raises(verify.CommandsChanged):
        service.verify(shared_plan.rel, "first")
    res = verify.gate(shared_plan.rel, "first")
    assert res["error"] == SENTENCE and "ok" not in res
    with pytest.raises(verify.CommandsChanged):
        factory.recheck(shared_plan.rel, "first")
    assert journal.read_entries(shared_plan.rel, kinds=["verify.result"]) == []


def test_verify_runs_again_after_taking_seen(shared_plan):
    shared_plan.change_test()
    taking.seen(shared_plan.rel, "first")
    rep = verify.run(shared_plan.rel, "first")
    assert rep["ok"] is True
    assert shared_plan.markers["accept"].exists() and shared_plan.markers["test_new"].exists()
    assert not shared_plan.markers["ci"].exists()          # ci check is a landing step, not a plain verify
    assert not shared_plan.markers["rebuild"].exists()


def test_an_unshared_plan_runs_even_when_its_commands_changed(shared_plan, monkeypatch):
    shared_plan.change_test()
    plan = service.load_plan(shared_plan.vault, shared_plan.rel)
    assert taking.commands_changed(plan, "first")               # the commands really differ from what was kept
    monkeypatch.setattr(shared, "entry", lambda rel: None)      # this machine's plan is not shared
    rep = verify.run(shared_plan.rel, "first", journal_result=False)
    assert rep["ok"] is True
    assert shared_plan.markers["accept"].exists() and shared_plan.markers["test_new"].exists()


def test_recheck_held_skips_a_refused_card_without_an_error(shared_plan, monkeypatch):
    shared_plan.change_test()
    monkeypatch.setattr(factory, "held_for_recheck",
                        lambda rel, plan, ix: [{"node": "first", "card": "t_c1", "why": ["check_red"], "dec_ts": 0}])
    assert factory.recheck_held(shared_plan.rel) == []
    assert journal.read_entries(shared_plan.rel, kinds=["factory.rechecked"]) == []
    assert not shared_plan.markers["accept"].exists()


# ---- the rebuild step at landing -----------------------------------------------------------------------

def test_rebuild_generated_refuses_before_running_the_rebuild(shared_plan):
    # find the task by its worktree:: when the caller names no id, as the old call site did
    wt = shared_plan.vault / "work"
    shared_plan.change_test()
    plan = service.load_plan(shared_plan.vault, shared_plan.rel)
    plan.nodes["first"].fields["worktree"] = [str(wt)]
    with pytest.raises(verify.CommandsChanged) as exc:
        factory._rebuild_generated(plan, str(wt))
    assert str(exc.value) == SENTENCE
    assert not shared_plan.markers["rebuild"].exists()
    taking.seen(shared_plan.rel, "first")
    plan = service.load_plan(shared_plan.vault, shared_plan.rel)
    plan.nodes["first"].fields["worktree"] = [str(wt)]
    assert factory._rebuild_generated(plan, str(wt)) is True
    assert shared_plan.markers["rebuild"].exists()


# ---- the lane flow and the landing paths ---------------------------------------------------------------

@pytest.fixture
def shared_lane(env, tmp_path, monkeypatch):
    """The lane fixture with a shared plan alice took; a real repo and card worktree."""
    return _shared(env, tmp_path, monkeypatch, lane=True)


@pytest.fixture
def shared_old(env, tmp_path, monkeypatch):
    """The same fixture on an old-flow plan (no `flow: lane`), with a real repo and card worktree."""
    return _shared(env, tmp_path, monkeypatch, lane=False)


def _shared(env, tmp_path, monkeypatch, *, lane: bool):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setattr(people, "me", lambda: "alice")
    _fake_share(monkeypatch)
    shared._STATE_CACHE.clear()
    journal._ENTRY_CACHE.clear()
    service._VIEW_CACHE.clear()
    m = {k: tmp_path / f"ran_{k}" for k in ("accept", "test", "test_new", "rebuild", "ci", "ci_new")}

    def plan_text(*, test=None, ci=None) -> str:
        return (
            "---\n"
            "type: plan\n"
            f"repo: {env.repo}\n"
            "board: plans\n"
            + ("flow: lane\n" if lane else "")
            + "autonomy: auto\n"
            "assignee: builder\n"
            "reviewer: reviewer\n"
            "workspace: worktrees:master\n"
            "commit_on_accept: true\n"
            "max_retries: 2\n"
            "max_runtime: 30m\n"
            f"test: touch {shlex.quote(str(test or m['test']))}\n"
            f"rebuild: touch {shlex.quote(str(m['rebuild']))}\n"
            f"ci_check: touch {shlex.quote(str(ci or m['ci']))}\n"
            "---\n"
            "# Lane\n\n"
            "## Alpha\n"
            "id:: alpha\n"
            "status:: next\n"
            "code:: a.py\n"
            "size:: S\n"
            f"accept:: run: touch {shlex.quote(str(m['accept']))}\n"
        )

    p = env.vault / LANE_P
    p.write_text(plan_text(), encoding="utf-8")
    _share(LANE_P, plan_text(), tmp_path)
    meta = {"repo": str(env.repo), "board": "plans", "autonomy": "auto", "assignee": "builder",
            "reviewer": "reviewer", "commit_on_accept": "true"}
    if lane:
        meta["flow"] = "lane"
    for key, value in meta.items():
        localnotes.set_meta(LANE_P, key, value)
    taken = taking.take(LANE_P, "alpha")
    assert taken["taken"] == "alice"
    shared._STATE_CACHE.clear()
    journal._ENTRY_CACHE.clear()
    service._VIEW_CACHE.clear()

    def swap(old: str, new: str) -> None:
        txt = p.read_text(encoding="utf-8")
        assert old in txt, old
        p.write_text(txt.replace(old, new, 1), encoding="utf-8")

    env.markers, env.plan_text = m, plan_text
    env.edit_test = lambda: swap(f"test: touch {shlex.quote(str(m['test']))}",
                                 f"test: touch {shlex.quote(str(m['test_new']))}")
    env.edit_ci = lambda: swap(f"ci_check: touch {shlex.quote(str(m['ci']))}",
                               f"ci_check: touch {shlex.quote(str(m['ci_new']))}")

    def set_meta(key: str, value: str) -> None:
        localnotes.set_meta(LANE_P, key, value)
        shared._STATE_CACHE.clear()
        journal._ENTRY_CACHE.clear()
        service._VIEW_CACHE.clear()

    env.set_meta = set_meta
    env.board_count = lambda: env.board.con.execute("select count(*) from tasks").fetchone()[0]
    return env


def test_commands_changed_while_the_builder_works_holds_the_landing_until_seen(shared_lane):
    env = shared_lane
    assert [a["did"] for a in env.tick()["actions"]] == ["sent"]
    card = env.card()
    env.board.set(card, "running")
    build(env, 3)                                           # the builder's work: A = 3 in its worktree
    env.edit_test()                                         # the other person changes the test command
    env.board.builder_ships(card)
    env.board.reviewer_approves(card)
    m = env.markers

    r = env.tick()
    held = [a for a in r["actions"] if a.get("did") == "held"]
    assert held and held[0]["reason"] == SENTENCE, r
    # the work it did is kept, nothing new ran, no rework or round was used up, nothing failed or landed
    assert (env.wt("alpha") / "a.py").read_text() == "A = 3\n"
    assert not any(m[k].exists() for k in ("accept", "test_new", "rebuild", "ci"))
    assert env.kinds("decision.made") == [] and env.kinds("factory.landed") == []
    assert env.kinds("factory.rework") == [] and env.kinds("factory.land_failed") == []
    assert env.kinds("factory.raised") == [] and env.kinds("verify.result") == []
    assert env.board.con.execute("select count(*) from task_events where kind='changes_requested'").fetchone()[0] == 0
    assert env.status() == "next" and "taken:: alice" in (env.vault / LANE_P).read_text(encoding="utf-8")
    assert _git(env.repo, "show", "master:a.py") == "A = 1"

    taking.seen(LANE_P, "alpha")
    r = env.tick()
    assert any(a.get("did") == "landed" for a in r["actions"]), r
    assert env.status() == "done"
    assert all(m[k].exists() for k in ("accept", "test_new", "rebuild", "ci"))
    assert _git(env.repo, "show", "master:a.py") == "A = 3"
    assert env.kinds("factory.rework") == [] and env.kinds("factory.landed")


def test_a_landing_check_refusal_keeps_the_work_and_carries_on_after_seen(shared_lane):
    env = shared_lane
    assert [a["did"] for a in env.tick()["actions"]] == ["sent"]
    card = env.card()
    env.board.set(card, "running")
    build(env, 3)
    p = env.vault / LANE_P
    txt = p.read_text(encoding="utf-8")
    p.write_text(txt.replace(f"rebuild: touch {shlex.quote(str(env.markers['rebuild']))}\n", ""), encoding="utf-8")
    env.edit_test()
    env.board.builder_ships(card)
    env.board.reviewer_approves(card)
    m = env.markers

    r = env.tick()
    held = [a for a in r["actions"] if a.get("did") == "held"]
    assert held and held[0]["reason"] == SENTENCE, r
    assert (env.wt("alpha") / "a.py").read_text() == "A = 3\n"
    assert not any(m[k].exists() for k in ("accept", "test_new", "ci"))
    assert env.kinds("verify.result") == [] and env.kinds("factory.rework") == []
    assert env.kinds("factory.land_failed") == [] and env.kinds("factory.raised") == []
    assert env.kinds("decision.made") == [] and env.kinds("factory.landed") == []

    taking.seen(LANE_P, "alpha")
    r = env.tick()
    assert any(a.get("did") == "landed" for a in r["actions"]), r
    assert env.status() == "done" and _git(env.repo, "show", "master:a.py") == "A = 3"
    assert all(m[k].exists() for k in ("accept", "test_new", "ci"))


def test_rebuild_generated_refuses_in_the_lane_landing(shared_lane):
    env = shared_lane
    assert [a["did"] for a in env.tick()["actions"]] == ["sent"]
    wt = env.wt("alpha")
    env.edit_test()
    with pytest.raises(verify.CommandsChanged):
        factory._rebuild_generated(env.plan(), str(wt))
    assert not env.markers["rebuild"].exists()


def test_land_card_branch_refuses_before_ci_check_and_merges_after_seen(shared_lane):
    env = shared_lane
    assert [a["did"] for a in env.tick()["actions"]] == ["sent"]
    wt = env.wt("alpha")
    build(env, 3)
    _git(wt, "add", "a.py")
    _git(wt, "commit", "-qm", "work")
    env.edit_ci()
    plan = env.plan()
    with pytest.raises(verify.CommandsChanged) as exc:
        service._land_card_branch(str(env.repo), str(wt), plan, ci_gate=True, node="alpha")
    assert str(exc.value) == SENTENCE
    assert not env.markers["ci_new"].exists() and wt.is_dir()          # ci_check never ran; the work is kept
    assert _git(env.repo, "show", "master:a.py") == "A = 1"

    taking.seen(LANE_P, "alpha")
    assert service._land_card_branch(str(env.repo), str(wt), env.plan(), ci_gate=True, node="alpha") is None
    assert env.markers["ci_new"].exists()
    assert _git(env.repo, "show", "master:a.py") == "A = 3"


def test_old_flow_landing_refusal_holds_without_a_failed_landing(shared_lane, monkeypatch):
    """`factory._land` (old flow) uses the same refusal: no factory.land_failed, no rework, work kept."""
    env = shared_lane
    assert [a["did"] for a in env.tick()["actions"]] == ["sent"]
    card = env.card()
    build(env, 3)
    env.edit_test()
    out = factory._land(LANE_P, "alpha", card, {"tier": "T0"}, {"summary": "ok"}, {"verdict": "approve"})
    assert out["did"] == "held" and out["reason"] == SENTENCE
    assert env.kinds("factory.land_failed") == [] and env.kinds("factory.landed") == []
    assert env.kinds("factory.rework") == []
    assert (env.wt("alpha") / "a.py").read_text() == "A = 3\n"
    assert not env.markers["rebuild"].exists() and not env.markers["ci"].exists()


# ---- the old flow: the tick's landing check, its decision and its rework --------------------------------

def test_old_flow_refused_landing_check_is_held_not_red(shared_old):
    """No `flow: lane`: a refused landing check is held, not journaled as a red verify and stopped."""
    env = shared_old
    assert [a["did"] for a in env.tick()["actions"]] == ["sent"]
    card = env.card()
    env.board.set(card, "running")
    build(env, 3)
    env.board.set(card, "done")
    env.edit_test()
    m = env.markers

    r = env.tick()
    held = [a for a in r["actions"] if a.get("did") == "held"]
    assert held and held[0]["reason"] == SENTENCE, r
    assert "verified" not in [a["did"] for a in r["actions"]] and "stopped" not in [a["did"] for a in r["actions"]]
    assert env.kinds("verify.result") == [] and env.kinds("decision.made") == []
    assert env.kinds("factory.rework") == [] and env.kinds("factory.raised") == []
    assert not any(m[k].exists() for k in ("accept", "test_new", "rebuild", "ci"))
    assert (env.wt("alpha") / "a.py").read_text() == "A = 3\n"
    assert env.status() == "next" and "taken:: alice" in (env.vault / LANE_P).read_text(encoding="utf-8")

    r = env.tick()                                             # still waiting for the holder to look
    assert [a for a in r["actions"] if a.get("did") == "held"], r
    assert env.kinds("verify.result") == []

    taking.seen(LANE_P, "alpha")
    r = env.tick()
    verified = [a for a in r["actions"] if a.get("did") == "verified"]
    assert verified and verified[0]["ok"] is True, r
    v = env.kinds("verify.result")
    assert len(v) == 1 and v[0]["ok"] is True
    assert m["accept"].exists() and m["test_new"].exists()


def test_old_flow_refused_landing_lands_on_the_tick_after_seen(shared_old):
    """The tick does not journal the decision while commands wait, so the landing resumes after `taking.seen`."""
    env = shared_old
    assert [a["did"] for a in env.tick()["actions"]] == ["sent"]
    card = env.card()
    env.board.set(card, "running")
    build(env, 3)
    env.board.set(card, "done")
    r = env.tick()
    rq = next(a for a in r["actions"] if a.get("did") == "review requested")
    rc = rq["card"]
    assert env.kinds("verify.result")[-1]["ok"] is True
    env.board.reviewer_approves(rc)
    env.edit_test()

    r = env.tick()
    held = [a for a in r["actions"] if a.get("did") == "held"]
    assert held and held[0]["reason"] == SENTENCE, r
    assert env.kinds("decision.made") == [] and env.kinds("factory.landed") == []
    assert env.kinds("factory.land_failed") == [] and env.kinds("factory.rework") == []
    assert env.status() == "next" and _git(env.repo, "show", "master:a.py") == "A = 1"
    assert not env.markers["test_new"].exists() and not env.markers["ci"].exists()
    assert (env.wt("alpha") / "a.py").read_text() == "A = 3\n"

    r = env.tick()                                             # no decision was journaled: still held
    assert [a for a in r["actions"] if a.get("did") == "held"], r
    assert env.kinds("decision.made") == [] and env.status() == "next"

    taking.seen(LANE_P, "alpha")
    r = env.tick()
    assert any(a.get("did") == "landed" for a in r["actions"]), r
    assert env.status() == "done" and _git(env.repo, "show", "master:a.py") == "A = 3"
    assert env.markers["accept"].exists() and env.markers["ci"].exists()
    assert not env.markers["test_new"].exists()                # the check was green before the change: not rerun
    assert env.kinds("factory.rework") == [] and env.kinds("factory.land_failed") == []


def test_old_flow_rework_refuses_before_the_brief_and_creates_no_card(shared_old):
    env = shared_old
    assert [a["did"] for a in env.tick()["actions"]] == ["sent"]
    card = env.card()
    env.board.set(card, "running")
    build(env, 3)
    env.board.set(card, "done")
    env.edit_test()
    n_tasks = env.board_count()

    out = factory._rework(LANE_P, "alpha", ["set A to 3"], reason_by="owner")
    assert out["did"] == "held" and out["reason"] == SENTENCE, out
    assert not env.markers["test_new"].exists()           # the changed test command never ran
    assert env.board_count() == n_tasks                   # no rework card
    assert env.kinds("factory.rework") == []              # no round used
    assert env.card() == card and env.status() == "next"
    assert (env.wt("alpha") / "a.py").read_text() == "A = 3\n"

    taking.seen(LANE_P, "alpha")
    out = factory._rework(LANE_P, "alpha", ["set A to 3"], reason_by="owner")
    assert out["did"] == "rework" and out["round"] == 2, out
    assert env.markers["test_new"].exists()               # the brief probe runs once the change is seen
    assert env.board_count() == n_tasks + 1
    assert env.kinds("factory.rework") and env.card() == out["card"]


def test_old_flow_owner_send_back_refuses_before_the_rework(shared_old):
    env = shared_old
    assert [a["did"] for a in env.tick()["actions"]] == ["sent"]
    card = env.card()
    env.board.set(card, "running")
    build(env, 3)
    env.board.set(card, "done")
    env.set_meta("autonomy", "off")                       # send back goes straight to a builder card
    env.edit_test()
    n_tasks = env.board_count()

    r = factory.send_back(LANE_P, "alpha", "set A to 3")
    assert r["did"] == "held" and r["ok"] is False and r["reason"] == SENTENCE, r
    assert not env.markers["test_new"].exists() and env.board_count() == n_tasks
    assert env.kinds("factory.rework") == [] and env.kinds("owner.action") == []

    taking.seen(LANE_P, "alpha")
    r = factory.send_back(LANE_P, "alpha", "set A to 3")
    assert r["did"] == "rework" and r["ok"] is True and r["round"] == 2, r
    assert env.markers["test_new"].exists()


def test_old_flow_owner_lead_refuses_and_sends_the_fixes_after_seen(shared_old):
    env = shared_old
    assert [a["did"] for a in env.tick()["actions"]] == ["sent"]
    card = env.card()
    env.board.set(card, "running")
    build(env, 3)
    env.board.set(card, "done")
    sb = factory.send_back(LANE_P, "alpha", "set A to 3")  # commands unchanged: the lead card is made
    assert sb["did"] == "lead asked" and sb["ok"] is True, sb
    lead = sb["card"]
    env.board.reviewer_approves(lead, summary="VERDICT: changes\n1. a.py: set A to 3\n- ran: ok")
    env.edit_test()
    n_tasks = env.board_count()

    r = env.tick()
    held = [a for a in r["actions"] if a.get("did") == "held"]
    assert held and held[0]["reason"] == SENTENCE, r
    assert not env.markers["test_new"].exists() and env.board_count() == n_tasks
    assert env.kinds("factory.rework") == [] and env.card() == card

    r = env.tick()                                         # the lead card stays pending: its fix is not lost
    assert [a for a in r["actions"] if a.get("did") == "held"], r
    assert env.kinds("factory.rework") == [] and env.board_count() == n_tasks

    taking.seen(LANE_P, "alpha")
    r = env.tick()
    rw = [a for a in r["actions"] if a.get("did") == "rework"]
    assert rw and rw[0]["round"] == 2, r
    assert env.markers["test_new"].exists() and env.card() == rw[0]["card"]
    assert env.kinds("factory.rework")[-1].get("lead_card") == lead


def _change_test_at_risk(env, monkeypatch):
    """Change `test:` once, between the tick's command check and its landing or rework call."""
    from plangraph import risk
    real, fired = risk.score, []
    def score(*a, **k):
        if not fired:
            fired.append(True)
            env.edit_test()
        return real(*a, **k)

    monkeypatch.setattr(risk, "score", score)


def test_old_flow_land_held_by_a_change_after_the_check_lands_once_seen(shared_old, monkeypatch):
    """The commands change after the tick's own check: the held landing is not lost, it lands after seen."""
    env = shared_old
    assert [a["did"] for a in env.tick()["actions"]] == ["sent"]
    card = env.card()
    env.board.set(card, "running")
    build(env, 3)
    env.board.set(card, "done")
    r = env.tick()
    rc = next(a for a in r["actions"] if a.get("did") == "review requested")["card"]
    assert env.kinds("verify.result")[-1]["ok"] is True
    env.board.reviewer_approves(rc)
    _change_test_at_risk(env, monkeypatch)

    r = env.tick()
    held = [a for a in r["actions"] if a.get("did") == "held"]
    assert held and held[0]["reason"] == SENTENCE, r
    assert env.kinds("factory.held") and env.kinds("factory.landed") == []
    assert env.kinds("factory.land_failed") == [] and env.kinds("factory.rework") == []
    assert env.status() == "next" and _git(env.repo, "show", "master:a.py") == "A = 1"
    assert not env.markers["test_new"].exists() and not env.markers["ci"].exists()
    assert (env.wt("alpha") / "a.py").read_text() == "A = 3\n"

    r = env.tick()                                             # still waiting for the holder to look
    assert [a for a in r["actions"] if a.get("did") == "held"], r
    assert len(env.kinds("decision.made")) == 1 and env.status() == "next"

    taking.seen(LANE_P, "alpha")
    r = env.tick()
    assert any(a.get("did") == "landed" for a in r["actions"]), r
    assert env.status() == "done" and _git(env.repo, "show", "master:a.py") == "A = 3"
    assert env.markers["ci"].exists() and not env.markers["test_new"].exists()


def test_old_flow_rework_held_by_a_change_after_the_check_runs_once_seen(shared_old, monkeypatch):
    """Same race on a `changes` verdict: the rework decision is not consumed and goes out after seen."""
    env = shared_old
    assert [a["did"] for a in env.tick()["actions"]] == ["sent"]
    card = env.card()
    env.board.set(card, "running")
    build(env, 3)
    env.board.set(card, "done")
    r = env.tick()
    rc = next(a for a in r["actions"] if a.get("did") == "review requested")["card"]
    env.board.reviewer_approves(rc, summary="VERDICT: changes\n1. a.py: set A to 3\n- ran: ok")
    n_tasks = env.board_count()
    _change_test_at_risk(env, monkeypatch)

    r = env.tick()
    held = [a for a in r["actions"] if a.get("did") == "held"]
    assert held and held[0]["reason"] == SENTENCE, r
    assert env.kinds("factory.held") and env.kinds("factory.rework") == []
    assert not env.markers["test_new"].exists() and env.board_count() == n_tasks
    assert env.card() == card and env.status() == "next"
    assert (env.wt("alpha") / "a.py").read_text() == "A = 3\n"

    r = env.tick()                                             # still waiting for the holder to look
    assert [a for a in r["actions"] if a.get("did") == "held"], r
    assert len(env.kinds("decision.made")) == 1 and env.kinds("factory.rework") == []
    assert not env.markers["test_new"].exists() and env.board_count() == n_tasks

    taking.seen(LANE_P, "alpha")
    r = env.tick()
    rw = [a for a in r["actions"] if a.get("did") == "rework"]
    assert rw and rw[0]["round"] == 2, r
    assert env.markers["test_new"].exists() and env.card() == rw[0]["card"]
    assert env.kinds("factory.rework")


def test_old_flow_red_verify_after_a_command_change_holds_and_then_reworks(shared_old):
    """A red verify from before the change is not turned into a stop or a rework until the holder looks."""
    env = shared_old
    assert [a["did"] for a in env.tick()["actions"]] == ["sent"]
    card = env.card()
    env.board.set(card, "running")
    build(env, 3)
    env.board.set(card, "done")
    # a failing accept line set through the engine is this person's own edit: it runs and journals red
    service.apply(LANE_P, [{"op": "set", "node": "alpha", "field": "accept", "value": "run: exit 3"}], actor="web")
    rep = factory.recheck(LANE_P, "alpha")
    assert rep["ok"] is False
    assert env.kinds("verify.result")[-1]["ok"] is False
    env.edit_test()                                        # the other person changes the test command
    n_tasks = env.board_count()

    r = env.tick()
    held = [a for a in r["actions"] if a.get("did") == "held"]
    assert held and held[0]["reason"] == SENTENCE, r
    assert env.kinds("decision.made") == [] and env.kinds("factory.rework") == []
    assert not env.markers["test_new"].exists() and env.board_count() == n_tasks

    taking.seen(LANE_P, "alpha")
    r = env.tick()
    rw = [a for a in r["actions"] if a.get("did") == "rework"]
    assert rw and rw[0]["reason_by"] == "checks" and rw[0]["round"] == 2, r
    assert env.markers["test_new"].exists() and env.card() == rw[0]["card"]
