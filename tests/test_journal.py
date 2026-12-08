"""Journal: durable JSONL history of written applies (plan journal node)."""
import json
import shutil
from pathlib import Path

import pytest

FIX = Path(__file__).parent / "fixtures" / "vault"
P = "Projects/Demo/Plan.md"


@pytest.fixture()
def env(tmp_path, monkeypatch):
    d = tmp_path / "vault"
    shutil.copytree(FIX, d)
    jd = tmp_path / "journal"
    monkeypatch.setenv("PLANGRAPH_JOURNAL_DIR", str(jd))
    from plangraph import journal, service
    monkeypatch.setattr(service, "VAULT", d)
    journal.last_error = None
    return service, journal, jd


def test_write_appends_one_entry_with_actor_ops_and_statuses(env):
    svc, journal, jd = env
    v = svc.view(P)
    r = svc.apply(P, [{"op": "status", "node": "api", "value": "active"}],
                  base=v["base"], actor="worker-mcp")
    assert r["written"] == [P]
    f = journal.plan_file(P)
    assert f.parent == jd
    lines = f.read_text(encoding="utf-8").strip().splitlines()
    assert len(lines) == 1
    e = json.loads(lines[0])
    assert e["plan"] == P
    assert e["actor"] == "worker-mcp"
    assert e["ops"] == [{"op": "status", "node": "api", "value": "active"}]
    assert e["time"] and e["ts"] > 0
    st = {s["node"]: (s["from"], s["to"]) for s in e["statuses"]}
    assert st["api"] == ("ready", "active")  # before/after effective status of the touched node
    eff = e["effects"]
    assert {"id": "api", "from": "ready", "to": "active"} in eff["status_changed"]  # build's rollup changes too
    assert "cleared_checks" in eff and "waves" in eff


def test_each_write_appends_another_line(env):
    svc, journal, jd = env
    v = svc.view(P)
    svc.apply(P, [{"op": "status", "node": "api", "value": "active"}], base=v["base"])
    v2 = svc.view(P)
    svc.apply(P, [{"op": "status", "node": "api", "value": "done"}], base=v2["base"], actor="web")
    lines = journal.plan_file(P).read_text(encoding="utf-8").strip().splitlines()
    assert len(lines) == 2
    assert [json.loads(x)["actor"] for x in lines] == ["cli", "web"]  # default actor is cli


def test_dry_run_journals_nothing(env):
    svc, journal, jd = env
    v = svc.view(P)
    r = svc.apply(P, [{"op": "status", "node": "api", "value": "done"}], base=v["base"], dry_run=True)
    assert r["dry_run"] is True
    assert not journal.plan_file(P).exists()


def test_journal_failure_never_blocks_the_plan_write(env, tmp_path):
    svc, journal, jd = env
    blocked = tmp_path / "blocked"
    blocked.write_text("I am a file, not a directory")
    import os
    os.environ["PLANGRAPH_JOURNAL_DIR"] = str(blocked)
    try:
        v = svc.view(P)
        r = svc.apply(P, [{"op": "status", "node": "api", "value": "active"}], base=v["base"])
        assert r["written"] == [P]  # the plan write succeeded anyway
        assert journal.last_error  # and the failure is visible, not silent
        assert (svc.VAULT / P).read_text().count("status:: active") == 1
    finally:
        os.environ.pop("PLANGRAPH_JOURNAL_DIR", None)


# ---------------------------------------------------------------- envelope / events --
import sqlite3  # noqa: E402

REQUIRED = {"v", "kind", "ts", "time", "plan", "actor"}


def _fake_kanban(home: Path, cards: dict):
    """cards: id -> dict(status, started_at, ended_at, outcome). Minimal read-only-compatible schema."""
    home.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(home / "kanban.db")
    con.execute("create table tasks (id text, title text, status text, assignee text, branch_name text,"
                " completed_at int, started_at int, result text)")
    con.execute("create table task_runs (id integer primary key autoincrement, task_id text, status text,"
                " outcome text, summary text, ended_at int, started_at int)")
    for cid, c in cards.items():
        con.execute("insert into tasks values (?,?,?,?,?,?,?,?)",
                    (cid, "t", c["status"], "builder", None, c.get("ended_at"), c["started_at"], ""))
        con.execute("insert into task_runs (task_id,status,outcome,summary,ended_at,started_at) values (?,?,?,?,?,?)",
                    (cid, c["status"], c.get("outcome"), "", c.get("ended_at"), c["started_at"]))
    con.commit()
    con.close()


