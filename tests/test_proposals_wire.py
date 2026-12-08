"""Proposals are reachable (API routes, CLI verbs) and the gate holds on every apply path: API /api/apply,
`plangraph apply --write`, `plangraph add --write`, MCP plan_apply / plan_add. Owner status edits still land."""
import json
import shutil
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

FIX = Path(__file__).parent / "fixtures" / "vault"
P = "Projects/Demo/Plan.md"

ADD = {"op": "add", "parent": "build", "title": "Docs page", "reason": "the demo needs docs",
       "fields": {"id": "docs-page", "kind": "task", "size": "S", "needs": ["api"], "code": ["docs/page.md"],
                  "accept": ["file: docs/page.md"]}, "desc": "Write docs/page.md."}
SIZE = {"op": "set", "node": "api", "field": "size", "value": "L", "reason": "bigger than it looked"}
REOPEN = {"op": "status", "node": "design", "value": "next", "reason": "design was revisited"}   # design is done
DONE_API = {"op": "status", "node": "api", "value": "done"}                                       # normal landing


@pytest.fixture()
def env(tmp_path, monkeypatch):
    d = tmp_path / "vault"
    shutil.copytree(FIX, d)
    (d / ".plangraph-scratch").write_text("")
    monkeypatch.setenv("PLANGRAPH_JOURNAL_DIR", str(tmp_path / "journal"))
    monkeypatch.setenv("PLANGRAPH_HOST", "127.0.0.1")
    monkeypatch.delenv("PLANGRAPH_TOKEN", raising=False)
    from plangraph import api, journal, overlays, proposals, service
    monkeypatch.setattr(service, "VAULT", d)
    monkeypatch.setattr(overlays, "kanban_lookup", lambda ids: {})
    journal.last_error = None
    client = TestClient(api.app, client=("127.0.0.1", 50000))
    return type("E", (), {"d": d, "client": client, "proposals": proposals, "svc": service, "journal": journal,
                          "text": lambda self, p=P: (d / p).read_text(encoding="utf-8")})()


def post(e, url, **body):
    return e.client.post(url, json=body)


# ------------------------------------------------------------------------------------------------ API: apply --
def test_apply_that_does_not_fire_the_gate_writes_as_before(env):
    r = post(env, "/api/apply", path=P, ops=[ADD], dry_run=False)
    assert r.status_code == 200 and r.json()["written"] and "### Docs page" in env.text()
    assert env.proposals.list_proposals(P, "all") == []


def test_marking_a_node_done_is_never_gated(env):
    r = post(env, "/api/apply", path=P, ops=[DONE_API], dry_run=False)
    assert r.status_code == 200 and "written" in r.json()
    assert env.proposals.list_proposals(P, "all") == []
    assert "status:: done" in env.text()


def test_apply_that_fires_the_gate_is_held_as_202_and_writes_nothing(env):
    before = env.text()
    r = post(env, "/api/apply", path=P, ops=[REOPEN], dry_run=False)
    j = r.json()
    assert r.status_code == 202 and j["applied"] is False and j["proposal_id"] == "p1"
    assert "reopens finished work" in j["gates"][0] and "Held as proposal p1" in j["message"]
    assert env.text() == before and env.journal.revisions(P) == []
    assert env.proposals.get(P, "p1")["actor"] == "web"


def test_dry_run_never_stores_a_proposal_and_reports_the_gates(env):
    r = post(env, "/api/apply", path=P, ops=[REOPEN], dry_run=True)
    assert r.status_code == 200 and r.json()["gates"] and "diff" in r.json() and r.json()["dry_run"] is True
    assert env.proposals.list_proposals(P, "all") == []
    ok = post(env, "/api/apply", path=P, ops=[ADD], dry_run=True).json()
    assert ok["gates"] == []


def test_apply_from_a_model_source_is_held(env):
    r = post(env, "/api/apply", path=P, ops=[ADD], source="draft")
    assert r.status_code == 202 and "model draft" in r.json()["gates"][0]
    assert "### Docs page" not in env.text()


def test_apply_errors_keep_their_status_codes(env):
    assert post(env, "/api/apply", path=P, ops=[{"op": "set", "node": "ghost", "field": "size", "value": "S"}]).status_code == 400
    assert post(env, "/api/apply", path=P, ops=[ADD], base={P: "0" * 16}).status_code == 409
    assert post(env, "/api/apply", ops=[ADD]).status_code == 400            # no path
    assert post(env, "/api/apply", path="../etc/passwd", ops=[ADD]).status_code in (400, 404)


