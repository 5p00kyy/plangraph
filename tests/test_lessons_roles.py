"""plangraph lessons roles (docs/roles.md): every role has its own `plangraph-lessons` skill and the owner
accepts each one. `lessons.accept` routes by the lesson's role — spec-writer lessons (accepted critic
findings, post-dispatch faults) to the plan's planner profile's skill, critic lessons to the plan's critic
profile's, reviewer lessons to that reviewer profile's, builder lessons (and entries without a role) to the
builder's default target; an explicit `--into` still wins."""
import json
import re
import shutil
import sqlite3
from pathlib import Path

import pytest

FIX = Path(__file__).parent / "fixtures" / "vault"
P = "Projects/Demo/Plan.md"
NOW = 1_800_000_000.0

SCHEMA = """
CREATE TABLE tasks (id TEXT PRIMARY KEY, title TEXT, status TEXT);
CREATE TABLE task_comments (id INTEGER PRIMARY KEY AUTOINCREMENT, task_id TEXT NOT NULL, author TEXT NOT NULL,
    body TEXT NOT NULL, created_at INTEGER NOT NULL);
CREATE TABLE task_events (id INTEGER PRIMARY KEY AUTOINCREMENT, task_id TEXT NOT NULL, run_id INTEGER,
    kind TEXT NOT NULL, payload TEXT, created_at INTEGER NOT NULL);
CREATE TABLE task_runs (id INTEGER PRIMARY KEY AUTOINCREMENT, task_id TEXT NOT NULL, profile TEXT, step_key TEXT,
    status TEXT NOT NULL, claim_lock TEXT, claim_expires INTEGER, worker_pid INTEGER, max_runtime_seconds INTEGER,
    last_heartbeat_at INTEGER, started_at INTEGER NOT NULL, ended_at INTEGER, outcome TEXT, summary TEXT,
    metadata TEXT, error TEXT, worker_started_at INTEGER);
"""


@pytest.fixture()
def env(tmp_path, monkeypatch):
    from plangraph import journal, lessons, overlays, service
    vault = tmp_path / "vault"
    shutil.copytree(FIX, vault)
    monkeypatch.setenv("PLANGRAPH_JOURNAL_DIR", str(tmp_path / "journal"))
    monkeypatch.delenv("PLANGRAPH_LESSONS_FILE", raising=False)
    monkeypatch.setattr(service, "VAULT", vault)
    plan = vault / P
    text = plan.read_text()
    text = text.replace("project: Demo\n",
                        "project: Demo\nboard: lessonsboard\nplanner: myplanner\ncritic: mycritic\n"
                        "reviewer: heavyrv\nreviewer_light: lightrv\n", 1)
    text = text.replace("### API\n", "### API\ncard:: t_api\n", 1).replace("### UI\n", "### UI\ncard:: t_ui\n", 1)
    plan.write_text(text)
    home = tmp_path / "hermes"
    (home / "kanban" / "boards" / "lessonsboard").mkdir(parents=True)
    db = home / "kanban" / "boards" / "lessonsboard" / "kanban.db"
    con = sqlite3.connect(db)
    con.executescript(SCHEMA)
    con.commit()
    con.close()
    monkeypatch.setattr(overlays, "HERMES", home)
    # HOME points at the fake home, so the role targets (~/.hermes/profiles/<p>/...) land under tmp
    monkeypatch.setenv("HOME", str(home))
    return type("Env", (), {"journal": journal, "lessons": lessons, "db": db, "svc": service, "tmp": tmp_path,
                            "vault": vault, "home": home})


def skill_file(env, profile):
    return env.home / ".hermes" / "profiles" / profile / "skills" / "plangraph-lessons" / "SKILL.md"


def comment_by(env, task, author, body, at=NOW - 50):
    con = sqlite3.connect(env.db)
    con.execute("insert into task_comments(task_id,author,body,created_at) values (?,?,?,?)", (task, author, body, at))
    con.commit()
    con.close()


def jev(env, kind, node, card, ts=NOW - 80, **f):
    env.journal.append(env.journal.envelope(kind, P, "test", node, ts=ts, card=card, **f))