def test_every_helper_writes_the_one_envelope(env):
    svc, journal, jd = env
    journal.card_dispatched(P, "api", "t_1", pack_hash="abc", head="deadbee", profile="builder", model="m")
    journal.run_finished(P, "api", "t_1", "completed", 100, 160)
    journal.verify_result(P, "api", True, criteria=[{"kind": "run", "cmd": "pytest", "exit": 0, "dur": 1.5}])
    journal.review_verdict(P, "api", "approve", reviewer="reviewer", model="opus")
    journal.owner_action(P, "api", "accept", latency_s=42.04)
    journal.wave_integrated(P, 1, ["api", "ui"], True, results=[{"cmd": "pytest", "exit": 0}])
    es = journal.read_entries(P)
    assert [e["kind"] for e in es] == ["card.dispatched", "run.finished", "verify.result", "review.verdict",
                                       "owner.action", "wave.integrated"]
    for e in es:
        assert REQUIRED <= set(e) and e["v"] == 2 and e["plan"] == P and e["ts"] > 0
        if e["kind"] != "wave.integrated":
            assert e["node"] == "api"
    assert "node" not in es[-1] and es[-1]["nodes"] == ["api", "ui"] and es[-1]["culprit"] is None
    assert es[4]["latency_s"] == 42.0
    assert es[2]["ok"] is True and es[2]["scope_violations"] == [] and es[2]["holdout_ok"] is None
    with pytest.raises(ValueError):
        journal.owner_action(P, "api", "maybe")
    with pytest.raises(ValueError):
        journal.review_verdict(P, "api", "meh")


def test_envelope_keys_cannot_be_clobbered_by_fields(env):
    svc, journal, jd = env
    e = journal.emit("verify.result", P, "x", "api", v=9, time="never", ok=True)
    assert e["kind"] == "verify.result" and e["v"] == 2 and e["time"] != "never" and e["ok"] is True


def test_plan_apply_entries_use_the_envelope_and_old_ones_read_as_plan_apply(env):
    svc, journal, jd = env
    svc.apply(P, [{"op": "status", "node": "api", "value": "active"}], base=svc.view(P)["base"], actor="a")
    journal.append({"ts": 5.0, "time": "old", "plan": P, "actor": "old", "ops": [], "statuses": []})  # pre-envelope
    journal.card_dispatched(P, "api", "t_1")
    new, old, ev = journal.read_entries(P)
    assert new["kind"] == "plan.apply" and new["v"] == 2 and new["ops"]
    assert "kind" not in old and journal.kind_of(old) == "plan.apply"
    assert [journal.kind_of(e) for e in journal.read_entries(P, kinds=["plan.apply"])] == ["plan.apply"] * 2
    assert journal.read_entries(P, kinds=["card.dispatched"]) == [ev]


def test_emit_never_raises(env, monkeypatch):
    svc, journal, jd = env
    monkeypatch.setattr(journal, "append", lambda e: (_ for _ in ()).throw(OSError("disk full")))
    assert journal.card_dispatched(P, "api", "t_1") is None
    assert "disk full" in journal.last_error


