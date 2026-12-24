"""The reconciler's pass for lane flow (`flow: lane`): send ready tasks, reassign stray review cards to the plan's
reviewer, land an approved `done` after re-running verify on the exact commit, and raise blocked / gave_up /
triage-routed / round-cap / unreviewed cards as owner items.

The board is a fixture sqlite db with Kanban's table shapes (read by the real overlays code); the `hermes kanban`
CLI is faked and mutates that db the way Kanban would. The repo is a real scratch git repo with real card worktrees.
"""
import json
import sqlite3
import subprocess
import time
from pathlib import Path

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
workspace: worktrees:master
commit_on_accept: true
max_retries: 2
max_runtime: 30m
{extra}---
# Lane

## Alpha
id:: alpha
code:: a.py
size:: S
accept:: run: grep -q "A = 3" a.py

## Beta
id:: beta
needs:: alpha
code:: b.py
size:: S
accept:: run: test -f b.py
"""
SCHEMA = """
CREATE TABLE tasks (id TEXT PRIMARY KEY, title TEXT, status TEXT, assignee TEXT, branch_name TEXT,
    completed_at INTEGER, started_at INTEGER, result TEXT);
CREATE TABLE task_events (id INTEGER PRIMARY KEY AUTOINCREMENT, task_id TEXT NOT NULL, run_id INTEGER,
    kind TEXT NOT NULL, payload TEXT, created_at INTEGER NOT NULL);
CREATE TABLE task_runs (id INTEGER PRIMARY KEY AUTOINCREMENT, task_id TEXT NOT NULL, profile TEXT, step_key TEXT,
    status TEXT NOT NULL, claim_lock TEXT, claim_expires INTEGER, worker_pid INTEGER, max_runtime_seconds INTEGER,
    last_heartbeat_at INTEGER, started_at INTEGER NOT NULL, ended_at INTEGER, outcome TEXT, summary TEXT,
    metadata TEXT, error TEXT, worker_started_at INTEGER);
"""


def _git(d, *a, check=True):
    r = subprocess.run(["git", "-C", str(d), "-c", "user.email=t@t", "-c", "user.name=t", *a], capture_output=True, text=True)
    assert not check or r.returncode == 0, (a, r.stderr)
    return r.stdout.strip()


# a builder's hand-off as the gate accepts it: the report, then the commit message that is published
HANDOFF = """built

COMMIT: Keep the counter in step with the file

The counter was read once at start-up, so a later write left it stale. It is now read again after each write,
which keeps the two in step.