def write_proposal(env, pid, status, decided, reason, ops, node=None, source="critic"):
    from plangraph import proposals, service
    f = proposals.proposals_file(service._safe_rel(P))
    store = {"next": int(pid[1:]) + 1, "items": []}
    if f.is_file():
        store = json.loads(f.read_text())
    store["items"].append({"id": pid, "status": status, "plan": P, "ops": ops, "reason": reason, "source": source,
                           "actor": "critic", "base": {}, "problems": [], "created": NOW - 300, "decided": decided,
                           "node": node})
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(json.dumps(store))


def queue_entry(env, lid, role, role_profile="", kind="changes_requested", card="t_api", **kw):
    """One queue entry shaped like `enqueue` writes it (role is the field `accept` routes on)."""
    from plangraph import lessons
    c = {"id": lid, "plan": P, "node": "api", "card": card, "kind": kind,
         "evidence": "tests missing for the empty case", "run": None, "session": None, "source": "s", "at": NOW,
         "role": role, "role_profile": role_profile}
    d = {"status": "ok", "lesson": kw.get("lesson", f"A {role} lesson."), "cited": "tests missing", "profile": "p"}
    e = env.lessons.enqueue(c, d)
    assert e and e["id"] == lid
    return e


def fake_model(answer):
    calls = []

    def ask(profile, prompt):
        calls.append((profile, prompt))
        return answer(prompt) if callable(answer) else answer
    ask.calls = calls
    return ask


def cite_model():
    """A model that always returns one valid draft: it quotes the prompt's own evidence block back, so the
    citation check passes for whichever candidate is asking."""
    calls = []

    def ask(profile, prompt):
        calls.append((profile, prompt))
        m = re.search(r"<<<EVIDENCE\n(.*?)\nEVIDENCE>>>", prompt, re.S)
        quote = (m.group(1) if m else "evidence")[:40].strip()
        return json.dumps({"lesson": "Do the thing the evidence says is missing.", "evidence": quote})
    ask.calls = calls
    return ask


# ----------------------------------------------------------------------------------------------- role targets --
def test_role_targets(env):
    from plangraph import lessons, service
    from plangraph.model import load_plan
    plan = load_plan(service.VAULT, service._safe_rel(P))
    # builder: the current default ($PLANGRAPH_LESSONS_FILE, else the builder profile's skill)
    assert lessons.role_target(plan, "builder") == skill_file(env, "builder")
    assert lessons.role_target(plan, "") == skill_file(env, "builder")
    # spec-writer -> the plan's planner profile; critic -> the plan's critic profile
    assert lessons.role_target(plan, "spec-writer") == skill_file(env, "myplanner")
    assert lessons.role_target(plan, "critic") == skill_file(env, "mycritic")
    # reviewer -> that reviewer profile's skill; the entry's profile wins, else the plan's reviewer:
    assert lessons.role_target(plan, "reviewer", "lightrv") == skill_file(env, "lightrv")
    assert lessons.role_target(plan, "reviewer") == skill_file(env, "heavyrv")
    with pytest.raises(lessons.LessonError, match="unknown lesson role"):
        lessons.role_target(plan, "qa")


def test_role_target_honours_env_for_builder(env, monkeypatch):
    from plangraph import lessons, service
    from plangraph.model import load_plan
    plan = load_plan(service.VAULT, service._safe_rel(P))
    decoy = env.tmp / "decoy.md"
    monkeypatch.setenv("PLANGRAPH_LESSONS_FILE", str(decoy))
    assert lessons.role_target(plan, "builder") == decoy
    assert lessons.role_target(plan, "spec-writer") == skill_file(env, "myplanner")   # env never routes others


# ------------------------------------------------------------------------------------------------ routing --
def test_accept_routes_by_role(env):
    from plangraph import lessons
    eb = queue_entry(env, "l-b1", "builder")
    er = queue_entry(env, "l-r1", "reviewer", "lightrv")
    es = queue_entry(env, "l-s1", "spec-writer")
    ec = queue_entry(env, "l-c1", "critic")
    rb = lessons.accept(eb["id"])
    rr = lessons.accept(er["id"])
    rs = lessons.accept(es["id"])
    rc = lessons.accept(ec["id"])
    assert (rb["file"], rr["file"], rs["file"], rc["file"]) == (
        str(skill_file(env, "builder")), str(skill_file(env, "lightrv")),
        str(skill_file(env, "myplanner")), str(skill_file(env, "mycritic")))
    assert (rb["role"], rr["role"], rs["role"], rc["role"]) == ("builder", "reviewer", "spec-writer", "critic")
    assert "A builder lesson." in skill_file(env, "builder").read_text()
    assert "A reviewer lesson." in skill_file(env, "lightrv").read_text()
    assert "A spec-writer lesson." in skill_file(env, "myplanner").read_text()
    assert "A critic lesson." in skill_file(env, "mycritic").read_text()
    # each role's lesson lands only in its own file
    assert "A reviewer lesson." not in skill_file(env, "builder").read_text()
    for p in ("heavyrv",):
        assert not skill_file(env, p).is_file()