# ---------------------------------------------------------------------------------------- API: proposal routes --
def _held(env, ops=None):
    return post(env, "/api/apply", path=P, ops=ops or [REOPEN]).json()["proposal_id"]


def test_list_and_get_with_preview(env):
    pid = _held(env)
    lst = env.client.get("/api/proposals", params={"path": P}).json()
    assert lst["counts"]["open"] == 1 and [x["id"] for x in lst["items"]] == [pid]
    assert env.client.get("/api/proposals", params={"path": P, "status": "dropped"}).json()["items"] == []
    assert env.client.get("/api/proposals", params={"path": P, "status": "weird"}).status_code == 400
    one = env.client.get("/api/proposal", params={"path": P, "id": pid}).json()
    assert one["can_accept"] is True and one["stale"] is False and one["now"]["diff"] and one["impact"] and one["gates"]
    assert env.client.get("/api/proposal", params={"path": P, "id": "p99"}).status_code == 404


def test_accept_writes_one_revision(env):
    pid = _held(env, [REOPEN, SIZE])
    r = post(env, "/api/proposal/accept", path=P, id=pid)
    assert r.status_code == 200 and r.json()["proposal"]["status"] == "accepted"
    t = env.text()
    assert "size:: L" in t and "status:: done" not in t.split("## Build")[0]
    (rev,) = env.journal.revisions(P)
    assert rev["actor"] == "web" and len(rev["ops"]) == 2
    assert post(env, "/api/proposal/accept", path=P, id=pid).status_code == 400    # already decided


def test_accept_with_problems_needs_override(env):
    p = env.proposals.create(P, [ADD], problems=["shares a file with an open task"], source="draft")
    r = post(env, "/api/proposal/accept", path=P, id=p["id"])
    assert r.status_code == 400 and "override" in r.json()["detail"]
    assert "### Docs page" not in env.text()
    r = post(env, "/api/proposal/accept", path=P, id=p["id"], override=True)
    assert r.status_code == 200 and r.json()["proposal"]["overridden"] is True and "### Docs page" in env.text()


def test_stale_accept_is_409_with_plain_words_and_can_redraft(env):
    pid = _held(env)
    (env.d / P).write_text(env.text().replace("Ship the demo.", "Ship the demo, carefully."), encoding="utf-8")
    r = post(env, "/api/proposal/accept", path=P, id=pid)
    assert r.status_code == 409
    assert "the plan changed since this was drafted" in r.json()["detail"] and r.json()["can_redraft"] is False
    assert env.proposals.get(P, pid)["status"] == "open"
    # a draft keeps its request, so it can be asked again
    q = env.proposals.create(P, [ADD], request="add docs", source="draft")
    (env.d / P).write_text(env.text() + "\n", encoding="utf-8")
    r = post(env, "/api/proposal/accept", path=P, id=q["id"])
    assert r.status_code == 409 and r.json()["can_redraft"] is True


def test_drop_needs_a_reason(env):
    pid = _held(env)
    assert post(env, "/api/proposal/drop", path=P, id=pid).status_code == 400
    assert post(env, "/api/proposal/drop", path=P, id=pid, reason="  ").status_code == 400
    r = post(env, "/api/proposal/drop", path=P, id=pid, reason="not now")
    assert r.status_code == 200 and r.json()["status"] == "dropped" and r.json()["drop_reason"] == "not now"
    assert env.proposals.list_proposals(P) == []


def test_redraft_route(env, monkeypatch):
    from plangraph import proposals
    pid = _held(env)
    assert post(env, "/api/proposal/redraft", path=P, id=pid).status_code == 400     # made by hand: no request kept
    assert post(env, "/api/proposal/redraft", path=P, id="p99").status_code == 404
    calls = []
    monkeypatch.setattr(proposals, "redraft", lambda path, i, **k: calls.append((path, i)) or {"id": "p2"})
    assert post(env, "/api/proposal/redraft", path=P, id=pid).json() == {"id": "p2"} and calls == [(P, pid)]


