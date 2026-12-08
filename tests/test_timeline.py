"""Task timeline over a synthetic journal and a temp Kanban DB (timeline node)."""
import shutil
import sqlite3
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

FIX = Path(__file__).parent / "fixtures" / "vault"
P = "Projects/Demo/Plan.md"
T0 = 1_800_000_000.0


@pytest.fixture()
def env(tmp_path, monkeypatch):
    d = tmp_path / "vault"
    shutil.copytree(FIX, d)
    home = tmp_path / "hermes"
    (home / "kanban" / "boards" / "demo").mkdir(parents=True)
    monkeypatch.setenv("PLANGRAPH_JOURNAL_DIR", str(tmp_path / "journal"))
    from plangraph import journal, overlays, service
    monkeypatch.setattr(service, "VAULT", d)
    monkeypatch.setattr(overlays, "HERMES", home)
    return home / "kanban" / "boards" / "demo" / "kanban.db", journal


def make_db(db, with_comments=True):
    con = sqlite3.connect(db)
    con.executescript("""
    create table tasks (id text primary key, title text, status text, result text);
    create table task_runs (id integer primary key autoincrement, task_id text, status text, outcome text,
                            started_at integer, ended_at integer, summary text);
    """)
    if with_comments:
        con.executescript("""
        create table task_comments (id integer primary key autoincrement, task_id text, author text, body text, created_at integer);
        create table task_attachments (id integer primary key autoincrement, task_id text, filename text,
                                       stored_path text, created_at integer);
        """)
    return con


def seed_kanban(db):
    con = make_db(db)
    con.execute("insert into tasks values ('t_b1','Build','done','Built the first pass.')")
    con.execute("insert into tasks values ('t_b2','Build (rework 1)','done','x')")
    con.execute("insert into tasks values ('t_b3','Build (rework 2)','done','x')")
    runs = [("t_b1", "completed", T0 + 10, T0 + 310, "Built the first pass.\nLooked: opened the page, shots/a.png and shots/b.png"),
            ("t_b2", "rate_limited", T0 + 700, T0 + 760, "limit"),
            ("t_b2", "completed", T0 + 1000, T0 + 1540, "Fixed the lint failure. " + "x" * 600),
            ("t_b3", "completed", T0 + 2200, T0 + 2300, "Fixed both points.")]
    for tid, out, s, e, summ in runs:
        con.execute("insert into task_runs (task_id,status,outcome,started_at,ended_at,summary) values (?,?,?,?,?,?)",
                    (tid, "done", out, s, e, summ))
    con.execute("insert into task_comments (task_id,author,body,created_at) values ('t_b1','default',?,?)", ("A" * 900, T0 + 50))
    con.execute("insert into task_attachments (task_id,filename,stored_path,created_at) values ('t_b1','shot.png','/x/shot.png',?)", (T0 + 60,))
    con.commit()
    con.close()


def seed_journal(journal):
    E = journal.emit
    def at(kind, ts, node="api", **kw):
        e = journal.envelope(kind, P, kw.pop("actor", "factory"), node, ts=ts, **kw)
        journal.append(e)
    at("card.dispatched", T0, card="t_b1", role="build", round=1, actor="dispatch")
    at("verify.result", T0 + 330, ok=False, card="t_b1", report={"ok": False, "criteria": [
        {"source_line": "run: npm run lint", "ok": False, "exit": 1, "out_tail": "x\nsrc/a.js: unused var\n"},
        {"source_line": "run: npm test", "ok": True, "exit": 0}]})
    at("factory.rework", T0 + 400, old_card="t_b1", card="t_b2", reason_by="checks", round=2, fixes=["FAILED: npm run lint"])
    at("card.dispatched", T0 + 399, card="t_b2", role="build", round=2, actor="dispatch")
    at("verify.result", T0 + 1560, ok=True, card="t_b2", report={"ok": True, "criteria": [{"source_line": "run: npm test", "ok": True, "exit": 0}]})
    at("card.dispatched", T0 + 1600, card="t_r2", role="review", reviews_card="t_b2", round=1, actor="dispatch")
    at("review.verdict", T0 + 1900, card="t_r2", verdict="changes", lines=["a", "b", "c", "d", "e", "f", "g"],
       fixes=["1. src/a.js: guard null", "2. src/b.js: rename"], add_checks=["run: node --check src/a.js"])
    at("factory.rework", T0 + 2001, old_card="t_b2", card="t_b3", reason_by="reviewer", round=3,
       fixes=["1. src/a.js: guard null", "2. src/b.js: rename"])
    at("card.dispatched", T0 + 2000, card="t_b3", role="build", round=3, actor="dispatch")
    at("verify.result", T0 + 2320, ok=True, card="t_b3", report={"ok": True, "criteria": [{"source_line": "run: npm test", "ok": True, "exit": 0}]})
    at("factory.landed", T0 + 2500, card="t_b3", commit="abc1234", tier="T1")
    at("card.dispatched", T0 + 5, node="ui", card="t_other", role="build")  # another node: ignored


