"""Switching a plan to `flow: lane` must stop the lane from judging cards created before the switch.

The case: the plan went `flow: lane` while 18 old-flow nodes were still in
`review` with old-flow cards. The first runner pass raised every one as 'completed without a review'
(`factory.raised`), so Needs showed 18 stopped tasks that are really old-flow work awaiting a decision.

The Hermes-native rule: no card switches flow mid-build. A card is a lane card iff its
`card.dispatched` event carries `flow: lane` (dispatch only tags it for lane plans). Everything else is
old-flow work: the lane reconciler never judges it (no raise, no send-back, no reassign) and lists the
open set once per distinct set as `factory.pre_switch`. A card the owner made outside dispatch (no
`card.dispatched` event) keeps being judged as before.
"""
import json
import sqlite3

from plangraph import dispatch, factory, journal, overlays, service

SCHEMA = """
CREATE TABLE tasks (id TEXT PRIMARY KEY, title TEXT, status TEXT, assignee TEXT, result TEXT);
CREATE TABLE task_events (id INTEGER PRIMARY KEY AUTOINCREMENT, task_id TEXT NOT NULL, run_id INTEGER,
    kind TEXT NOT NULL, payload TEXT, created_at INTEGER NOT NULL);
CREATE TABLE task_runs (id INTEGER PRIMARY KEY AUTOINCREMENT, task_id TEXT NOT NULL, profile TEXT, step_key TEXT,
    status TEXT NOT NULL, claim_lock TEXT, claim_expires INTEGER, worker_pid INTEGER, max_runtime_seconds INTEGER,
    last_heartbeat_at INTEGER, started_at INTEGER NOT NULL, ended_at INTEGER, outcome TEXT, summary TEXT,
    metadata TEXT, error TEXT, worker_started_at INTEGER);
"""

WHY = "pre-switch: created before the plan went `flow: lane`; it waits on an old-flow decision, the factory does not judge it"


class Switch:
    """A lane-flow plan with two tasks: `old` (card dispatched before the switch, no flow tag) and
    `new` (card dispatched after it, tagged `flow: lane`)."""

    def __init__(self, tmp_path, monkeypatch, *, lane=("new",), dispatched=("old", "new"), status="review"):
        self.db = tmp_path / "kanban.db"
        self.con = sqlite3.connect(self.db)
        self.con.executescript(SCHEMA)
        self.t = 1000
        self.vault = tmp_path / "vault"
        (self.vault / "P").mkdir(parents=True)
        self.plan = "P/lane.md"
        self.node_status = {"old": status, "new": status}
        self.statuses = {"t_old": "review", "t_new": "ready"}
        self.assignees = {"t_old": "builder", "t_new": "builder"}
        self.write_plan()
        monkeypatch.setattr(service, "VAULT", self.vault)
        monkeypatch.setenv("PLANGRAPH_JOURNAL_DIR", str(tmp_path / "journal"))
        monkeypatch.setattr(overlays, "kanban_dbs", lambda: [("game", self.db)])
        monkeypatch.setattr(overlays, "kanban_lookup", self.lookup)
        for nid in ("old", "new"):
            if nid not in dispatched:
                continue
            card = "t_" + nid
            if nid in lane:
                journal.card_dispatched(self.plan, nid, card, profile="builder", board="game",
                                        flow="lane", reviewer="reviewer")
            else:
                journal.card_dispatched(self.plan, nid, card, profile="builder", board="game")

    def write_plan(self):
        o, n = self.node_status["old"], self.node_status["new"]
        (self.vault / self.plan).write_text(
            "---\ntype: plan\nboard: game\nassignee: builder\nreviewer: reviewer\nflow: lane\n---\n# Game\n\n"
            f"## Old work\nid:: old\nstatus:: {o}\naccept:: run: true\ncard:: t_old\n\n"
            f"## New work\nid:: new\nstatus:: {n}\naccept:: run: true\ncard:: t_new\n")

    def set_node(self, nid, status):
        self.node_status[nid] = status
        self.write_plan()

    def lookup(self, ids):
        out = {}
        for c in ids:
            if c in self.statuses:
                out[c] = {"board": "game", "status": self.statuses[c], "assignee": self.assignees[c],
                          "result": "", "last_run": self.last_run(c)}
        return out

    def last_run(self, card):
        r = self.con.execute(
            "select status,outcome,summary from task_runs where task_id=? order by id desc limit 1", (card,)).fetchone()
        return {"status": r[0], "outcome": r[1], "summary": r[2] or ""} if r else None

    def set(self, card, status, assignee=None):
        self.statuses[card] = status
        if assignee:
            self.assignees[card] = assignee

    def ev(self, card, kind, payload=None, run=None):
        self.t += 10
        self.con.execute("insert into task_events(task_id,run_id,kind,payload,created_at) values (?,?,?,?,?)",
                         (card, run, kind, json.dumps(payload or {}), self.t))
        self.con.commit()

    def run(self, card, outcome, summary="", profile="builder", metadata=None):
        self.t += 10
        cur = self.con.execute(
            "insert into task_runs(task_id,profile,status,started_at,ended_at,outcome,summary,metadata) "
            "values (?,?,?,?,?,?,?,?)",
            (card, profile, outcome, self.t, self.t + 5, outcome, summary, json.dumps(metadata or {})))
        self.con.commit()
        return cur.lastrowid

    def tick(self):
        return factory.tick(self.plan)

    def evs(self, kind):
        return [e for e in journal.read_entries(self.plan) if e.get("kind") == kind]

    def raised(self, card):
        return [e for e in self.evs("factory.raised") if e.get("card") == card]

    def pipe(self, nid):
        return next(n for n in service.view(self.plan)["nodes"] if n["id"] == nid).get("pipeline")

    def done_without_review(self, card):
        """What the old-flow builder left: a run that completed and the card itself completed."""
        r = self.run(card, "completed", "built")
        self.ev(card, "completed", {"summary": "built"}, run=r)