def test_accept_into_beats_role(env):
    from plangraph import lessons
    e = queue_entry(env, "l-i1", "spec-writer")
    r = lessons.accept(e["id"], into=str(env.tmp / "explicit.md"))
    assert r["file"] == str(env.tmp / "explicit.md")
    assert "A spec-writer lesson." in (env.tmp / "explicit.md").read_text()
    assert not skill_file(env, "myplanner").is_file()


def test_reviewer_comment_routes_to_that_reviewers_skill(env):
    from plangraph import lessons
    comment_by(env, "t_ui", "lightrv", "finding: lesson: Check the node's done:: line before asking for changes; "
                                   "a done node has already passed once.")
    c = lessons.candidates(P, 24, now=NOW)
    assert [(x["kind"], x["role"], x["role_profile"], x["card"]) for x in c] == \
        [("lesson", "reviewer", "lightrv", "t_ui")]
    # the light reviewer's comment is a lesson of the reviewer role, whatever the other reviewers are
    r = lessons.scan(P, 24, draft_it=True, now=NOW)          # a role's own lesson is its own draft: no model call
    assert len(r["queued"]) == 1 and r["queued"][0]["role"] == "reviewer" and r["queued"][0]["role_profile"] == "lightrv"
    out = lessons.accept(r["queued"][0]["id"])
    assert out["file"] == str(skill_file(env, "lightrv"))
    assert not skill_file(env, "builder").is_file()
    assert not skill_file(env, "heavyrv").is_file()


def test_heavy_reviewer_comment_routes_to_heavy(env):
    from plangraph import lessons
    comment_by(env, "t_ui", "heavyrv", "finding: lesson: A T1 card goes to the heavy reviewer, never down.")
    c = lessons.candidates(P, 24, now=NOW)
    assert [(x["role"], x["role_profile"]) for x in c] == [("reviewer", "heavyrv")]


# --------------------------------------------------------------------------------------------- critic findings --
def test_accepted_critic_finding_is_a_spec_writer_lesson(env):
    from plangraph import lessons
    write_proposal(env, "p1", "accepted", NOW - 200,
                   "the spec never says which tests prove the empty case",
                   [{"op": "desc", "node": "api", "text": "the api node must name its acceptance tests"}], node="api")
    c = lessons.candidates(P, 24, now=NOW)
    assert [(x["kind"], x["role"], x["role_profile"], x["node"]) for x in c] == \
        [("critic_finding", "spec-writer", "myplanner", "api")]
    assert c[0]["evidence"].startswith("the spec never says which tests prove the empty case")
    assert '"op": "desc"' in c[0]["evidence"]                     # the proposed op is part of the evidence
    r = lessons.scan(P, 24, draft_it=True, now=NOW,
                     ask=fake_model(json.dumps({"lesson": "Name the acceptance tests in the spec node; a builder "
                                                          "must not invent them.",
                                                "evidence": "never says which tests"})))
    assert len(r["queued"]) == 1 and r["queued"][0]["role"] == "spec-writer"
    out = lessons.accept(r["queued"][0]["id"])
    assert out["file"] == str(skill_file(env, "myplanner"))
    assert "must not invent them." in skill_file(env, "myplanner").read_text()


def test_only_seat_accepted_critic_findings_count(env):
    from plangraph import lessons
    write_proposal(env, "p1", "accepted", NOW - 200, "an accepted finding", [])
    write_proposal(env, "p2", "open", None, "an open finding the owner has not accepted", [])
    write_proposal(env, "p3", "dropped", NOW - 200, "a dropped finding", [])
    write_proposal(env, "p4", "accepted", NOW - 9 * 86400, "an accepted finding outside the window", [])
    c = lessons.candidates(P, 24, now=NOW)
    assert [x["source"] for x in c] == ["accepted critic proposal p1"]