def test_proposal_writes_follow_the_write_guard(env):
    pid = _held(env)
    evil = {"Origin": "https://evil.example"}
    for url, body in (("/api/proposal/accept", {"path": P, "id": pid}), ("/api/proposal/drop", {"path": P, "id": pid, "reason": "x"}),
                      ("/api/proposal/redraft", {"path": P, "id": pid})):
        assert env.client.post(url, json=body, headers=evil).status_code == 403
        assert env.client.post(url, content=json.dumps(body), headers={"Content-Type": "text/plain"}).status_code == 415
    assert env.proposals.get(P, pid)["status"] == "open"


def test_proposal_writes_need_the_token_off_loopback(env, monkeypatch):
    pid = _held(env)
    monkeypatch.setenv("PLANGRAPH_HOST", "0.0.0.0")
    monkeypatch.setenv("PLANGRAPH_TOKEN", "s3cret")
    assert post(env, "/api/proposal/accept", path=P, id=pid).status_code == 403
    r = env.client.post("/api/proposal/accept", json={"path": P, "id": pid}, headers={"X-Plangraph-Token": "s3cret"})
    assert r.status_code == 200
    assert env.client.get("/api/proposals", params={"path": P}).status_code == 200           # reads stay open


def test_paths_are_safe(env):
    for bad in ("../outside.md", "/etc/passwd", "Projects/../../x.md"):
        assert env.client.get("/api/proposals", params={"path": bad}).status_code in (400, 404), bad
        assert post(env, "/api/proposal/drop", path=bad, id="p1", reason="x").status_code in (400, 404), bad


# ------------------------------------------------------------------------------------------------------- CLI --
def run(capsys, *argv):
    from plangraph import cli
    code = cli.main(list(argv))
    cap = capsys.readouterr()
    assert "Traceback" not in cap.out + cap.err
    return code, cap.out.strip()


def test_cli_apply_write_holds_when_the_gate_fires(env, capsys):
    before = env.text()
    code, out = run(capsys, "apply", P, json.dumps([REOPEN]), "--write")
    assert code == 0 and out.startswith("held as proposal p1: it reopens finished work")
    assert env.text() == before and env.proposals.get(P, "p1")["actor"] == "cli"


def test_cli_apply_dry_run_mentions_the_gate_and_stores_nothing(env, capsys):
    code, out = run(capsys, "apply", P, json.dumps([REOPEN]))
    assert code == 0 and out.startswith("DRY RUN") and "held as a proposal" in out
    assert env.proposals.list_proposals(P, "all") == []
    code, out = run(capsys, "apply", P, json.dumps([ADD]))
    assert "held as a proposal" not in out


def test_cli_owner_status_edits_still_land(env, capsys):
    code, out = run(capsys, "apply", P, json.dumps([DONE_API]), "--write")
    assert code == 0 and out.startswith("WRITTEN") and "Status: api" in out
    code, out = run(capsys, "apply", P, json.dumps([{"op": "status", "node": "ui", "value": "active"}]), "--write")
    assert code == 0 and out.startswith("WRITTEN")
    assert env.proposals.list_proposals(P, "all") == []


def test_cli_add_write_applies_and_dry_run_does_not(env, capsys):
    code, out = run(capsys, "add", P, "build", "Docs page", "--accept", "file: docs/page.md", "--write")
    assert code == 0 and out.startswith("WRITTEN") and "Docs page" in env.text()


def test_cli_proposals_list_and_show(env, capsys):
    run(capsys, "apply", P, json.dumps([REOPEN]), "--write")
    code, out = run(capsys, "proposals", P)
    assert code == 0 and out.splitlines()[0] == "1 open, 0 accepted, 0 dropped" and out.splitlines()[1].startswith("p1  open")
    code, out = run(capsys, "proposals", P, "--json")
    assert json.loads(out)["items"][0]["id"] == "p1"
    code, out = run(capsys, "proposal", P, "p1")
    assert code == 0 and "Held because: it reopens finished work" in out and "--accept" in out and "Diff:" in out
    code, out = run(capsys, "proposal", P, "p99")
    assert code == 1 and out.startswith("ERROR: ")


