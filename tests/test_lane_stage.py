"""Lane flow: the stage comes from the card's status, events and runs (fixture Kanban db), in the shape the UI reads."""
import json
import sqlite3

import pytest

from plangraph import factory, overlays, service

SCHEMA = """
CREATE TABLE tasks (id TEXT PRIMARY KEY, title TEXT, status TEXT, assignee TEXT, result TEXT);
CREATE TABLE task_events (id INTEGER PRIMARY KEY AUTOINCREMENT, task_id TEXT NOT NULL, run_id INTEGER,
    kind TEXT NOT NULL, payload TEXT, created_at INTEGER NOT NULL);
CREATE TABLE task_runs (id INTEGER PRIMARY KEY AUTOINCREMENT, task_id TEXT NOT NULL, profile TEXT, step_key TEXT,
    status TEXT NOT NULL, claim_lock TEXT, claim_expires INTEGER, worker_pid INTEGER, max_runtime_seconds INTEGER,
    last_heartbeat_at INTEGER, started_at INTEGER NOT NULL, ended_at INTEGER, outcome TEXT, summary TEXT,
    metadata TEXT, error TEXT, worker_started_at INTEGER);
"""
OLD_UI_KEYS = {"stage", "tier", "reasons", "summary", "verify", "review", "commit", "landed_at", "since"}
UI_STAGES = {"planned", "queued", "building", "verifying", "reviewing", "rework", "landed", "stopped"}


class Lane:
    def __init__(self, tmp_path, monkeypatch, meta="flow: lane\n", plan_status="idea"):
        self.db = tmp_path / "kanban.db"
        self.con = sqlite3.connect(self.db)
        self.con.executescript(SCHEMA)
        self.t = 1000
        self.vault = tmp_path / "vault"
        (self.vault / "P").mkdir(parents=True)
        self.plan = "P/lane.md"
        (self.vault / self.plan).write_text(
            f"---\ntype: plan\nboard: game\nassignee: builder\nreviewer: reviewer\n{meta}---\n# Game\n\n"
            f"## Ship\nid:: ship\nstatus:: {plan_status}\ncode:: src/ship.py\naccept:: run: true\ncard:: t_c1\n")
        monkeypatch.setattr(service, "VAULT", self.vault)
        monkeypatch.setenv("PLANGRAPH_JOURNAL_DIR", str(tmp_path / "journal"))
        monkeypatch.setattr(overlays, "kanban_dbs", lambda: [("game", self.db)])
        monkeypatch.setattr(overlays, "kanban_lookup", self.lookup)
        self.status, self.assignee = "ready", "builder"

    def lookup(self, ids):
        return {"t_c1": {"board": "game", "status": self.status, "assignee": self.assignee, "result": "",
                         "last_run": self.last_run()}} if "t_c1" in ids and self.status else {}

    def last_run(self):
        r = self.con.execute("select status,outcome,summary from task_runs where task_id='t_c1' order by id desc limit 1").fetchone()
        return {"status": r[0], "outcome": r[1], "summary": r[2] or ""} if r else None

    def ev(self, kind, payload=None, run=None):
        self.t += 10
        self.con.execute("insert into task_events(task_id,run_id,kind,payload,created_at) values ('t_c1',?,?,?,?)",
                         (run, kind, json.dumps(payload or {}), self.t))
        self.con.commit()

    def run(self, outcome, summary="", profile="builder", metadata=None):
        self.t += 10
        cur = self.con.execute(
            "insert into task_runs(task_id,profile,status,started_at,ended_at,outcome,summary,metadata) values ('t_c1',?,?,?,?,?,?,?)",
            (profile, outcome, self.t, self.t + 5, outcome, summary, json.dumps(metadata or {})))
        self.con.commit()
        return cur.lastrowid

    def to(self, status, assignee=None):
        self.status = status
        if assignee:
            self.assignee = assignee

    def pipe(self, nid="ship"):
        return next(n for n in service.view(self.plan)["nodes"] if n["id"] == nid).get("pipeline")


