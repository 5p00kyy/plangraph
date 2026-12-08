"""Card event reader: normalised task_events / task_runs from a fixture Kanban db (real schema subset)."""
import json
import sqlite3

import pytest

from plangraph import overlays

SCHEMA = """
CREATE TABLE tasks (id TEXT PRIMARY KEY, title TEXT NOT NULL, status TEXT NOT NULL, block_kind TEXT);
CREATE TABLE task_events (id INTEGER PRIMARY KEY AUTOINCREMENT, task_id TEXT NOT NULL, run_id INTEGER,
    kind TEXT NOT NULL, payload TEXT, created_at INTEGER NOT NULL);
CREATE TABLE task_runs (id INTEGER PRIMARY KEY AUTOINCREMENT, task_id TEXT NOT NULL, profile TEXT, step_key TEXT,
    status TEXT NOT NULL, claim_lock TEXT, claim_expires INTEGER, worker_pid INTEGER, max_runtime_seconds INTEGER,
    last_heartbeat_at INTEGER, started_at INTEGER NOT NULL, ended_at INTEGER, outcome TEXT, summary TEXT,
    metadata TEXT, error TEXT, worker_started_at INTEGER);
"""


def ev(con, task, kind, payload=None, run=None, at=1000):
    con.execute("insert into task_events(task_id,run_id,kind,payload,created_at) values (?,?,?,?,?)",
                (task, run, kind, json.dumps(payload) if payload is not None else None, at))


@pytest.fixture
def board(tmp_path, monkeypatch):
    db = tmp_path / "kanban.db"
    con = sqlite3.connect(db)
    con.executescript(SCHEMA)
    con.execute("insert into task_runs(task_id,profile,status,started_at,ended_at,outcome,summary,metadata,error) "
                "values ('t_a','builder','review',100,200,'review_requested','built it','{\"commit\": \"abc\"}',null)")
    con.execute("insert into task_runs(task_id,profile,status,started_at,ended_at,outcome,summary,error) "
                "values ('t_a','builder','crashed',300,310,'crashed',null,'pid 7 not alive')")
    con.execute("insert into task_runs(task_id,profile,status,started_at) values ('t_b','builder','running',400)")
    ev(con, "t_a", "created", {"assignee": "builder"}, at=90)               # noise: not surfaced
    ev(con, "t_a", "heartbeat", None, run=1, at=150)                         # noise
    ev(con, "t_a", "review_requested", {"summary": "built it", "implementer": "builder", "reviewer": "reviewer"},
       run=1, at=200)
    ev(con, "t_a", "changes_requested", {"reason": "tests missing", "implementer": "builder",
                                         "reviewer": "reviewer", "status": "ready"}, run=1, at=210)
    ev(con, "t_a", "crashed", {"pid": 7, "claimer": "x"}, run=2, at=310)
    ev(con, "t_a", "timed_out", {"limit": 60}, run=2, at=320)
    ev(con, "t_a", "completed", {"result_len": 4, "summary": "all done"}, run=3, at=330)
    ev(con, "t_b", "blocked", {"kind": "needs_input", "reason": "which colour?", "recurrences": 1,
                               "source_status": "running"}, run=3, at=410)
    ev(con, "t_b", "unblocked", None, at=420)
    ev(con, "t_b", "blocked", {"kind": "capability", "reason": "no browser"}, at=430)
    ev(con, "t_b", "block_loop_detected", {"kind": "capability", "reason": "no browser", "recurrences": 2,
                                           "limit": 2}, at=440)
    ev(con, "t_b", "gave_up", {"failures": 2, "error": "pid 9 exited", "effective_limit": 2}, run=4, at=450)
    ev(con, "t_b", "spawn_auto_blocked", {"error": "legacy name"}, at=455)   # legacy name for gave_up
    ev(con, "t_b", "scheduled", {"reason": "pause till tomorrow"}, at=460)
    ev(con, "t_c", "completed", {"summary": "other card"}, at=470)           # not asked for
    con.commit()
    con.close()
    monkeypatch.setattr(overlays, "kanban_dbs", lambda: [("game", db)])
    return db