# --------------------------------------------------------------------------------------- post-dispatch faults --
def test_planner_lesson_on_dispatched_card_is_a_post_dispatch_fault(env):
    from plangraph import lessons
    jev(env, "card.dispatched", "ui", "t_ui", ts=NOW - 1000)
    comment_by(env, "t_ui", "myplanner", "finding: lesson: Name the failing test in the code:: line so a builder "
                                        "cannot pass an unrun check.")
    comment_by(env, "t_api", "myplanner", "finding: lesson: The api node needs a repo:: line before its card "
                                         "can be dispatched.")
    c = lessons.candidates(P, 24, now=NOW)
    by = {x["card"]: x for x in c}
    # the dispatched card: the planner's own lesson is a fault the spec shipped with
    assert by["t_ui"]["kind"] == "post_dispatch_fault"
    assert (by["t_ui"]["role"], by["t_ui"]["role_profile"]) == ("spec-writer", "myplanner")
    # the same comment on a card that never dispatched is a plain lesson, still the spec-writer's
    assert (by["t_api"]["kind"], by["t_api"]["role"]) == ("lesson", "spec-writer")
    r = lessons.scan(P, 24, draft_it=True, now=NOW)
    roles = sorted((e["kind"], e["role"]) for e in r["queued"])
    assert roles == [("lesson", "spec-writer"), ("post_dispatch_fault", "spec-writer")]
    out = lessons.accept([e for e in r["queued"] if e["kind"] == "post_dispatch_fault"][0]["id"])
    assert out["file"] == str(skill_file(env, "myplanner"))
    assert "cannot pass an unrun check." in skill_file(env, "myplanner").read_text()


def test_critic_lesson_goes_to_the_critic_profile(env):
    from plangraph import lessons
    comment_by(env, "t_ui", "mycritic", "finding: lesson: A finding must quote the source line it rests on; "
                                       "one that cannot is dropped before it costs a turn.")
    c = lessons.candidates(P, 24, now=NOW)
    assert [(x["kind"], x["role"], x["role_profile"]) for x in c] == [("lesson", "critic", "mycritic")]
    r = lessons.scan(P, 24, draft_it=True, now=NOW)
    out = lessons.accept(r["queued"][0]["id"])
    assert out["file"] == str(skill_file(env, "mycritic"))
    assert not skill_file(env, "myplanner").is_file()


# ---------------------------------------------------------------------------------- existing kinds stay builder --
def test_existing_failure_kinds_stay_builder(env, monkeypatch):
    from plangraph import lessons
    con = sqlite3.connect(env.db)
    rid_run = con.execute(
        "insert into task_runs(task_id,profile,status,started_at,ended_at,outcome) values (?,?,?,?,?,?)",
        ("t_api", "builder", "changes_requested", NOW - 500, NOW - 400, "changes_requested")).lastrowid
    con.execute("insert into task_events(task_id,run_id,kind,payload,created_at) values (?,?,?,?,?)",
                ("t_api", rid_run, "changes_requested", json.dumps({"reason": "tests missing for the empty case"}),
                 NOW - 100))
    con.execute("insert into task_events(task_id,run_id,kind,payload,created_at) values (?,?,?,?,?)",
                ("t_ui", None, "blocked", json.dumps({"kind": "needs_input", "reason": "node has no code:: line"}),
                 NOW - 90))
    con.commit()
    con.close()
    jev(env, "verify.result", "api", "t_api", ok=False, summary="1 failed",
        criteria=[{"kind": "run", "source_line": "run: pytest tests/test_api.py", "ok": False,
                   "out_tail": "FAILED test_api.py::test_empty - KeyError"}], scope_violations=[])
    c = lessons.candidates(P, 24, now=NOW)
    assert sorted(x["kind"] for x in c) == ["blocked", "changes_requested", "verification_red"]
    assert all(x["role"] == "builder" and x["role_profile"] == "" for x in c)
    # and their accept goes to the builder's default target, exactly as today
    r = lessons.scan(P, 24, draft_it=True, now=NOW, ask=cite_model())
    assert len(r["queued"]) == 3
    for e in r["queued"]:
        assert lessons.accept(e["id"])["file"] == str(skill_file(env, "builder"))
    assert len([l for l in skill_file(env, "builder").read_text().splitlines() if l.startswith("- ")]) == 3


