"""Harvest: `finding:` card comments, and cards plangraph did not create on the plan's board, become inbox items,
once each (keyed by comment id / card id, so every later tick and every owner decision leaves them alone).

The board is a fixture sqlite db with Kanban's table shapes, read by the real overlays code; nothing writes to it.
"""
import sqlite3

import pytest

P = "Projects/Lane/Plan.md"
PLAN = """---
type: plan
repo: {repo}
board: plans
flow: lane
autonomy: {autonomy}
assignee: builder
reviewer: reviewer
---
# Lane

## Alpha
id:: alpha
card:: t_alpha
code:: a.py
size:: S
accept:: run: true

## Beta
id:: beta
card:: t_beta
code:: b.py
size:: S
accept:: run: true
"""
SCHEMA = """
CREATE TABLE tasks (id TEXT PRIMARY KEY, title TEXT, body TEXT, status TEXT, assignee TEXT, created_by TEXT,
    idempotency_key TEXT, branch_name TEXT, completed_at INTEGER, started_at INTEGER, result TEXT);
CREATE TABLE task_comments (id INTEGER PRIMARY KEY AUTOINCREMENT, task_id TEXT NOT NULL, author TEXT NOT NULL,
    body TEXT NOT NULL, created_at INTEGER NOT NULL);
CREATE TABLE task_events (id INTEGER PRIMARY KEY AUTOINCREMENT, task_id TEXT NOT NULL, run_id INTEGER,
    kind TEXT NOT NULL, payload TEXT, created_at INTEGER NOT NULL);
CREATE TABLE task_runs (id INTEGER PRIMARY KEY AUTOINCREMENT, task_id TEXT NOT NULL, profile TEXT, step_key TEXT,
    status TEXT NOT NULL, claim_lock TEXT, claim_expires INTEGER, worker_pid INTEGER, max_runtime_seconds INTEGER,
    last_heartbeat_at INTEGER, started_at INTEGER NOT NULL, ended_at INTEGER, outcome TEXT, summary TEXT,
    metadata TEXT, error TEXT, worker_started_at INTEGER);
"""


class Board:
    def __init__(self, db):
        self.db = db
        self.con = sqlite3.connect(db)
        self.con.executescript(SCHEMA)
        self.t = 1000

    def card(self, cid, title="", status="ready", by="plangraph", body="", key=None):
        self.con.execute("insert into tasks(id,title,body,status,assignee,created_by,idempotency_key) values (?,?,?,?,?,?,?)",
                         (cid, title or cid, body, status, "builder", by, key))
        self.con.commit()

    def comment(self, cid, body, author="builder"):
        self.t += 10
        cur = self.con.execute("insert into task_comments(task_id,author,body,created_at) values (?,?,?,?)",
                               (cid, author, body, self.t))
        self.con.commit()
        return cur.lastrowid


@pytest.fixture()
def env(tmp_path, monkeypatch):
    vault = tmp_path / "vault"
    (vault / "Projects" / "Lane").mkdir(parents=True)
    (vault / P).write_text(PLAN.format(repo=tmp_path, autonomy="off"))
    from plangraph import factory, harvest, inbox, journal, overlays, service
    monkeypatch.setattr(service, "VAULT", vault)
    monkeypatch.setenv("PLANGRAPH_JOURNAL_DIR", str(tmp_path / "j"))
    db = tmp_path / "kanban.db"
    board = Board(db)
    monkeypatch.setattr(overlays, "kanban_dbs", lambda: [("plans", db)])
    board.card("t_alpha")
    board.card("t_beta")

    class E:
        pass
    e = E()
    e.board, e.vault, e.factory, e.harvest, e.inbox, e.journal, e.service, e.db = \
        board, vault, factory, harvest, inbox, journal, service, db
    e.plan = lambda: service.load_plan(vault, P)
    e.run = lambda: harvest.harvest(P, e.plan())
    e.items = lambda: inbox.list_items(P, "all")
    return e


def test_a_finding_comment_becomes_an_inbox_item(env):
    cid = env.board.comment("t_alpha", "finding: tests/test_x.py has no case for empty input")
    acts = env.run()
    [it] = env.items()
    assert it["text"] == "tests/test_x.py has no case for empty input"
    assert it["status"] == "open" and it["actor"] == "harvest"
    assert it["source"] == f"kanban:plans:comment:{cid}"
    assert "t_alpha" in it["note"] and "builder" in it["note"]
    assert [(a["did"], a["kind"], a["card"], a["item"]) for a in acts] == [("harvested", "finding", "t_alpha", it["id"])]


def test_only_finding_comments_count(env):
    env.board.comment("t_alpha", "heartbeat: still going")
    env.board.comment("t_alpha", "I think the finding: prefix is mid-sentence")
    env.board.comment("t_alpha", "  FINDING:   spaces and case are fine  ")
    env.board.comment("t_alpha", "finding:")                      # nothing after the prefix
    env.run()
    assert [i["text"] for i in env.items()] == ["spaces and case are fine"]


def test_findings_on_every_plan_card_but_not_on_other_cards(env):
    env.board.card("t_other", by="someone")                       # not a card::  of this plan
    env.board.comment("t_beta", "finding: beta thing")
    env.board.comment("t_other", "finding: not ours")
    env.run()
    assert [i["text"] for i in env.items() if "comment" in i["source"]] == ["beta thing"]


