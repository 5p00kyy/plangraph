"""Rounds of a lane-flow task are the runs of its one Kanban card (timeline.collect_lane / timeline.timeline)."""
import shutil
import sqlite3
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from plangraph import timeline

FIX = Path(__file__).parent / "fixtures" / "vault"
P = "Projects/Demo/Plan.md"
T0 = 1_800_000_000.0

SCHEMA = """
CREATE TABLE tasks (id TEXT PRIMARY KEY, title TEXT, status TEXT, result TEXT);
CREATE TABLE task_events (id INTEGER PRIMARY KEY AUTOINCREMENT, task_id TEXT, run_id INTEGER, kind TEXT, payload TEXT, created_at INTEGER);
CREATE TABLE task_runs (id INTEGER PRIMARY KEY AUTOINCREMENT, task_id TEXT, profile TEXT, step_key TEXT, status TEXT,
    started_at INTEGER, ended_at INTEGER, outcome TEXT, summary TEXT, metadata TEXT, error TEXT);
CREATE TABLE task_comments (id INTEGER PRIMARY KEY AUTOINCREMENT, task_id TEXT, author TEXT, body TEXT, created_at INTEGER);
CREATE TABLE task_attachments (id INTEGER PRIMARY KEY AUTOINCREMENT, task_id TEXT, filename TEXT, stored_path TEXT, created_at INTEGER);
"""


def run(card, profile, outcome, start, end, summary="", error=None):
    return {"id": None, "card": card, "profile": profile, "status": outcome, "outcome": outcome,
            "started_at": T0 + start, "ended_at": None if end is None else T0 + end, "summary": summary, "error": error or ""}


def lane(runs, entries=(), **kw):
    rows = [{**r, "id": i + 1} for i, r in enumerate(runs)]
    return timeline.collect_lane(list(entries), "api", "t_c1", rows, **kw)


def test_build_review_changes_build_review_approve():
    r = lane([
        run("t_c1", "builder", "review_requested", 0, 300, "Built the endpoint.\nLooked: opened it, shots/a.png"),
        run("t_c1", "reviewer", "changes_requested", 310, 400, "1. src/a.py: guard null\n2. src/b.py: rename"),
        run("t_c1", "builder", "review_requested", 420, 700, "Fixed both."),
        run("t_c1", "reviewer", "completed", 710, 760, "Approved. Looks right."),
    ])
    assert [x["by"] for x in r] == ["first", "lead"]
    assert [x["outcome"] for x in r] == ["reworked", "in progress"]
    a, b = r
    assert [(u["role"], u["outcome"]) for u in a["runs"]] == [("build", "review_requested"), ("review", "changes_requested")]
    assert [(u["role"], u["outcome"]) for u in b["runs"]] == [("build", "review_requested"), ("review", "completed")]
    assert a["built"]["summary"].startswith("Built the endpoint.") and a["built"]["minutes"] == 5.0
    assert a["looked"]["shots"] == ["shots/a.png"]
    assert a["lead"]["verdict"] == "changes" and a["lead"]["fixes"] == ["src/a.py: guard null", "src/b.py: rename"]
    assert b["note"] == "src/a.py: guard null\nsrc/b.py: rename"
    assert b["lead"]["verdict"] == "approve" and b["lead"]["fixes"] == []
    assert b["built"]["summary"] == "Fixed both."


def test_changes_reason_falls_back_to_event_payload():
    rows = [run("t_c1", "builder", "review_requested", 0, 100, "built"), run("t_c1", "reviewer", "changes_requested", 110, 150, "")]
    rows = [{**x, "id": i + 1} for i, x in enumerate(rows)]
    r = timeline.collect_lane([], "api", "t_c1", rows, events=[{"kind": "changes_requested", "run_id": 2, "reason": "tests missing"}])
    assert r[0]["lead"]["fixes"] == ["tests missing"]


def test_landed_stopped_and_in_progress():
    journal = [{"kind": "factory.landed", "node": "api", "ts": T0 + 800, "card": "t_c1", "commit": "abc"}]
    done = [run("t_c1", "builder", "review_requested", 0, 100, "b"), run("t_c1", "reviewer", "completed", 110, 150, "ok")]
    assert lane(done, journal)[0]["outcome"] == "landed" and lane(done, journal)[0]["ended"] == T0 + 800
    assert lane(done)[0]["outcome"] == "in progress" and lane(done)[0]["ended"] is None
    run_now = [run("t_c1", "builder", "running", 0, None)]
    r = lane(run_now)[0]
    assert r["outcome"] == "in progress" and r["runs"][0]["ended"] is None
    stopped = lane([run("t_c1", "builder", "crashed", 0, 50, error="pid gone")], detail={"status": "blocked"})[0]
    assert stopped["outcome"] == "stopped" and stopped["runs"][0]["summary"] == "pid gone"