def test_old_queue_entries_default_to_builder(env):
    """An entry written before roles existed has no `role` field: it stays a builder lesson."""
    from plangraph import lessons
    qf = env.tmp / "journal" / "lessons" / f"{env.svc._safe_rel(P) and __import__('plangraph.model', fromlist=['slugify']).slugify(P)}.jsonl"
    qf.parent.mkdir(parents=True, exist_ok=True)
    qf.write_text(json.dumps({"id": "l-old1", "status": "proposed", "plan": P, "node": "api", "card": "t_api",
                              "kind": "changes_requested", "evidence": "e", "lesson": "An old lesson.", "cited": "e",
                              "profile": "p", "reason": "", "created": NOW - 10}) + "\n")
    out = lessons.accept("l-old1")
    assert out["role"] == "builder" and out["file"] == str(skill_file(env, "builder"))


# ------------------------------------------------------------------------------------------- the owner's day --
def test_seat_accepts_each_role_once(env):
    """One scan, four kinds of lesson from four roles; the owner accepts each one and each lands in its own
    role's skill file (docs/roles.md)."""
    from plangraph import lessons
    jev(env, "card.dispatched", "ui", "t_ui", ts=NOW - 1000)
    write_proposal(env, "p1", "accepted", NOW - 200, "the spec never says which tests prove the empty case", [])
    comment_by(env, "t_ui", "lightrv", "finding: lesson: A card with no code:: line is a scope question, not a build.")
    comment_by(env, "t_ui", "myplanner", "finding: lesson: Every code:: line must name a test that runs it.")
    con = sqlite3.connect(env.db)
    con.execute("insert into task_events(task_id,run_id,kind,payload,created_at) values (?,?,?,?,?)",
                ("t_api", None, "blocked", json.dumps({"kind": "needs_input", "reason": "node has no code:: line"}),
                 NOW - 90))
    con.commit()
    con.close()
    r = lessons.scan(P, 24, draft_it=True, now=NOW, ask=cite_model())
    roles = sorted((e["kind"], e["role"]) for e in r["queued"])
    assert roles == [("blocked", "builder"), ("critic_finding", "spec-writer"), ("lesson", "reviewer"),
                     ("post_dispatch_fault", "spec-writer")]
    for e in r["queued"]:
        lessons.accept(e["id"])
    builder = skill_file(env, "builder").read_text()
    light = skill_file(env, "lightrv").read_text()
    planner = skill_file(env, "myplanner").read_text()
    assert "no code:: line" in builder
    assert "scope question, not a build" in light
    # the planner's skill holds both spec-writer lessons: the accepted critic finding and the post-dispatch fault
    assert "Do the thing the evidence says is missing." in planner and "name a test that runs it" in planner
    assert not skill_file(env, "mycritic").is_file() and not skill_file(env, "heavyrv").is_file()
    q = {e["id"]: e for e in lessons.read_queue(P)}
    assert {e["status"] for e in q.values()} == {"accepted"}
    assert {e["role"] for e in q.values()} == {"builder", "reviewer", "spec-writer"}


# -------------------------------------------------------------------------------------------------- rendering --
def test_render_shows_the_role(env):
    from plangraph import lessons
    comment_by(env, "t_ui", "lightrv", "finding: lesson: A T1 card goes to the heavy reviewer, never down.")
    jev(env, "card.dispatched", "ui", "t_ui", ts=NOW - 1000)
    comment_by(env, "t_ui", "myplanner", "finding: lesson: Every code:: line must name a test that runs it.")
    con = sqlite3.connect(env.db)
    con.execute("insert into task_events(task_id,run_id,kind,payload,created_at) values (?,?,?,?,?)",
                ("t_api", None, "blocked", json.dumps({"kind": "needs_input", "reason": "node has no code:: line"}),
                 NOW - 90))
    con.commit()
    con.close()
    text = lessons.render_scan(lessons.scan(P, 24, now=NOW), draft_it=False)
    assert "[reviewer]" in text and "[spec-writer]" in text       # the non-builder roles are visible
    assert "blocked" in text                                       # the builder's failures carry no role tag
    queue_entry(env, "l-tag1", "reviewer", "lightrv")
    assert "(reviewer/lightrv)" in lessons.render_list(lessons.read_queue(P))
    queue_entry(env, "l-tag2", "builder")
    line = [l for l in lessons.render_list(lessons.read_queue(P)).splitlines() if l.startswith("l-tag2 ")][0]
    assert "(" not in line                                         # a builder entry shows no role tag
