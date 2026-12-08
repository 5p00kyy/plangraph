"""Intake v2, refine side: an open intake draft is redrafted with the owner's words.

`proposals.refine` supersedes the old draft (dropped with the feedback as its reason), keeps the feedback history
on the proposal as `refinements`, and leaves the old draft open when the reply does not apply. The API runs it as a
job (POST /api/proposal/refine -> {job}, GET /api/proposal/refine/{job}). The model runner is injected.
"""
import json
import time

import pytest
from fastapi.testclient import TestClient

from plangraph import api, intake, journal, proposals, service

PLAN = "Projects/Refine.md"

V1 = [
    {"op": "add", "parent": "root", "title": "Which DNS?", "fields": {
        "id": "dns-choice", "kind": "decision", "size": "S", "owner": "you", "option": ["AdGuard - filters ads", "router DNS - simplest"]},
     "desc": "Which DNS does the new house use?"},
    {"op": "add", "parent": "root", "title": "Network", "fields": {"id": "network"}},
    {"op": "add", "parent": "network", "title": "Set up AdGuard DNS", "fields": {
        "id": "adguard", "kind": "task", "size": "S", "needs": ["dns-choice"], "accept": ["you: names resolve"]}, "desc": "Install AdGuard."},
    {"op": "add", "parent": "network", "title": "Point DHCP at DNS", "fields": {
        "id": "dhcp-dns", "kind": "task", "size": "S", "needs": ["adguard"], "accept": ["you: a phone resolves names"]},
     "desc": "Hand out the DNS address."},
]
V2 = [
    {"op": "add", "parent": "root", "title": "Which DNS?", "fields": {
        "id": "dns-choice", "kind": "decision", "size": "S", "owner": "you", "option": ["AdGuard - filters ads", "router DNS - simplest"]},
     "desc": "Which DNS does the new house use?"},
    {"op": "add", "parent": "root", "title": "Network", "fields": {"id": "network"}},
    {"op": "add", "parent": "network", "title": "Set up DNS and DHCP", "fields": {
        "id": "dns", "kind": "task", "size": "M", "needs": ["dns-choice"], "accept": ["you: a phone resolves names"]}, "desc": "AdGuard plus DHCP."},
    {"op": "add", "parent": "network", "title": "Roll back to the old router", "fields": {
        "id": "rollback", "kind": "task", "size": "S", "needs": ["dns"], "accept": ["you: old router works again"]},
     "desc": "Fallback if DNS fails."},
]


@pytest.fixture()
def env(tmp_path, monkeypatch):
    monkeypatch.setattr(service, "VAULT", tmp_path)
    monkeypatch.setenv("PLANGRAPH_JOURNAL_DIR", str(tmp_path / "journal"))
    journal.last_error = None
    return tmp_path


def runner(*replies):
    calls, it, last = [], iter(replies), {"v": replies[-1]}

    def run(profile, qfile, timeout):
        calls.append(qfile.read_text(encoding="utf-8"))
        try:
            last["v"] = next(it)
        except StopIteration:
            pass
        return last["v"]

    return run, calls


@pytest.fixture()
def draft(env):
    run, _ = runner(json.dumps(V1))
    d = intake.draft_plan(PLAN, "set up the new house network", run, kind="project", critic=False)
    assert d["ok"], d
    return d["proposal"]


def test_refine_supersedes_the_old_draft_and_keeps_the_feedback(env, draft):
    run, calls = runner(json.dumps(V2))
    new = proposals.refine(PLAN, draft["id"], "merge the two DNS tasks and add a rollback step", runner=run)
    assert new["id"] != draft["id"] and new["status"] == "open" and new["supersedes"] == draft["id"]
    assert new["ops"] == V2 and new["request"] == draft["request"]
    assert [r["feedback"] for r in new["refinements"]] == ["merge the two DNS tasks and add a rollback step"]
    assert new["intake"]["kind"] == "project"                       # the kind (and so the gate) carries over
    old = proposals.get(PLAN, draft["id"])
    assert old["status"] == "dropped" and "merge the two DNS tasks" in old["drop_reason"] and new["id"] in old["drop_reason"]
    assert [p["id"] for p in proposals.list_proposals(PLAN)] == [new["id"]]       # exactly one open draft
    # the prompt carries the previous draft and the feedback
    assert "Set up AdGuard DNS" in calls[0] and "merge the two DNS tasks" in calls[0] and "YOUR PREVIOUS DRAFT" in calls[0]


def test_refinements_accumulate_across_rounds(env, draft):
    run, calls = runner(json.dumps(V2))
    p2 = proposals.refine(PLAN, draft["id"], "first", runner=run)
    p3 = proposals.refine(PLAN, p2["id"], "second", runner=run)
    assert [r["feedback"] for r in p3["refinements"]] == ["first", "second"]
    assert "1. first" in calls[1] and "2. second" in calls[1]


def test_refining_a_decided_proposal_is_refused(env, draft):
    proposals.drop(PLAN, draft["id"], "no thanks")
    called = []
    with pytest.raises(proposals.ProposalError, match="already dropped"):
        proposals.refine(PLAN, draft["id"], "x", runner=lambda *a: called.append(1) or "[]")
    assert not called


def test_a_reply_that_does_not_apply_keeps_the_old_draft_open_and_says_why(env, draft):
    run, calls = runner("I would rather talk about it.")
    with pytest.raises(proposals.ProposalError) as e:
        proposals.refine(PLAN, draft["id"], "drop the dns", runner=run)
    assert draft["id"] in str(e.value) and "still open" in str(e.value) and "could not read" in str(e.value)
    assert len(calls) == 2                                           # one repair round, then it gives up
    assert proposals.get(PLAN, draft["id"])["status"] == "open"
    assert len(proposals.list_proposals(PLAN)) == 1