# ------------------------------------------------------------------- the tick

def test_pre_switch_done_card_is_listed_not_raised(tmp_path, monkeypatch):
    s = Switch(tmp_path, monkeypatch)
    s.set("t_old", "done")
    s.done_without_review("t_old")
    s.tick()
    assert s.raised("t_old") == []                       # it must not raise 'unreviewed'
    pre = s.evs("factory.pre_switch")
    assert len(pre) == 1
    assert pre[0]["cards"] == ["t_old"]
    assert "old flow" in pre[0]["reason"]


def test_pre_switch_listing_is_once_per_distinct_set(tmp_path, monkeypatch):
    s = Switch(tmp_path, monkeypatch)
    s.set("t_old", "done")
    s.done_without_review("t_old")
    s.tick()
    s.tick()
    s.tick()
    assert len(s.evs("factory.pre_switch")) == 1         # the set is unchanged, so no re-listing
    assert s.raised("t_old") == []


def test_lane_done_card_still_gets_raised(tmp_path, monkeypatch):
    """The lane's judgment is unchanged for cards it owns: a lane card built without a review still raises."""
    s = Switch(tmp_path, monkeypatch)
    s.set("t_new", "done")
    s.done_without_review("t_new")
    s.tick()
    assert [e.get("what") for e in s.raised("t_new")] == ["unreviewed"]
    assert s.raised("t_old") == []                       # the old-flow card beside it is untouched
    pre = s.evs("factory.pre_switch")
    assert len(pre) == 1 and pre[0]["cards"] == ["t_old"]


def test_pre_switch_review_card_is_not_reassigned(tmp_path, monkeypatch):
    calls = []

    def fake(*args, timeout=60, input=None):
        calls.append(list(args))
        return type("R", (), {"returncode": 0, "stdout": "", "stderr": ""})()

    monkeypatch.setattr(dispatch, "_hermes", fake)
    s = Switch(tmp_path, monkeypatch)
    s.set("t_old", "review", "builder")                  # in review, assigned to the old-flow builder
    s.tick()
    assert calls == []                                   # the lane must not reassign a card it does not own
    assert s.evs("factory.reassigned") == []