def test_cli_proposal_accept_and_drop(env, capsys):
    run(capsys, "apply", P, json.dumps([REOPEN]), "--write")
    code, out = run(capsys, "proposal", P, "p1", "--accept")
    assert code == 0 and out.startswith("accepted p1: WRITTEN") and env.proposals.get(P, "p1")["decided_by"] == "cli"
    run(capsys, "apply", P, json.dumps([{"op": "status", "node": "design", "value": "done"}]), "--write")
    run(capsys, "apply", P, json.dumps([REOPEN]), "--write")
    code, out = run(capsys, "proposal", P, "p2", "--drop", "")
    assert code == 1 and "reason" in out
    code, out = run(capsys, "proposal", P, "p2", "--drop", "wrong call")
    assert code == 0 and out == "dropped p2: wrong call"


def test_cli_proposal_stale_and_override(env, capsys):
    p = env.proposals.create(P, [ADD], problems=["clash"], source="draft", request="add docs")
    code, out = run(capsys, "proposal", P, p["id"], "--accept")
    assert code == 1 and "override" in out
    code, out = run(capsys, "proposal", P, p["id"], "--override")
    assert code == 1 and "--override goes with --accept" in out
    (env.d / P).write_text(env.text() + "\n", encoding="utf-8")
    code, out = run(capsys, "proposal", P, p["id"], "--accept", "--override")
    assert code == 1 and "the plan changed since this was drafted" in out and "--redraft" in out
    assert "### Docs page" not in env.text()


def test_cli_redraft(env, capsys, monkeypatch):
    from plangraph import proposals
    p = env.proposals.create(P, [ADD], request="add docs", source="draft")
    monkeypatch.setattr(proposals, "redraft", lambda path, pid, **k: {"id": "p2"})
    code, out = run(capsys, "proposal", P, p["id"], "--redraft")
    assert code == 0 and out.startswith(f"re-drafted {p['id']} as p2")


# ------------------------------------------------------------------------------------------------------- MCP --
def test_mcp_plan_apply_holds_and_does_not_write(env):
    from plangraph import mcp_server as m
    before = env.text()
    out = m.plan_apply(P, [REOPEN], dry_run=False)
    assert out.startswith("held as proposal p1: it reopens finished work") and "Nothing was written" in out
    assert env.text() == before and env.proposals.get(P, "p1")["actor"] == "mcp"
    dry = m.plan_apply(P, [REOPEN], dry_run=True)
    assert dry.startswith("DRY RUN") and "would be held as a proposal" in dry
    assert m.plan_apply(P, [DONE_API], dry_run=False).startswith("WRITTEN")


def test_mcp_plan_add_goes_through_the_gate_too(env, monkeypatch):
    from plangraph import mcp_server as m
    assert m.plan_add(P, "build", "Docs page", accept=["file: docs/page.md"], dry_run=False).startswith("WRITTEN")
    monkeypatch.setattr(env.proposals, "needs_proposal", lambda *a, **k: ["a test says so"])
    out = m.plan_add(P, "build", "More docs", accept=["file: docs/more.md"], dry_run=False)
    assert out.startswith("held as proposal p1: a test says so") and "More docs" not in env.text()


def test_cli_and_mcp_suggest_store_the_draft_as_a_proposal(env, monkeypatch, capsys):
    from plangraph import mcp_server as m, suggest
    draft = {"ok": True, "ops": [{"op": "split", "node": "ui", "children": [
        {"title": "Shell", "fields": {"id": "ui-shell", "size": "S", "code": ["src/ui/a.py"], "accept": ["file: src/ui/a.py"]}}]}],
        "diff": "", "problems": [], "base": env.svc.view(P, overlays=False)["base"], "profile": "planner", "raw": "[]",
        "preview": None, "verdict": "split", "reason": "too big", "children": [{"title": "Shell", "fields": {"id": "ui-shell"}, "desc": ""}]}
    monkeypatch.setattr(suggest, "suggest_split", lambda *a, **k: draft)
    before = env.text()
    out = m.plan_suggest_split(P, "ui")
    assert "Stored as proposal p1" in out and env.text() == before
    p = env.proposals.get(P, "p1")
    assert p["source"] == "draft" and p["node"] == "ui" and p["request"] and p["gates"]
    code, out = run(capsys, "suggest", P, "ui")
    assert code == 0 and "Stored as proposal p2" in out and env.text() == before
    monkeypatch.setattr(suggest, "suggest_split", lambda *a, **k: {**draft, "ops": [], "children": [], "verdict": "ready"})
    assert "No proposal stored" in m.plan_suggest_split(P, "ui")
    assert [x["id"] for x in env.proposals.list_proposals(P)] == ["p1", "p2"]