def test_a_repair_round_can_rescue_a_bad_first_reply(env, draft):
    bad = [dict(o) for o in V2]
    bad[2] = {**bad[2], "fields": {**bad[2]["fields"], "needs": ["nope"]}}
    run, calls = runner(json.dumps(bad), json.dumps(V2))
    new = proposals.refine(PLAN, draft["id"], "add a rollback", runner=run)
    assert new["ops"] == V2 and len(calls) == 2 and "YOUR PREVIOUS ANSWER" in calls[1]


def test_empty_feedback_and_non_intake_proposals_are_refused(env, draft):
    with pytest.raises(proposals.ProposalError, match="feedback is required"):
        proposals.refine(PLAN, draft["id"], "   ", runner=lambda *a: "[]")
    other = proposals.create(PLAN, [{"op": "add", "parent": "root", "title": "X", "fields": {"id": "x"}}], reason="by hand")
    with pytest.raises(proposals.ProposalError, match="not an intake draft"):
        proposals.refine(PLAN, other["id"], "x", runner=lambda *a: "[]")


def test_refine_reports_progress_and_runs_the_gate(env, draft):
    states = []
    run, _ = runner(json.dumps(V2))
    new = proposals.refine(PLAN, draft["id"], "x", runner=run, on_state=states.append)
    assert states == ["refining", "checking"]
    assert "check_counts" in new and new["refinements"]               # the gate's fields and the history both survive


def test_a_project_refine_does_not_chase_prose_accept_lines(env, draft):
    run, calls = runner(json.dumps(V2))
    proposals.refine(PLAN, draft["id"], "x", runner=run)
    assert len(calls) == 1                                           # plain `you:` lines: no repair round


# ---------------------------------------------------------------------------------------------- api -----
@pytest.fixture()
def client(env):
    with api._JOBS_LOCK:
        api._REFINES.clear()
    return TestClient(api.app, client=("127.0.0.1", 50000))


def poll(client, job, timeout=10):
    end = time.time() + timeout
    while time.time() < end:
        s = client.get(f"/api/proposal/refine/{job}").json()
        if s["state"] in ("ready", "failed"):
            return s
        time.sleep(0.02)
    raise AssertionError(s)


def test_api_refine_is_a_job_that_ends_ready_with_the_new_proposal(client, draft, monkeypatch):
    run, _ = runner(json.dumps(V2))
    real = proposals.refine
    monkeypatch.setattr(proposals, "refine", lambda *a, **kw: real(*a, runner=run, **kw))
    r = client.post("/api/proposal/refine", json={"path": PLAN, "id": draft["id"], "feedback": "add a rollback"})
    assert r.status_code == 200 and set(r.json()) == {"job"}
    s = poll(client, r.json()["job"])
    assert s["state"] == "ready" and s["error"] is None and s["seconds"] >= 0
    assert s["proposal"]["supersedes"] == draft["id"] and s["proposal"]["ops"] == V2


def test_api_refine_accepts_a_proposal_object_or_id(client, draft, monkeypatch):
    run, _ = runner(json.dumps(V2))
    real = proposals.refine
    monkeypatch.setattr(proposals, "refine", lambda *a, **kw: real(*a, runner=run, **kw))
    r = client.post("/api/proposal/refine", json={"path": PLAN, "proposal": draft, "feedback": "x"})
    assert poll(client, r.json()["job"])["state"] == "ready"


def test_api_refine_failure_names_the_reason_and_the_old_draft_stays(client, draft, monkeypatch):
    run, _ = runner("nonsense")
    real = proposals.refine
    monkeypatch.setattr(proposals, "refine", lambda *a, **kw: real(*a, runner=run, **kw))
    r = client.post("/api/proposal/refine", json={"path": PLAN, "id": draft["id"], "feedback": "x"})
    s = poll(client, r.json()["job"])
    assert s["state"] == "failed" and "still open" in s["error"] and s["proposal"] is None
    assert proposals.get(PLAN, draft["id"])["status"] == "open"


def test_api_refine_refuses_decided_missing_and_unknown(client, draft):
    assert client.post("/api/proposal/refine", json={"path": PLAN, "id": draft["id"]}).status_code == 400
    assert client.post("/api/proposal/refine", json={"path": PLAN, "id": "p99", "feedback": "x"}).status_code in (400, 404)
    proposals.drop(PLAN, draft["id"], "done with it")
    r = client.post("/api/proposal/refine", json={"path": PLAN, "id": draft["id"], "feedback": "x"})
    assert r.status_code == 400 and "already dropped" in r.json()["detail"]
    assert client.get("/api/proposal/refine/nope").status_code == 404


def test_api_a_second_post_while_running_returns_the_same_job(client, draft, monkeypatch):
    import threading
    gate = threading.Event()
    monkeypatch.setattr(proposals, "refine", lambda *a, **kw: gate.wait(5) and {"id": "pX"})
    a = client.post("/api/proposal/refine", json={"path": PLAN, "id": draft["id"], "feedback": "x"}).json()
    b = client.post("/api/proposal/refine", json={"path": PLAN, "id": draft["id"], "feedback": "y"}).json()
    assert a == b
    gate.set()
    assert poll(client, a["job"])["state"] == "ready"
