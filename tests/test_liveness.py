"""The factory must show it is alive: the runner journals `factory.heartbeat` per tick and `factory.error` when one
raises; `needs.liveness()` / `GET /api/liveness` turn those into 'last checked N ago' plus the one problem that says
what happened, whether it waits on you, and the one thing to press. Silence must never read as calm."""
import time

import pytest
from fastapi.testclient import TestClient

from plangraph import api, factory, journal, needs, runner, service


@pytest.fixture
def env(tmp_path, monkeypatch):
    vault = tmp_path / "vault"
    (vault / "P").mkdir(parents=True)
    monkeypatch.setattr(service, "VAULT", vault)
    monkeypatch.setenv("PLANGRAPH_JOURNAL_DIR", str(tmp_path / "journal"))
    monkeypatch.setattr(factory, "_tick", lambda rel: {"mode": "auto", "paused": False, "actions": []})

    class E:
        pass
    e = E()

    def plan(name="graph", autonomy="auto", extra=""):
        rel = f"P/{name}.md"
        (vault / rel).write_text(f"---\ntype: plan\nautonomy: {autonomy}\n{extra}---\n# T\n\n## Task\nid:: t\n")
        return rel
    e.plan = plan
    return e


@pytest.fixture()
def local():
    return TestClient(api.app, client=("127.0.0.1", 50000))


def beat(rel, ago=0, every=None):
    extra = {} if every is None else {"every": every}
    journal.append(journal.envelope("factory.heartbeat", rel, "runner", ts=time.time() - ago, took_ms=5, **extra))


def error(rel, msg="RuntimeError: kanban went away", ago=0):
    journal.append(journal.envelope("factory.error", rel, "runner", ts=time.time() - ago, error=msg))


def test_a_runner_tick_that_finishes_leaves_a_beat_liveness_calls_ok(env):
    rel = env.plan()
    runner.run_pass(every=20)
    live = needs.liveness(rel)
    assert live["state"] == "ok" and live["mode"] == "auto" and live["problem"] is None
    assert live["age_s"] < 5 and live["checked_ts"] and live["heartbeat"]["every"] == 20 and live["error"] is None


def test_liveness_goes_stale_after_three_missed_intervals(env):
    rel = env.plan()
    beat(rel, ago=30, every=20)
    assert needs.liveness(rel)["state"] == "ok"             # the 60 s floor: not yet
    rel2 = env.plan("old")
    beat(rel2, ago=3600, every=20)
    live = needs.liveness(rel2)
    assert live["state"] == "stale" and live["age_s"] > 3000
    p = live["problem"]
    assert p["what"] == "Nothing has looked at this plan for 1 hour."
    assert p["waits"].startswith("Nobody is waiting on you") and p["press"] == "Check now"


def test_a_plan_nothing_has_checked_is_a_problem(env):
    rel = env.plan()
    live = needs.liveness(rel)
    assert live["state"] == "never" and live["age_s"] is None and live["checked_ts"] is None
    assert "Nothing has looked at this plan yet" in live["problem"]["what"]


def test_the_last_failure_is_shown_until_a_later_beat_clears_it(env, monkeypatch):
    rel = env.plan()

    def boom(_rel):
        raise RuntimeError("kanban went away")
    monkeypatch.setattr(factory, "_tick", boom)
    runner.run_pass()                                        # the runner journals factory.error and moves on
    live = needs.liveness(rel)
    assert live["state"] == "erroring" and "kanban went away" in live["error"]["error"]
    p = live["problem"]
    assert p["what"].startswith("The last check failed") and "kanban went away" in p["what"]
    assert p["press"] == "Check now"
    time.sleep(0.01)
    beat(rel)
    live = needs.liveness(rel)
    assert live["state"] == "ok" and live["problem"] is None and live["error"]      # kept for the record


def test_paused_and_off_are_quiet_on_purpose(env):
    rel = env.plan()
    beat(rel, ago=86400)
    factory.set_paused(rel, True)
    assert needs.liveness(rel)["state"] == "paused" and needs.liveness(rel)["problem"] is None
    off = env.plan("off", autonomy="off")
    live = needs.liveness(off)
    assert live["state"] == "off" and live["problem"] is None


def test_a_lane_plan_is_ticked_whatever_its_autonomy_so_off_does_not_excuse_it(env):
    rel = env.plan("lane", autonomy="off", extra="flow: lane\n")
    assert needs.liveness(rel)["state"] == "never"


def test_the_api_serves_the_same_facts(env, local):
    rel = env.plan()
    beat(rel, ago=3600)
    got = local.get("/api/liveness", params={"path": rel}).json()
    assert got["state"] == "stale" and got["problem"]["press"] == "Check now"
    beat(rel)
    got = local.get("/api/liveness", params={"path": rel}).json()
    assert got["state"] == "ok" and got["problem"] is None and got["age_s"] >= 0


def test_the_api_404s_an_unknown_plan(env, local):
    assert local.get("/api/liveness", params={"path": "P/nope.md"}).status_code in (404, 400)