def test_record_finished_runs_is_idempotent_and_only_journals_finished(env, tmp_path, monkeypatch):
    svc, journal, jd = env
    from plangraph import overlays
    home = tmp_path / "hermes"
    _fake_kanban(home, {"t_done": {"status": "done", "started_at": 1000, "ended_at": 1300, "outcome": "completed"},
                        "t_run": {"status": "running", "started_at": 2000}})
    monkeypatch.setattr(overlays, "HERMES", home)
    cards = {"api": "t_done", "ui": "t_run", "design": "t_missing"}
    first = journal.record_finished_runs(P, cards)
    assert [(e["node"], e["card"], e["outcome"], e["started_at"], e["ended_at"]) for e in first] == \
        [("api", "t_done", "completed", 1000, 1300)]
    assert journal.record_finished_runs(P, cards) == []
    assert len(journal.read_entries(P, kinds=["run.finished"])) == 1
    # a later run on the same card (rework) is a new event
    con = sqlite3.connect(home / "kanban.db")
    con.execute("insert into task_runs (task_id,status,outcome,summary,ended_at,started_at)"
                " values ('t_done','done','completed','',2500,2000)")
    con.commit()
    con.close()
    assert len(journal.record_finished_runs(P, cards)) == 1
    assert journal.last_run_end(P, "api") == 2500


def test_accept_journals_owner_action_with_review_latency(env, tmp_path, monkeypatch):
    svc, journal, jd = env
    import time
    from plangraph import overlays
    home = tmp_path / "hermes"
    ended = int(time.time()) - 600
    _fake_kanban(home, {"t_abc": {"status": "done", "started_at": ended - 300, "ended_at": ended,
                                  "outcome": "completed"}})
    monkeypatch.setattr(overlays, "HERMES", home)
    svc.apply(P, [{"op": "set", "node": "api", "field": "card", "value": "t_abc"}], base=svc.view(P)["base"])
    svc.accept(P, "api", actor="owner")
    fin = journal.read_entries(P, kinds=["run.finished"])
    own = journal.read_entries(P, kinds=["owner.action"])
    assert len(fin) == 1 and fin[0]["ended_at"] == ended
    assert len(own) == 1 and own[0]["action"] == "accept" and own[0]["actor"] == "owner" and own[0]["node"] == "api"
    assert 595 <= own[0]["latency_s"] <= 700


def test_accept_without_a_card_still_journals_owner_action(env):
    svc, journal, jd = env
    svc.accept(P, "api")
    own = journal.read_entries(P, kinds=["owner.action"])
    assert len(own) == 1 and own[0]["latency_s"] is None


def test_dispatch_journals_card_dispatched_per_created_card(tmp_path, monkeypatch):
    import json as _json
    home = tmp_path / "hermes"
    (home / "profiles" / "reviewer").mkdir(parents=True)
    (home / "profiles" / "reviewer" / "config.yaml").write_text(
        'model: {default: "big-model", provider: cloud}\nfallback_providers: []\n')
    (home / "kanban" / "boards" / "plans").mkdir(parents=True)
    v = tmp_path / "vault"
    shutil.copytree(FIX, v)
    monkeypatch.setenv("PLANGRAPH_JOURNAL_DIR", str(tmp_path / "journal"))
    from plangraph import dispatch, journal, overlays, registry, service
    monkeypatch.setattr(registry, "HERMES", home)
    monkeypatch.setattr(overlays, "HERMES", home)
    monkeypatch.setattr(service, "VAULT", v)
    calls = []

    def fake(*args, timeout=60, input=None):
        calls.append(args)
        return type("R", (), {"returncode": 0, "stdout": _json.dumps({"id": f"t_{len(calls):08x}"}), "stderr": ""})()

    monkeypatch.setattr(dispatch, "_hermes", fake)
    dry = dispatch.dispatch(P, "plans", "reviewer", nodes=["api"], model="big-model", dry_run=True)
    assert not dry["errors"] and journal.read_entries(P) == []  # a preview journals nothing
    r = dispatch.dispatch(P, "plans", "reviewer", nodes=["api", "shared-model"], model="big-model", dry_run=False)
    assert len(r["created"]) == 2
    ev = journal.read_entries(P, kinds=["card.dispatched"])
    assert {e["node"]: e["card"] for e in ev} == {c["node"]: c["card"] for c in r["created"]}
    for e in ev:
        assert REQUIRED <= set(e) and len(e["pack_hash"]) == 16
        assert e["profile"] == "reviewer" and e["model"] == "big-model" and e["board"] == "plans"
        assert "head" in e and "graph_rev" in e and "baseline" in e
    assert ev[0]["pack_hash"] != ev[1]["pack_hash"]