def test_pre_switch_blocked_card_is_not_raised(tmp_path, monkeypatch):
    s = Switch(tmp_path, monkeypatch)
    s.set("t_old", "blocked")
    s.ev("t_old", "blocked", {"reason": "waiting on the owner"})
    s.tick()
    assert s.raised("t_old") == []                       # the lane must not invent a stop for old-flow work
    assert [e["cards"] for e in s.evs("factory.pre_switch")] == [["t_old"]]


def test_listing_follows_the_set(tmp_path, monkeypatch):
    s = Switch(tmp_path, monkeypatch, lane=())           # both cards are from before the switch
    s.set("t_old", "done"); s.done_without_review("t_old")
    s.set("t_new", "done"); s.done_without_review("t_new")
    s.tick()
    pre = s.evs("factory.pre_switch")
    assert [e["cards"] for e in pre] == [["t_old", "t_new"]]
    s.set_node("new", "done")                            # the owner accepted one of them
    s.tick()
    pre = s.evs("factory.pre_switch")
    assert [e["cards"] for e in pre] == [["t_old", "t_new"], ["t_old"]]
    s.set_node("old", "done")                            # the set empties: nothing more to list
    s.tick()
    assert len(s.evs("factory.pre_switch")) == 2


def test_card_made_outside_dispatch_is_judged_as_before(tmp_path, monkeypatch):
    """A node with no `card.dispatched` event at all (the owner made the card) is not `pre-switch`."""
    s = Switch(tmp_path, monkeypatch, dispatched=("new",))
    s.set("t_old", "done")
    s.done_without_review("t_old")
    s.tick()
    assert [e.get("what") for e in s.raised("t_old")] == ["unreviewed"]
    assert s.evs("factory.pre_switch") == []


# ------------------------------------------------------------------- the view

def test_pre_switch_stage_on_a_review_card(tmp_path, monkeypatch):
    s = Switch(tmp_path, monkeypatch)
    s.set("t_old", "review", "builder")
    p = s.pipe("old")
    assert p["stage"] == "reviewing" and p["lane_stage"] == "pre-switch"
    assert p["reasons"][0] == WHY
    assert not any("not reviewer" in r for r in p["reasons"])     # no reassign hint for a card the lane skips


def test_pre_switch_stage_on_a_done_card(tmp_path, monkeypatch):
    s = Switch(tmp_path, monkeypatch)
    s.set("t_old", "done")
    s.done_without_review("t_old")
    p = s.pipe("old")
    assert p["stage"] == "reviewing" and p["lane_stage"] == "pre-switch"
    assert p["reasons"][0] == WHY
    assert not any("without a review" in r for r in p["reasons"])


def test_pre_switch_stage_on_a_running_and_ready_card(tmp_path, monkeypatch):
    s = Switch(tmp_path, monkeypatch)
    s.set("t_old", "running")
    s.run("t_old", "running", "working", metadata={"step": 3})
    p = s.pipe("old")
    assert p["stage"] == "building" and p["lane_stage"] == "pre-switch"
    s.set("t_old", "ready")
    p = s.pipe("old")
    assert p["stage"] == "queued" and p["lane_stage"] == "pre-switch"
    s.set("t_old", "blocked")
    s.ev("t_old", "blocked", {"reason": "waiting on the owner"})
    p = s.pipe("old")
    assert p["stage"] == "stopped" and p["lane_stage"] == "pre-switch"
    assert any("the worker stopped: waiting on the owner" in r for r in p["reasons"])


def test_lane_stage_unchanged_for_lane_cards(tmp_path, monkeypatch):
    s = Switch(tmp_path, monkeypatch)
    s.set("t_new", "review", "reviewer")
    s.ev("t_new", "review_requested", {"summary": "hand off"}, run=s.run("t_new", "completed", "built"))
    p = s.pipe("new")
    assert p["stage"] == "reviewing" and p["lane_stage"] == "reviewing"
    s.set("t_new", "done")
    p = s.pipe("new")
    assert p["stage"] == "verifying" and p["lane_stage"] == "checking"
    assert p["reasons"][0] == "built, no reviewer asked yet; its tests run next"