def kinds(evs):
    return [e["kind"] for e in evs]


def test_normalised_kinds_in_order(board):
    evs = overlays.card_events("game", ["t_a", "t_b"])
    assert kinds(evs) == ["review_requested", "changes_requested", "crashed", "crashed", "completed",
                          "blocked", "unblocked", "blocked", "routed_to_triage", "gave_up", "gave_up", "scheduled"]
    assert [e["id"] for e in evs] == sorted(e["id"] for e in evs)
    assert {e["card"] for e in evs} == {"t_a", "t_b"}


def test_fields(board):
    evs = overlays.card_events("game", ["t_a", "t_b"])
    rr, cr, crash, timeout, done, blk = evs[:6]
    assert rr["board"] == "game" and rr["at"] == 200 and rr["run_id"] == 1
    assert rr["reviewer"] == "reviewer" and rr["implementer"] == "builder" and rr["summary"] == "built it"
    assert cr["reason"] == "tests missing" and cr["reviewer"] == "reviewer"
    assert crash["cause"] == "crashed" and timeout["cause"] == "timed_out"
    assert done["summary"] == "all done"
    assert blk["block_kind"] == "needs_input" and blk["reason"] == "which colour?"
    assert evs[7]["block_kind"] == "capability"
    assert evs[8]["kind"] == "routed_to_triage" and evs[8]["block_kind"] == "capability"
    assert evs[9]["reason"] == "pid 9 exited" and evs[9]["failures"] == 2
    assert evs[11]["reason"] == "pause till tomorrow"


def test_since_id_is_a_cursor(board):
    evs = overlays.card_events("game", ["t_a", "t_b"])
    cur = evs[4]["id"]
    later = overlays.card_events("game", ["t_a", "t_b"], since_id=cur)
    assert [e["id"] for e in later] == [e["id"] for e in evs[5:]]
    assert overlays.card_events("game", ["t_a", "t_b"], since_id=evs[-1]["id"]) == []


def test_only_requested_cards_and_noise_dropped(board):
    evs = overlays.card_events("game", ["t_a"])
    assert {e["card"] for e in evs} == {"t_a"}
    assert "heartbeat" not in kinds(evs) and "created" not in kinds(evs)
    assert overlays.card_events("game", []) == []
    assert overlays.card_events("game", ["nope"]) == []


def test_unknown_board_or_unreadable_is_empty(board, tmp_path, monkeypatch):
    assert overlays.card_events("other", ["t_a"]) == []
    bad = tmp_path / "bad.db"
    bad.write_text("not sqlite")
    monkeypatch.setattr(overlays, "kanban_dbs", lambda: [("game", bad)])
    assert overlays.card_events("game", ["t_a"]) == []
    assert overlays.card_runs("game", "t_a") == []


def test_malformed_payload_survives(board):
    con = sqlite3.connect(board)
    con.execute("insert into task_events(task_id,kind,payload,created_at) values ('t_a','blocked','not json',500)")
    con.commit()
    con.close()
    last = overlays.card_events("game", ["t_a"])[-1]
    assert last["kind"] == "blocked" and last["block_kind"] is None and last["reason"] == ""


def test_read_only(board):
    before = board.read_bytes()
    overlays.card_events("game", ["t_a", "t_b"])
    overlays.card_runs("game", "t_a")
    assert board.read_bytes() == before


def test_card_runs(board):
    runs = overlays.card_runs("game", "t_a")
    assert [r["outcome"] for r in runs] == ["review_requested", "crashed"]
    assert runs[0]["profile"] == "builder" and runs[0]["summary"] == "built it"
    assert runs[0]["metadata"] == {"commit": "abc"} and runs[0]["started_at"] == 100 and runs[0]["ended_at"] == 200
    assert runs[1]["error"] == "pid 7 not alive"
    running = overlays.card_runs("game", "t_b")
    assert running[0]["status"] == "running" and running[0]["outcome"] == "running" and running[0]["ended_at"] is None
    assert overlays.card_runs("game", "t_zzz") == []