def test_once_each_across_ticks_and_after_the_owner_decides(env):
    env.board.comment("t_alpha", "finding: one")
    assert len(env.run()) == 1
    assert env.run() == []
    env.inbox.decline(P, "i1", "not now")                          # a terminal decision does not bring it back
    assert env.run() == []
    env.board.comment("t_alpha", "finding: two")
    assert [a["did"] for a in env.run()] == ["harvested"]
    assert [i["text"] for i in env.items()] == ["one", "two"]
    assert len({i["source"] for i in env.items()}) == 2


def test_a_card_plangraph_did_not_create_becomes_an_item(env):
    env.board.card("t_stray", title="Fix the flaky login test", by="builder", body="seen in CI twice", status="triage")
    acts = env.run()
    [it] = env.items()
    assert it["text"] == "Fix the flaky login test"
    assert it["source"] == "kanban:plans:card:t_stray" and "seen in CI twice" in it["note"] and "builder" in it["note"]
    assert acts[0]["kind"] == "card" and acts[0]["card"] == "t_stray"
    assert env.run() == []


def test_plangraphs_own_cards_are_not_harvested(env):
    env.board.card("t_review", by="plangraph", key=f"plangraph:{P}:alpha:review:1")
    env.board.card("t_keyed", by="", key=f"plangraph:{P}:beta:owner:1")      # key alone also marks it ours
    env.board.card("t_done", by="someone", status="done")                    # already finished: not news
    env.board.card("t_arch", by="someone", status="archived")
    assert env.run() == [] and env.items() == []


def test_a_card_that_is_a_plan_node_card_is_never_harvested(env):
    env.board.con.execute("update tasks set created_by='someone' where id='t_alpha'")   # linked by hand
    env.board.con.commit()
    assert env.run() == [] and env.items() == []


def test_a_stray_card_stays_harvested_once_it_finishes(env):
    env.board.card("t_stray", by="builder")
    env.run()
    env.board.con.execute("update tasks set status='done' where id='t_stray'")
    env.board.con.commit()
    assert env.run() == [] and len(env.items()) == 1


def test_older_boards_without_the_columns_or_comment_table_are_fine(env, tmp_path, monkeypatch):
    from plangraph import overlays
    db = tmp_path / "old.db"
    con = sqlite3.connect(db)
    con.executescript("CREATE TABLE tasks (id TEXT PRIMARY KEY, title TEXT, status TEXT, assignee TEXT);"
                      "INSERT INTO tasks VALUES ('t_alpha','a','ready','builder'),('t_x','x','ready','builder');")
    con.commit()
    monkeypatch.setattr(overlays, "kanban_dbs", lambda: [("plans", db)])
    assert env.run() == []


def test_unknown_board_or_no_board_is_quiet(env):
    p = env.vault / P
    p.write_text(p.read_text().replace("board: plans", "board: nope"))
    assert env.run() == []
    p.write_text(p.read_text().replace("board: nope\n", ""))
    assert env.run() == []


def test_journals_each_harvest_and_never_writes_the_board_or_plan(env):
    env.board.comment("t_alpha", "finding: look at x")
    env.board.card("t_stray", by="builder")
    before_plan = (env.vault / P).read_bytes()
    before_db = env.db.read_bytes()
    env.run()
    assert env.db.read_bytes() == before_db and (env.vault / P).read_bytes() == before_plan
    got = [e for e in env.journal.read_entries(P) if env.journal.kind_of(e) == "inbox.added"]
    assert len(got) == 2


def test_long_findings_are_trimmed_not_dropped(env):
    env.board.comment("t_alpha", "finding: " + "x" * 5000)
    env.board.card("t_stray", title="y" * 5000, by="builder", body="z" * 9000)
    env.run()
    assert len(env.items()) == 2
    assert all(len(i["text"]) <= 2000 and len(i["note"]) <= 4000 for i in env.items())


# ------------------------------------------------------------- the lane pass --
@pytest.mark.parametrize("autonomy", ["off", "shadow"])
def test_the_lane_tick_harvests_and_is_idempotent(env, autonomy):
    p = env.vault / P
    p.write_text(p.read_text().replace("autonomy: off", f"autonomy: {autonomy}"))
    env.board.comment("t_alpha", "finding: spotted by the builder")
    env.board.card("t_stray", title="Orphan card", by="builder")
    r = env.factory.tick(P)
    assert sorted(a["kind"] for a in r["actions"] if a["did"] == "harvested") == ["card", "finding"]
    assert len(env.items()) == 2
    r2 = env.factory.tick(P)
    assert [a for a in r2["actions"] if a["did"] == "harvested"] == [] and len(env.items()) == 2


def test_a_paused_plan_is_not_harvested(env):
    env.board.comment("t_alpha", "finding: not while paused")
    import json
    env.journal.journal_dir().mkdir(parents=True, exist_ok=True)
    (env.journal.journal_dir() / "autopilot.json").write_text(json.dumps({P: {"paused": True}}))
    r = env.factory.tick(P)
    assert r["paused"] is True and env.items() == []