def test_builder_plain_completion_closes_a_round_and_rate_limits_are_waits():
    r = lane([run("t_c1", "builder", "rate_limited", 0, 60, "limit"), run("t_c1", "builder", "completed", 600, 900, "Done it."),
              run("t_c1", "builder", "review_requested", 1000, 1100, "Again")])
    assert len(r) == 2 and r[0]["built"]["summary"] == "Done it."
    assert r[0]["built"]["minutes"] == 5.0 and r[0]["built"]["rate_limited_minutes"] == pytest.approx(10.0)
    assert [u["outcome"] for u in r[0]["runs"]] == ["rate_limited", "completed"]


def test_owner_send_back_and_checks_come_from_the_journal():
    j = [{"kind": "verify.result", "node": "api", "ts": T0 + 120, "card": "t_c1", "ok": False,
          "report": {"criteria": [{"source_line": "run: npm test", "ok": False, "exit": 1, "out_tail": "boom\n"}]}},
         {"kind": "owner.action", "node": "api", "ts": T0 + 200, "action": "changes", "reason": "make it bigger"}]
    r = lane([run("t_c1", "builder", "completed", 0, 100, "b"), run("t_c1", "builder", "completed", 300, 400, "c")], j)
    assert r[0]["checked"]["ok"] is False and r[0]["you"] == {"action": "changes", "note": "make it bigger"}
    assert r[1]["by"] == "owner" and r[1]["note"] == "make it bigger"


def test_no_runs_no_rounds():
    assert lane([]) == []


# ---- through timeline.timeline with a real fixture board -------------------------------------------------
@pytest.fixture()
def env(tmp_path, monkeypatch):
    d = tmp_path / "vault"
    shutil.copytree(FIX, d)
    plan = d / P
    plan.write_text(plan.read_text().replace("type: plan\n", "type: plan\nflow: lane\nboard: demo\n", 1)
                    .replace("### API\n", "### API\ncard:: t_c1\n", 1))
    home = tmp_path / "hermes"
    (home / "kanban" / "boards" / "demo").mkdir(parents=True)
    monkeypatch.setenv("PLANGRAPH_JOURNAL_DIR", str(tmp_path / "journal"))
    monkeypatch.delenv("PLANGRAPH_KANBAN_URL", raising=False)
    from plangraph import overlays, service
    monkeypatch.setattr(service, "VAULT", d)
    monkeypatch.setattr(overlays, "HERMES", home)
    db = home / "kanban" / "boards" / "demo" / "kanban.db"
    con = sqlite3.connect(db)
    con.executescript(SCHEMA)
    con.execute("insert into tasks values ('t_c1','Build API','done','Fixed both.')")
    for prof, oc, s, e, summ in [("builder", "review_requested", 10, 300, "Built it."),
                                 ("reviewer", "changes_requested", 310, 400, "1. guard null"),
                                 ("builder", "review_requested", 420, 700, "Fixed both."),
                                 ("reviewer", "completed", 710, 760, "Approved.")]:
        con.execute("insert into task_runs(task_id,profile,status,started_at,ended_at,outcome,summary) values ('t_c1',?,?,?,?,?,?)",
                    (prof, oc, T0 + s, T0 + e, oc, summ))
    con.execute("insert into task_comments(task_id,author,body,created_at) values ('t_c1','default','early note',?)", (T0 + 50,))
    con.execute("insert into task_comments(task_id,author,body,created_at) values ('t_c1','default','later note',?)", (T0 + 500,))
    con.commit()
    con.close()
    return tmp_path


def test_timeline_reads_the_one_card_and_links_to_it(env):
    r = timeline.timeline(P, "api")
    assert [x["by"] for x in r] == ["first", "lead"]
    assert {x["card"] for x in r} == {"t_c1"}
    assert r[0]["kanban"] == {"card": "t_c1", "board": "demo", "url": "",
                              "cmd": "hermes kanban --board demo show t_c1"}
    assert [c["body"] for c in r[0]["comments"]] == ["early note"]
    assert [c["body"] for c in r[1]["comments"]] == ["later note"]
    assert [u["role"] for u in r[1]["runs"]] == ["build", "review"]


def test_kanban_url_is_only_an_http_link(env, monkeypatch):
    monkeypatch.setenv("PLANGRAPH_KANBAN_URL", "http://box:9119/kanban")
    assert timeline.timeline(P, "api")[0]["kanban"]["url"] == "http://box:9119/kanban"
    monkeypatch.setenv("PLANGRAPH_KANBAN_URL", "javascript:alert(1)")
    assert timeline.timeline(P, "api")[0]["kanban"]["url"] == ""


def test_lane_task_without_a_card_has_no_rounds(env):
    plan = Path(env) / "vault" / P
    plan.write_text(plan.read_text().replace("card:: t_c1\n", ""))
    assert timeline.timeline(P, "api") == []


def test_endpoint(env):
    from plangraph.api import app
    r = TestClient(app).get("/api/timeline", params={"path": P, "node": "api"})
    assert r.status_code == 200 and len(r.json()) == 2 and r.json()[0]["runs"][0]["role"] == "build"