@pytest.fixture()
def lane(tmp_path, monkeypatch):
    return Lane(tmp_path, monkeypatch)


def test_ready_card_is_queued_then_running_is_building(lane):
    lane.to("ready")
    p = lane.pipe()
    assert p["stage"] == "queued" and p["lane_stage"] == "building" and p["round"] == 1
    lane.to("running")
    p = lane.pipe()
    assert p["stage"] == "building" and p["lane_stage"] == "building" and p["tier"] is None


def test_shape_matches_the_old_flow(lane):
    for status in ("ready", "running", "review", "done", "blocked"):
        lane.to(status)
        p = lane.pipe()
        assert OLD_UI_KEYS <= set(p) and p["stage"] in UI_STAGES
        assert isinstance(p["reasons"], list)


def test_built_without_review_is_checking(lane):
    lane.ev("completed", {"summary": "built"}, run=lane.run("completed", "built"))
    lane.to("done")
    p = lane.pipe()
    assert p["lane_stage"] == "checking" and p["stage"] == "verifying" and p["review"] is None


def test_review_requested_waits_in_reviewing(lane):
    lane.ev("review_requested", {"summary": "built", "implementer": "builder", "reviewer": "reviewer"}, run=lane.run("review_requested"))
    lane.to("review", "reviewer")
    p = lane.pipe()
    assert p["stage"] == "reviewing" and p["lane_stage"] == "reviewing" and p["reasons"] == ["waiting for a reviewer"]


def test_wrong_reviewer_is_said_plainly(lane):
    lane.ev("review_requested", {"implementer": "builder", "reviewer": None})
    lane.to("review", "builder")
    assert "assigned to builder, not reviewer" in lane.pipe()["reasons"][0]


def test_reviewer_running_is_reviewing(lane):
    lane.ev("review_requested", {"implementer": "builder", "reviewer": "reviewer"})
    lane.to("running", "reviewer")
    p = lane.pipe()
    assert p["stage"] == "reviewing" and p["reasons"] == ["a reviewer is reading it"]


def test_changes_asked_then_builder_fixing_then_round_two(lane):
    lane.ev("review_requested", {"implementer": "builder", "reviewer": "reviewer"})
    lane.ev("changes_requested", {"reason": "speed is wrong\n- add a test", "implementer": "builder", "reviewer": "reviewer", "status": "ready"})
    lane.to("ready", "builder")
    p = lane.pipe()
    assert p["lane_stage"] == "changes asked" and p["stage"] == "rework" and p["round"] == 2
    assert p["review"]["verdict"] == "changes" and p["review"]["lines"] == ["speed is wrong", "- add a test"]
    assert "speed is wrong" in p["reasons"][0]
    lane.to("running")
    p = lane.pipe()
    assert p["lane_stage"] == "changes asked" and p["stage"] == "rework"
    lane.ev("review_requested", {"implementer": "builder", "reviewer": "reviewer"})
    lane.to("review", "reviewer")
    p = lane.pipe()
    assert p["lane_stage"] == "reviewing" and p["round"] == 2 and p["review"] is None


def test_approved_done_is_approved_and_reads_the_reviewer_run(lane):
    lane.ev("review_requested", {"implementer": "builder", "reviewer": "reviewer"})
    rid = lane.run("completed", "looks right\nran the tests: 4 passed", profile="reviewer", metadata={"model": "big"})
    lane.ev("completed", {"summary": "looks right"}, run=rid)
    lane.to("done", "reviewer")
    p = lane.pipe()
    assert p["lane_stage"] == "approved" and p["stage"] == "verifying"
    assert p["review"] == {"verdict": "approve", "lines": ["looks right", "ran the tests: 4 passed"], "card": "t_c1", "model": "big"}


def test_done_after_changes_without_a_new_review_is_not_approved(lane):
    lane.ev("review_requested", {"implementer": "builder", "reviewer": "reviewer"})
    lane.ev("changes_requested", {"reason": "fix it", "implementer": "builder", "reviewer": "reviewer"})
    lane.ev("completed", {"summary": "fixed, skipped review"})
    lane.to("done")
    p = lane.pipe()
    assert p["lane_stage"] == "checking" and p["review"] is None