def test_rounds_oldest_first_with_reasons_and_outcomes(env):
    db, journal = env
    seed_kanban(db)
    seed_journal(journal)
    from plangraph import timeline
    r = timeline.timeline(P, "api")
    assert [x["card"] for x in r] == ["t_b1", "t_b2", "t_b3"]
    assert [x["by"] for x in r] == ["first", "checks", "lead"]
    assert [x["outcome"] for x in r] == ["reworked", "reworked", "landed"]
    assert r[1]["note"] == "FAILED: npm run lint"
    assert r[2]["note"].startswith("1. src/a.js")

    a = r[0]
    assert a["built"]["summary"].startswith("Built the first pass.")
    assert a["built"]["minutes"] == 5.0
    assert a["looked"]["line"].startswith("opened the page")
    assert a["looked"]["shots"] == ["shots/a.png", "shots/b.png"]
    assert a["checked"] == {"ok": False, "passed": 1, "failed": 1, "lines": ["run: npm run lint: src/a.js: unused var"]}
    assert a["lead"] is None and a["you"] is None
    assert a["ended"] == pytest.approx(T0 + 330)

    b = r[1]
    assert len(b["built"]["summary"]) == 400
    assert b["built"]["minutes"] == 9.0                     # rate-limited attempt not counted as work
    assert b["built"]["rate_limited_minutes"] == pytest.approx(5.0)   # until the next attempt started
    assert b["checked"]["ok"] is True and b["checked"]["lines"] == []
    assert b["lead"]["verdict"] == "changes" and len(b["lead"]["lines"]) == 6
    assert b["lead"]["fixes"] == ["1. src/a.js: guard null", "2. src/b.js: rename"]
    assert b["lead"]["add_checks"] == ["run: node --check src/a.js"]

    c = r[2]
    assert c["lead"] is None and c["outcome"] == "landed"


def test_comments_attachments_trimmed(env):
    db, journal = env
    seed_kanban(db)
    seed_journal(journal)
    from plangraph import timeline
    a = timeline.timeline(P, "api")[0]
    assert len(a["comments"]) == 1 and len(a["comments"][0]["body"]) == 600
    assert a["comments"][0]["author"] == "default"
    assert a["attachments"] == [{"name": "shot.png", "at": T0 + 60}]


def test_owner_send_back_and_in_progress(env):
    db, journal = env
    journal.append(journal.envelope("card.dispatched", P, "dispatch", "api", ts=T0, card="t_x1", role="build"))
    journal.append(journal.envelope("owner.action", P, "web", "api", ts=T0 + 100, action="changes", reason="make it bigger"))
    journal.append(journal.envelope("card.dispatched", P, "dispatch", "api", ts=T0 + 120, card="t_x2", role="build"))
    journal.append(journal.envelope("factory.rework", P, "factory", "api", ts=T0 + 121, old_card="t_x1", card="t_x2",
                                    reason_by="owner", round=2, fixes=["make it bigger"]))
    from plangraph import timeline
    r = timeline.timeline(P, "api")
    assert [x["by"] for x in r] == ["first", "owner"]
    assert r[0]["you"] == {"action": "changes", "note": "make it bigger"}
    assert r[1]["note"] == "make it bigger"
    assert [x["outcome"] for x in r] == ["reworked", "in progress"]
    assert r[1]["ended"] is None


def test_stopped_after_red_decision(env):
    db, journal = env
    journal.append(journal.envelope("card.dispatched", P, "dispatch", "api", ts=T0, card="t_x1", role="build"))
    journal.append(journal.envelope("verify.result", P, "factory", "api", ts=T0 + 60, card="t_x1", ok=False,
                                    scope_violations=["other.py"], tamper=True))
    journal.append(journal.envelope("decision.made", P, "factory", "api", ts=T0 + 61, card="t_x1", tier="T3", action="stop"))
    from plangraph import timeline
    r = timeline.timeline(P, "api")
    assert r[0]["outcome"] == "stopped"
    assert r[0]["checked"]["lines"] == ["touched files that are not its own: other.py", "edited the checks themselves"]


def test_missing_kanban_db_does_not_crash(env):
    db, journal = env   # no db file written at all
    seed_journal(journal)
    from plangraph import timeline
    r = timeline.timeline(P, "api")
    assert len(r) == 3 and r[0]["built"]["summary"] == "" and r[0]["comments"] == []
    assert r[2]["outcome"] == "landed"


def test_old_board_without_comment_tables(env):
    db, journal = env
    con = make_db(db, with_comments=False)
    con.execute("insert into tasks values ('t_b1','Build','done','Built.')")
    con.commit()
    con.close()
    seed_journal(journal)
    from plangraph import timeline
    r = timeline.timeline(P, "api")
    assert r[0]["built"]["summary"] == "Built." and r[0]["comments"] == [] and r[0]["attachments"] == []


def test_no_rounds_and_unknown_node(env):
    db, journal = env
    from plangraph import timeline
    assert timeline.timeline(P, "api") == []
    with pytest.raises(KeyError):
        timeline.timeline(P, "nope")


def test_api_endpoint(env):
    db, journal = env
    seed_kanban(db)
    seed_journal(journal)
    from plangraph.api import app
    c = TestClient(app)
    r = c.get("/api/timeline", params={"path": P, "node": "api"})
    assert r.status_code == 200 and [x["card"] for x in r.json()] == ["t_b1", "t_b2", "t_b3"]
    assert c.get("/api/timeline", params={"path": P, "node": "nope"}).status_code == 400