TESTING: test_counter.py checks the value after a second write.
"""


class Board:
    """The fixture Kanban board: what the dispatcher and the workers would write."""

    def __init__(self, db):
        self.con = sqlite3.connect(db)
        self.con.executescript(SCHEMA)
        self.t = 1000

    def add(self, card, status="ready", assignee="builder", title=""):
        self.con.execute("insert into tasks(id,title,status,assignee) values (?,?,?,?)", (card, title or card, status, assignee))
        self.con.commit()

    def set(self, card, status=None, assignee=None):
        if status:
            self.con.execute("update tasks set status=? where id=?", (status, card))
        if assignee is not None:
            self.con.execute("update tasks set assignee=? where id=?", (assignee, card))
        self.con.commit()

    def get(self, card):
        return self.con.execute("select status,assignee from tasks where id=?", (card,)).fetchone()

    def ev(self, card, kind, payload=None, run=None):
        self.t += 10
        cur = self.con.execute("insert into task_events(task_id,run_id,kind,payload,created_at) values (?,?,?,?,?)",
                               (card, run, kind, json.dumps(payload or {}), self.t))
        self.con.commit()
        return cur.lastrowid

    def run(self, card, outcome, summary="", profile="builder"):
        self.t += 10
        cur = self.con.execute("insert into task_runs(task_id,profile,status,started_at,ended_at,outcome,summary,metadata) "
                               "values (?,?,?,?,?,?,?,?)", (card, profile, outcome, self.t, self.t + 5, outcome, summary, "{}"))
        self.con.commit()
        return cur.lastrowid

    # ---- what the workers do
    def builder_ships(self, card, reviewer="reviewer", summary=None):
        rid = self.run(card, "review_requested", HANDOFF if summary is None else summary)
        self.ev(card, "review_requested", {"summary": "built", "implementer": "builder", "reviewer": reviewer}, run=rid)
        self.set(card, "review", reviewer or "builder")

    def reviewer_asks(self, card, reason="fix it"):
        rid = self.run(card, "changes_requested", reason, profile="reviewer")
        self.ev(card, "changes_requested", {"reason": reason, "implementer": "builder", "reviewer": "reviewer", "status": "ready"}, run=rid)
        self.set(card, "ready", "builder")

    def reviewer_approves(self, card, profile="reviewer", summary="approved\nran the tests: ok"):
        rid = self.run(card, "completed", summary, profile=profile)
        self.ev(card, "completed", {"summary": "approved"}, run=rid)
        self.set(card, "done", profile)


class FakeKanban:
    """`dispatch._hermes` stand-in: create / assign / block act on the fixture board."""

    def __init__(self, board):
        self.board, self.calls, self.n = board, [], 0

    def verbs(self, verb):
        return [c["args"] for c in self.calls if verb in c["args"][:4] and c["args"][2 if c["args"][0] == "--board" else 0] == verb]

    def __call__(self, *args, timeout=60, input=None):
        self.calls.append({"args": list(args), "input": input})
        a = list(args)
        if a[:1] == ["--board"]:
            a = a[2:]
        out = ""
        if a[0] == "create":
            self.n += 1
            tid = f"t_{self.n:08x}"
            held = "--initial-status" in a
            self.board.add(tid, "blocked" if held else "ready", a[a.index("--assignee") + 1], a[1])
            out = json.dumps({"id": tid})
        elif a[0] == "assign":
            self.board.set(a[1], assignee=a[2])
        elif a[0] == "block":
            rest, kind, i = [], None, 1
            while i < len(a):
                if a[i] == "--kind":
                    kind, i = a[i + 1], i + 2
                else:
                    rest.append(a[i])
                    i += 1
            self.board.set(rest[0], "blocked")
            self.board.ev(rest[0], "blocked", {"kind": kind, "reason": " ".join(rest[1:])})
        elif a[0] == "comment":
            self.board.ev(a[1], "commented", {"text": " ".join(a[2:])})
        elif a[0] == "schedule":
            self.board.set(a[1], "scheduled")
            self.board.ev(a[1], "scheduled", {"reason": " ".join(a[2:])})
        return type("R", (), {"returncode": 0, "stdout": out, "stderr": ""})()


@pytest.fixture()
def env(tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "master")
    (repo / "a.py").write_text("A = 1\n")
    (repo / "b.py").write_text("B = 1\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "init")
    for k, v in (("NAME", "t"), ("EMAIL", "t@t")):
        monkeypatch.setenv(f"GIT_AUTHOR_{k}", v)
        monkeypatch.setenv(f"GIT_COMMITTER_{k}", v)
    home = tmp_path / "hermes"
    for cfg in ("config.yaml", "profiles/builder/config.yaml", "profiles/reviewer/config.yaml"):
        f = home / cfg
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text("model: {default: m, provider: lan}\n")
    (home / "kanban" / "boards" / "plans").mkdir(parents=True)
    vault = tmp_path / "vault"
    (vault / "Projects" / "Lane").mkdir(parents=True)
    (vault / P).write_text(PLAN.format(repo=repo, autonomy="auto", extra=""))
    from plangraph import dispatch, factory, journal, overlays, registry, service
    monkeypatch.setattr(registry, "HERMES", home)
    monkeypatch.setattr(overlays, "HERMES", home)
    monkeypatch.setattr(service, "VAULT", vault)
    monkeypatch.setenv("PLANGRAPH_JOURNAL_DIR", str(tmp_path / "j"))
    db = tmp_path / "kanban.db"
    board = Board(db)
    monkeypatch.setattr(overlays, "kanban_dbs", lambda: [("plans", db)])
    fake = FakeKanban(board)
    monkeypatch.setattr(dispatch, "_hermes", fake)

    class E:
        pass
    e = E()
    e.repo, e.vault, e.board, e.k, e.factory, e.journal, e.service = repo, vault, board, fake, factory, journal, service

    def edit(old, new):
        p = vault / P
        assert old in p.read_text()
        p.write_text(p.read_text().replace(old, new, 1))

    def plan():
        return service.load_plan(vault, P)

    def kinds(*want):
        return [x for x in journal.read_entries(P) if journal.kind_of(x) in want]

    def wt(nid="alpha"):
        return Path(plan().nodes[nid].f("worktree"))

    def card(nid="alpha"):
        return plan().nodes[nid].f("card")

    def status(nid="alpha"):
        return plan().nodes[nid].status

    def stage(nid="alpha"):
        return next(n for n in service.view(P)["nodes"] if n["id"] == nid)["pipeline"]

    e.edit, e.plan, e.kinds, e.wt, e.card, e.status, e.stage = edit, plan, kinds, wt, card, status, stage
    e.tick = lambda: factory.tick(P)
    return e


@pytest.fixture()
def sent(env):
    """Alpha has been sent: one card, one worktree, builder running."""
    r = env.tick()
    assert [a["did"] for a in r["actions"]] == ["sent"], r
    env.board.set(env.card(), "running")
    env.k.calls.clear()
    return env


def build(env, text):
    (env.wt() / "a.py").write_text(f"A = {text}\n")


# ----------------------------------------------------------------- end to end --
def test_two_review_rounds_then_landed(env):
    # 1. send: only alpha (beta needs it)
    r = env.tick()
    assert [(a["did"], a["node"]) for a in r["actions"]] == [("sent", "alpha")]
    c = env.card()
    assert c and env.card("beta") == "" and env.wt().is_dir()
    create = env.k.calls[0]["args"]
    assert create[:4] == ["--board", "plans", "create", "Alpha"] and "--initial-status" not in create   # sent live, not held
    env.board.set(c, "running")
    assert env.tick()["actions"] == []

    # 2. round 1: built, handed to the reviewer, changes asked
    build(env, 2)
    env.board.builder_ships(c)
    assert env.tick()["actions"] == []                      # reviewer named correctly: nothing to fix
    assert env.stage()["lane_stage"] == "reviewing" and env.stage()["round"] == 1
    env.board.reviewer_asks(c, "a.py: set A to 3 (proves it: grep)")
    assert env.tick()["actions"] == [] and env.stage()["lane_stage"] == "changes asked" and env.stage()["round"] == 2

    # 3. round 2: still wrong, changes asked again (at the cap, not over it)
    env.board.set(c, "running")
    build(env, 2)
    env.board.builder_ships(c)
    env.board.reviewer_asks(c, "still not 3")
    assert env.tick()["actions"] == [] and env.stage()["round"] == 3
    assert env.k.verbs("block") == []

    # 4. round 3: right, approved -> verify on the exact commit, merge, status done
    env.board.set(c, "running")
    build(env, 3)
    env.board.builder_ships(c)
    env.board.reviewer_approves(c)
    assert env.stage()["lane_stage"] == "approved"
    wt = env.wt()
    r = env.tick()
    dids = [(a["did"], a["node"]) for a in r["actions"]]
    assert dids == [("verified", "alpha"), ("decided", "alpha"), ("landed", "alpha"), ("sent", "beta")], dids
    assert env.status() == "done"
    assert _git(env.repo, "log", "-1", "--format=%s", "master") == "Keep the counter in step with the file"
    assert (env.repo / "a.py").read_text() == "A = 3\n"
    assert not wt.exists()                                  # worktree cleaned up by landing
    v = env.kinds("verify.result")[-1]
    assert v["card"] == c and v["ok"] is True and v["landing"] is True and v["fingerprint"]
    landed = env.kinds("factory.landed")[-1]
    assert landed["card"] == c and landed["node"] == "alpha" and landed["commit"] == _git(env.repo, "rev-parse", "--short", "master")
    assert env.stage()["stage"] == "landed"
    assert env.card("beta") and env.wt("beta").is_dir()     # downstream task sent only once alpha landed
    assert (env.wt("beta") / "a.py").read_text() == "A = 3\n"

    # 5. idempotent: nothing happens the second time
    env.board.set(env.card("beta"), "running")
    assert env.tick()["actions"] == []
    assert len(env.kinds("factory.landed")) == 1 and len(env.kinds("verify.result")) == 1


# ------------------------------------------------------------ stray reviewers --
def test_stray_review_card_is_reassigned_to_the_reviewer(sent):
    c = sent.card()
    sent.board.builder_ships(c, reviewer=None)              # the builder forgot to name one: the card stays with the builder
    assert sent.board.get(c) == ("review", "builder")
    assert "assigned to builder, not reviewer" in sent.stage()["reasons"][0]
    r = sent.tick()
    assert [(a["did"], a.get("to")) for a in r["actions"]] == [("reassigned", "reviewer")]
    assert sent.k.calls[-1]["args"] == ["--board", "plans", "assign", c, "reviewer"]
    assert sent.board.get(c) == ("review", "reviewer")
    e = sent.kinds("factory.reassigned")[-1]
    assert e["card"] == c and e["from_profile"] == "builder" and e["to"] == "reviewer"
    sent.k.calls.clear()
    assert sent.tick()["actions"] == [] and sent.k.calls == []          # once


def test_unassigned_review_card_is_assigned_too(sent):
    c = sent.card()
    sent.board.builder_ships(c, reviewer=None)
    sent.board.set(c, assignee="")
    assert [a["did"] for a in sent.tick()["actions"]] == ["reassigned"]


def test_cards_with_the_right_reviewer_or_not_in_review_are_left_alone(sent):
    c = sent.card()
    sent.board.builder_ships(c)
    assert sent.tick()["actions"] == [] and sent.k.calls == []
    sent.board.set(c, "running", "builder")
    assert sent.tick()["actions"] == [] and sent.k.calls == []


# ------------------------------------------------------------- landing guards --
def _approved(env, text=3, profile="reviewer"):
    c = env.card()
    env.board.set(c, "running")
    build(env, text)
    env.board.builder_ships(c)
    env.board.reviewer_approves(c, profile)
    return c


def test_red_verify_on_the_approved_commit_does_not_land(sent):
    c = _approved(sent, text=2)                              # the reviewer approved work that fails alpha's check
    r = sent.tick()
    assert [(a["did"], a["ok"]) for a in r["actions"] if a["did"] == "verified"] == [("verified", False)]
    assert not [a for a in r["actions"] if a["did"] in ("decided", "landed")]
    assert sent.status() == "next" or sent.status() != "done"
    assert not sent.kinds("factory.landed") and (sent.repo / "a.py").read_text() == "A = 1\n"
    p = sent.stage()
    assert p["stage"] == "stopped" and p["tier"] == "T3" and "approved commit" in p["reasons"][0]
    from plangraph import needs
    assert any(i["kind"] == "stopped" and i["node"] == "alpha" for i in needs.open_items(P))
    # the same commit is not re-verified every tick ...
    assert sent.tick()["actions"] == [] and len(sent.kinds("verify.result")) == 1
    # ... but a changed worktree is, and green lands
    build(sent, 3)
    dids = [a["did"] for a in sent.tick()["actions"]]
    assert dids[:3] == ["verified", "decided", "landed"] and sent.status() == "done"
    assert c == sent.kinds("factory.landed")[-1]["card"]


def test_self_approval_is_not_landed_and_is_raised(sent):
    c = _approved(sent, profile="builder")                  # the builder reviewed its own work
    assert sent.tick()["actions"][0]["did"] == "raised"
    assert sent.status() != "done" and not sent.kinds("verify.result") and not sent.kinds("factory.landed")
    raised = sent.kinds("factory.raised")
    assert len(raised) == 1 and raised[0]["what"] == "self_review" and raised[0]["card"] == c
    p = sent.stage()
    assert p["stage"] == "stopped" and "builder" in p["reasons"][0]
    assert sent.tick()["actions"] == []                     # raised once


def test_done_without_any_review_is_raised_not_landed(sent):
    c = sent.card()
    build(sent, 3)
    rid = sent.board.run(c, "completed", "built", profile="builder")
    sent.board.ev(c, "completed", {"summary": "built"}, run=rid)
    sent.board.set(c, "done")
    assert [a["did"] for a in sent.tick()["actions"]] == ["raised"]
    assert sent.kinds("factory.raised")[-1]["what"] == "unreviewed"
    assert sent.status() != "done" and not sent.kinds("factory.landed")
    assert sent.stage()["stage"] == "stopped" and "without a review" in sent.stage()["reasons"][0]
    assert sent.tick()["actions"] == []


def test_landing_conflict_keeps_the_worktree_and_raises(sent):
    c = _approved(sent)
    (sent.repo / "a.py").write_text("A = 9\n")              # master moved under the card
    _git(sent.repo, "commit", "-qam", "meanwhile")
    wt = sent.wt()
    r = sent.tick()
    did = {a["did"]: a for a in r["actions"]}
    assert "land failed" in did and "landed" not in did and did["land failed"]["errors"]
    assert sent.status() != "done" and wt.is_dir() and not sent.kinds("factory.landed")
    assert sent.kinds("factory.land_failed")[-1]["card"] == c
    assert _git(sent.repo, "status", "--porcelain") == ""   # nothing half-merged
    p = sent.stage()
    assert p["stage"] == "stopped" and "landing" in p["reasons"][0]
    assert sent.tick()["actions"] == []                     # no retry loop


def test_owner_gets_the_decision_when_the_plan_is_not_auto(env):
    env.edit("autonomy: auto", "autonomy: shadow")
    r = env.tick()
    assert r["actions"] == []                               # shadow never sends
    # hand a card over by hand
    env.board.add("t_9", "ready")
    env.service.apply(P, [{"op": "set", "node": "alpha", "field": "card", "value": "t_9"},
                          {"op": "set", "node": "alpha", "field": "worktree", "value": str(_wt(env))}], actor="test")
    (Path(_wt(env)) / "a.py").write_text("A = 3\n")
    env.board.builder_ships("t_9")
    env.board.reviewer_approves("t_9")
    dids = [a["did"] for a in env.tick()["actions"]]
    assert dids == ["verified", "decided"]                  # decided, not landed: it is the owner's call
    d = env.kinds("decision.made")[-1]
    assert d["action"] == "you" and d["would"] in ("land", "digest")
    assert env.status() != "done" and not env.kinds("factory.landed")
    assert env.tick()["actions"] == []                      # decided once
    p = env.stage()
    assert p["lane_stage"] == "approved" and p["review"]["verdict"] == "approve" and p["tier"] == d["tier"]
    # becoming auto later is a fresh decision on the same commit
    env.edit("autonomy: shadow", "autonomy: auto")
    assert [a["did"] for a in env.tick()["actions"]][:2] == ["decided", "landed"]
    assert env.status() == "done"


def _wt(env):
    from plangraph import dispatch
    return dispatch._card_worktree(str(env.repo), "master", P, "alpha")["path"]


# --------------------------------------------------------------------- raise --
def test_a_card_sent_held_is_not_raised_or_a_problem(sent):
    c = sent.card()
    sent.board.ev(c, "blocked", {"reason": "initial_status"})
    sent.board.set(c, "blocked")
    assert sent.tick()["actions"] == [] and not sent.kinds("factory.raised")
    p = sent.stage()
    assert p["stage"] == "queued" and p["tier"] is None
    from plangraph import needs
    assert not [i for i in needs.open_items(P) if i["node"] == "alpha"]


@pytest.mark.parametrize("kind,payload,status", [
    ("blocked", {"kind": "needs_input", "reason": "which colour?"}, "blocked"),
    ("gave_up", {"failures": 2, "error": "pid 9 exited"}, "blocked"),
    ("block_loop_detected", {"kind": "capability", "reason": "no browser"}, "triage"),
])
def test_stops_are_raised_once_per_event(sent, kind, payload, status):
    c = sent.card()
    sent.board.ev(c, kind, payload)
    sent.board.set(c, status)
    r = sent.tick()
    assert [a["did"] for a in r["actions"]] == ["raised"]
    e = sent.kinds("factory.raised")[-1]
    assert e["card"] == c and e["what"] == {"block_loop_detected": "routed_to_triage"}.get(kind, kind)
    assert list(payload.values())[-1] in e["reason"] or payload.get("error") in e["reason"]
    p = sent.stage()
    assert p["stage"] == "stopped" and p["tier"] == "T3"
    from plangraph import needs
    items = [i for i in needs.open_items(P) if i["node"] == "alpha"]
    assert items and items[0]["kind"] == "stopped" and items[0]["reason"].startswith("Stopped:")
    assert sent.tick()["actions"] == []                     # not again for the same event
    # the owner unblocks, it stops again: a new event raises again
    sent.board.set(c, "ready")
    sent.board.set(c, "running")
    assert sent.tick()["actions"] == []
    sent.board.ev(c, kind, payload)
    sent.board.set(c, status)
    assert [a["did"] for a in sent.tick()["actions"]] == ["raised"] and len(sent.kinds("factory.raised")) == 2


def test_a_held_card_with_no_stop_event_is_not_raised(sent):
    sent.board.set(sent.card(), "blocked")
    assert sent.tick()["actions"] == [] and not sent.kinds("factory.raised")


# --------------------------------------------------------------- round cap --
def test_round_cap_blocks_the_card_and_raises(sent):
    c = sent.card()
    for i in range(3):                                      # three changes_requested; the default cap is two
        sent.board.builder_ships(c)
        sent.board.reviewer_asks(c, f"round {i + 1} fixes")
    r = sent.tick()
    assert [a["did"] for a in r["actions"]] == ["round cap"]
    args = sent.k.verbs("block")[-1]
    assert args[:3] == ["--board", "plans", "block"] and c in args and "needs_input" in args and "round cap" in " ".join(args)
    assert sent.board.get(c)[0] == "blocked"
    cap = sent.kinds("factory.round_cap")[-1]
    assert cap["card"] == c and cap["rounds"] == 3 and cap["cap"] == 2
    p = sent.stage()
    assert p["stage"] == "stopped" and "round cap" in p["reasons"][0]
    from plangraph import needs
    assert any(i["node"] == "alpha" and i["kind"] == "stopped" and "round cap" in i["reason"] for i in needs.open_items(P))
    assert sent.tick()["actions"] == [] and len(sent.k.verbs("block")) == 1      # blocked once, and the block event is not raised twice
    assert not sent.kinds("factory.raised")
    # the owner lets it go on: the same history does not block it again
    sent.board.set(c, "ready")
    assert sent.tick()["actions"] == [] and len(sent.k.verbs("block")) == 1


def test_round_cap_within_the_cap_and_custom_cap(sent):
    c = sent.card()
    for i in range(2):
        sent.board.builder_ships(c)
        sent.board.reviewer_asks(c)
    assert sent.tick()["actions"] == []                     # two asks is within the default two
    sent.edit("commit_on_accept: true\n", "commit_on_accept: true\nmax_rounds: 1\n")
    assert [a["did"] for a in sent.tick()["actions"]] == ["round cap"]


def test_round_cap_never_blocks_a_running_card(sent):
    c = sent.card()
    for i in range(3):
        sent.board.builder_ships(c)
        sent.board.reviewer_asks(c)
    sent.board.set(c, "running")                            # a worker has it: blocking would orphan it
    assert sent.tick()["actions"] == [] and sent.k.verbs("block") == []
    sent.board.builder_ships(c)                             # handed to the reviewer: a card in review cannot be blocked either
    assert sent.tick()["actions"] == [] and sent.k.verbs("block") == []
    sent.board.reviewer_asks(c)                             # asked again: back in ready, nobody running it: now it is stopped
    assert [a["did"] for a in sent.tick()["actions"]] == ["round cap"]


def test_approval_after_the_cap_still_lands(sent):
    c = sent.card()
    for i in range(3):
        sent.board.builder_ships(c)
        sent.board.reviewer_asks(c)
    sent.board.set(c, "running")
    build(sent, 3)
    sent.board.builder_ships(c)
    sent.board.reviewer_approves(c)
    assert "landed" in [a["did"] for a in sent.tick()["actions"]] and sent.k.verbs("block") == []


# ---------------------------------------------------------------------- send --
def test_send_only_in_auto_and_honours_the_usual_refusals(env):
    env.edit("autonomy: auto", "autonomy: off")
    assert env.tick()["actions"] == [] and env.k.calls == []
    env.edit("autonomy: off", "autonomy: auto\nautosend: false")
    assert env.tick()["actions"] == [] and env.k.calls == []
    env.edit("autosend: false\n", "")
    env.edit("## Alpha\nid:: alpha\n", "## Alpha\nid:: alpha\nowner:: you\n")
    assert env.tick()["actions"] == []                      # the owner's own task is not sent to a worker
    env.edit("owner:: you\n", "")
    assert [a["did"] for a in env.tick()["actions"]] == ["sent"]


def test_send_does_not_wait_for_other_tasks_in_flight(env):
    p = env.vault / P
    p.write_text(p.read_text() + "\n## Gamma\nid:: gamma\ncode:: c.py\nsize:: S\naccept:: run: true\n")
    (env.repo / "c.py").write_text("C = 1\n")
    _git(env.repo, "add", "-A")
    _git(env.repo, "commit", "-qm", "c")
    r = env.tick()
    assert sorted(a["node"] for a in r["actions"] if a["did"] == "sent") == ["alpha", "gamma"]
    p.write_text(p.read_text() + "\n## Delta\nid:: delta\ncode:: d.py\nsize:: S\naccept:: run: true\n")
    (env.repo / "d.py").write_text("D = 1\n")
    _git(env.repo, "add", "-A")
    _git(env.repo, "commit", "-qm", "d")
    r = env.tick()                                          # alpha and gamma are still open: delta goes anyway
    assert [(a["did"], a["node"]) for a in r["actions"]] == [("sent", "delta")]
    assert env.tick()["actions"] == []


def test_send_does_not_start_a_task_that_clashes_with_one_in_flight(env):
    p = env.vault / P
    p.write_text(p.read_text() + "\n## Gamma\nid:: gamma\ncode:: a.py\nsize:: S\naccept:: run: true\n")
    r = env.tick()
    assert [a["node"] for a in r["actions"] if a["did"] == "sent"] == ["alpha"]   # same file: one at a time
    assert env.card("gamma") == ""


def test_send_reports_a_refused_preflight(env):
    env.edit("reviewer: reviewer\n", "reviewer: ghost\n")
    r = env.tick()
    assert [a["did"] for a in r["actions"]] == ["send refused"] and "ghost" in json.dumps(r["actions"][0]["errors"])
    assert env.k.calls == []


def test_paused_plan_does_nothing(sent):
    sent.board.builder_ships(sent.card(), reviewer=None)
    sent.factory.set_paused(P, True)
    assert sent.tick() == {"mode": "auto", "paused": True, "actions": []} and sent.k.calls == []


# ------------------------------------------------------------- old flow / runner --
def test_old_flow_plans_do_not_get_the_lane_pass(env, monkeypatch):
    env.edit("flow: lane\n", "")
    monkeypatch.setattr(env.factory, "_tick_lane", lambda *a, **k: pytest.fail("lane pass on an old-flow plan"))
    env.edit("autonomy: auto", "autonomy: off")
    assert env.tick() == {"mode": "off", "paused": False, "actions": [], "note": "autonomy is off for this plan"}
    assert env.factory.autopilot(P) == {"mode": "off", "paused": False}     # no new keys for the old flow


def test_runner_ticks_a_lane_plan_even_with_autonomy_off(env, monkeypatch):
    from plangraph import runner
    env.edit("autonomy: auto", "autonomy: off")
    env.board.add("t_7", "review", "builder")
    env.service.apply(P, [{"op": "set", "node": "alpha", "field": "card", "value": "t_7"}], actor="t")
    env.board.ev("t_7", "review_requested", {"implementer": "builder", "reviewer": None})
    r = runner.tick_plan(P)
    assert "result" in r and [a["did"] for a in r["result"]["actions"]] == ["reassigned"]
    assert env.kinds("factory.heartbeat")
    # an old-flow plan with autonomy off is still skipped
    env.edit("flow: lane\n", "")
    assert runner.tick_plan(P) == {"plan": P, "skipped": "autonomy is off"}


def test_runner_survives_a_lane_error(env, monkeypatch):
    from plangraph import runner
    monkeypatch.setattr(env.factory, "_tick_lane", lambda *a, **k: 1 / 0)
    r = runner.tick_plan(P)
    assert "ZeroDivisionError" in r["error"] and env.kinds("factory.error")


def test_flow_is_reported_for_lane_plans_only(env):
    assert env.factory.autopilot(P) == {"mode": "auto", "paused": False, "flow": "lane"}


# ------------------------------------------------------------- stall check --
def _progress(env, card, state, ago_s):
    """Seed a `card.progress` as if the card worktree was last seen in `state` `ago_s` seconds ago."""
    env.journal.emit("card.progress", P, "factory", "alpha", card=card, state=state, ts=time.time() - ago_s)


def test_a_running_builder_that_changed_nothing_is_parked_and_resent(sent):
    # Two builder cards ran 75 minutes changing no file while their heartbeats looked healthy.
    c = sent.card()
    fp = sent.factory._tree_fingerprint(str(sent.wt()))["id"]
    _progress(sent, c, fp, 40 * 60)                          # the worktree has stood still for 40 minutes
    r = sent.tick()
    assert [a["did"] for a in r["actions"]] == ["stalled"], r
    a = r["actions"][0]
    assert a["node"] == "alpha" and a["card"] == c and a["minutes"] >= 30 and a["blocked"] is False
    assert sent.k.verbs("comment") and c in sent.k.verbs("schedule")[-1]   # commented and stopped
    assert sent.board.get(c)[0] == "scheduled"                # parked, not blocked: it is re-sent next tick
    ev = sent.kinds("card.stalled")[-1]
    assert ev["card"] == c and ev["node"] == "alpha" and ev["minutes"] >= 30 and ev["blocked"] is False
    assert sent.card() == ""                                  # the node's card:: was cleared through ops
    # the next tick's normal dispatch sends the task again with a fresh card
    sent.k.calls.clear()
    r2 = sent.tick()
    assert [x["did"] for x in r2["actions"]] == ["sent"], r2
    assert sent.card() and sent.card() != c and sent.board.get(sent.card())[0] == "ready"


def test_a_card_that_wrote_a_change_resets_the_clock(sent):
    c = sent.card()
    old = sent.factory._tree_fingerprint(str(sent.wt()))["id"]
    _progress(sent, c, old, 40 * 60)                          # the last state we saw is 40 minutes old ...
    build(sent, 3)                                            # ... but the builder wrote something since
    r = sent.tick()
    assert r["actions"] == [] and not sent.kinds("card.stalled")
    assert sent.board.get(c)[0] == "running"
    assert sent.kinds("card.progress")[-1]["state"] == sent.factory._tree_fingerprint(str(sent.wt()))["id"]


def test_a_fresh_card_is_not_stalled_before_the_limit(sent):
    assert sent.tick()["actions"] == []                       # dispatched just now: the clock starts at the card
    assert sent.board.get(sent.card())[0] == "running" and not sent.kinds("card.stalled")
    assert sent.kinds("card.progress")[-1]["card"] == sent.card()   # the state is journaled for the next tick


def test_a_card_with_no_worktree_is_never_stalled(sent):
    sent.service.apply(P, [{"op": "set", "node": "alpha", "field": "worktree", "value": ""}], actor="t")
    assert sent.tick()["actions"] == [] and not sent.kinds("card.stalled")


def test_a_second_stall_blocks_the_node_for_the_owner(sent):
    c = sent.card()
    fp = sent.factory._tree_fingerprint(str(sent.wt()))["id"]
    sent.journal.emit("card.stalled", P, "factory", "alpha", card="t_old1", minutes=31, state="x", blocked=False)
    _progress(sent, c, fp, 40 * 60)
    r = sent.tick()
    assert [a["did"] for a in r["actions"]] == ["stall blocked"], r
    assert sent.kinds("card.stalled")[-1]["blocked"] is True
    assert sent.board.get(c)[0] == "blocked" and sent.card() == c   # the card stays with the node for the owner
    assert sent.k.verbs("schedule") == []                     # blocked instead of re-sent
    # the next tick raises the stopped card for the owner, the way any blocked card is
    assert [a["did"] for a in sent.tick()["actions"]] == ["raised"]
    assert sent.kinds("factory.raised")[-1]["card"] == c