@pytest.mark.parametrize("kind,payload,word", [
    ("blocked", {"kind": "needs_input", "reason": "which colour?"}, "which colour?"),
    ("gave_up", {"failures": 2, "error": "pid 9 exited"}, "pid 9 exited"),
    ("block_loop_detected", {"kind": "capability", "reason": "no browser"}, "no browser"),
    ("crashed", {"pid": 7}, "crashed"),
])
def test_stops(lane, kind, payload, word):
    lane.ev(kind, payload)
    lane.to("blocked")
    p = lane.pipe()
    assert p["stage"] == "stopped" and p["lane_stage"] == "stopped" and p["tier"] == "T3"
    assert word in p["reasons"][0]


def test_blocked_card_with_no_events_is_held_not_stopped(lane):
    lane.to("blocked")
    p = lane.pipe()
    assert p["stage"] == "queued" and p["lane_stage"] == "building"


def test_a_card_sent_held_is_queued_not_stopped(lane):
    lane.ev("created")
    lane.ev("blocked", {"reason": "initial_status"})
    lane.to("blocked")
    p = lane.pipe()
    assert p["stage"] == "queued" and p["lane_stage"] == "building" and p["tier"] is None
    assert p["reasons"] == ["queued, not started: press Start"]


def test_a_held_card_that_ran_and_stopped_is_still_a_stop(lane):
    lane.ev("blocked", {"reason": "initial_status"})
    lane.run("blocked", "gave up on the schema")
    lane.ev("blocked", {"kind": "needs_input", "reason": "which colour?"})
    lane.to("blocked")
    p = lane.pipe()
    assert p["stage"] == "stopped" and p["tier"] == "T3" and "which colour?" in p["reasons"][0]


def test_a_held_card_with_a_run_but_no_new_event_is_a_stop(lane):
    lane.ev("blocked", {"reason": "initial_status"})
    lane.run("crashed", "pid gone")
    lane.to("blocked")
    p = lane.pipe()
    assert p["stage"] == "stopped" and p["tier"] == "T3"


def test_red_verify_on_a_handed_back_card_stops(lane, monkeypatch):
    lane.ev("completed", {"summary": "built"})
    lane.to("done")
    monkeypatch.setattr(factory.Index, "report", lambda self, card: {"ok": False, "summary": "1 failed"})
    p = lane.pipe()
    assert p["stage"] == "stopped" and p["verify"]["ok"] is False and p["tier"] == "T3"


def test_landed_plan_status_wins_and_unsent_task_is_planned(tmp_path, monkeypatch):
    lane = Lane(tmp_path, monkeypatch, plan_status="done")
    lane.to("done")
    p = lane.pipe()
    assert p["stage"] == "landed" and p["lane_stage"] == "landed"
    (lane.vault / lane.plan).write_text((lane.vault / lane.plan).read_text().replace("status:: done", "status:: next").replace("card:: t_c1\n", ""))
    assert lane.pipe()["stage"] == "planned"


def test_missing_card_is_building_with_a_reason(lane):
    lane.status = None
    p = lane.pipe()
    assert p["stage"] == "building" and "isn't visible" in p["reasons"][0]


def test_lane_plan_needs_no_autonomy_but_old_plan_still_does(tmp_path, monkeypatch):
    assert Lane(tmp_path, monkeypatch).pipe() is not None        # autonomy unset (off) and flow: lane
    (tmp_path / "o").mkdir()
    old = Lane(tmp_path / "o", monkeypatch, meta="")
    assert old.pipe() is None                                    # old flow, autonomy off: no pipeline, as before


def test_flow_of():
    assert factory.flow_of({"flow": "lane"}) == "lane" and factory.flow_of({"flow": " Lane "}) == "lane"
    assert factory.flow_of({}) == "old" and factory.flow_of({"flow": "old"}) == "old" and factory.flow_of(None) == "old"
