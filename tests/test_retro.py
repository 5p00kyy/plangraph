"""Retro report over a synthetic journal (retro node)."""
import shutil
from pathlib import Path

import pytest

FIX = Path(__file__).parent / "fixtures" / "vault"
P = "Projects/Demo/Plan.md"
T0 = 1_800_000_000.0


@pytest.fixture()
def env(tmp_path, monkeypatch):
    d = tmp_path / "vault"
    shutil.copytree(FIX, d)
    jd = tmp_path / "journal"
    monkeypatch.setenv("PLANGRAPH_JOURNAL_DIR", str(jd))
    from plangraph import journal, service
    monkeypatch.setattr(service, "VAULT", d)
    return service, journal


def _entry(ts, statuses, ops=None, effects=None):
    return {"ts": ts, "time": "synthetic", "plan": P, "actor": "test",
            "ops": ops or [], "statuses": statuses, "effects": effects or {}}


def _synthetic_journal(journal):
    journal.append(_entry(T0, [
        {"node": "api", "from": "ready", "to": "active"},
        {"node": "shared-model", "from": "ready", "to": "active"},
    ], effects={"new_checks": ["oversized:api", "no-acceptance:ui"]}))
    # a split under api (one add op on parent api)
    journal.append(_entry(T0 + 10, [], ops=[{"op": "add", "parent": "api", "title": "Sub part"}]))
    journal.append(_entry(T0 + 600, [
        {"node": "shared-model", "from": "active", "to": "done"},
    ]))
    journal.append(_entry(T0 + 3600, [
        {"node": "api", "from": "active", "to": "done"},
    ], effects={"cleared_checks": ["oversized:api"]}))


def test_retro_per_finished_leaf(env):
    svc, journal = env
    _synthetic_journal(journal)
    from plangraph import retro
    d = retro.analyse(P)
    rows = {r["id"]: r for r in d["leaves"]}
    assert rows["api"]["elapsed_s"] == 3600
    assert rows["api"]["size"] == "M"
    assert rows["api"]["splits"] == 1
    assert rows["api"]["checks_fired"] == ["oversized"]
    assert rows["api"]["checks_cleared"] == ["oversized"]
    assert rows["shared-model"]["elapsed_s"] == 600
    assert rows["shared-model"]["size"] == "S"
    assert rows["shared-model"]["checks_fired"] == []
    # done leaf with no journal record still shows up, without an elapsed time
    assert rows["design"]["elapsed_s"] is None
    # open leaves with no history are not reported as finished
    assert "ui" not in rows and "launch" not in rows


def test_retro_size_calibration(env):
    svc, journal = env
    _synthetic_journal(journal)
    from plangraph import retro
    cal = retro.analyse(P)["calibration"]
    assert cal["M"]["median_s"] == 3600 and cal["M"]["n"] == 1
    assert cal["S"]["median_s"] == 600 and cal["S"]["n"] == 1


def test_retro_predicted_clashes_vs_actual_concurrency(env):
    svc, journal = env
    _synthetic_journal(journal)
    from plangraph import retro
    d = retro.analyse(P)
    pairs = {frozenset((c["a"], c["b"])) for c in d["predicted_clashes"]}
    assert frozenset(("api", "shared-model")) in pairs  # both anchor src/api.py, unordered
    ran = {frozenset((c["a"], c["b"])) for c in d["concurrent_pairs"]}
    assert frozenset(("api", "shared-model")) in ran  # their active windows overlapped
    assert len(d["predicted_and_concurrent"]) == 1


def test_retro_report_text(env, capsys):
    svc, journal = env
    _synthetic_journal(journal)
    from plangraph import cli, mcp_server, retro
    text = retro.report(P)
    assert "Retro: Demo plan" in text
    assert "1h 0m" in text and "10m" in text
    assert "Predicted hard clashes: 1" in text
    assert "Clash predictions that matched reality: 1/1" in text
    # MCP tool exposes the same text
    assert mcp_server.plan_retro(P) == text
    # CLI prints it
    assert cli.main(["retro", P]) == 0
    assert "Retro: Demo plan" in capsys.readouterr().out


def test_retro_empty_journal(env):
    svc, journal = env
    from plangraph import retro
    d = retro.analyse(P)
    assert d["entries"] == 0
    assert all(r["elapsed_s"] is None for r in d["leaves"])
    assert d["calibration"] == {}
    assert d["concurrent_pairs"] == []
    assert "none finished yet" in retro.report(P) or "no journal record" in retro.report(P)


# ---------------------------------------------------------------- worker time vs review wait --
def _ev(journal, kind, ts, node, **f):
    journal.append(journal.envelope(kind, P, "test", node, ts=ts, **f))


def _events_journal(journal):
    """api: worker ran 0:10 -> 0:40 (30m), owner accepted at 3:00 (review wait 2h20).
    shared-model: worker 0:00 -> 0:10, accepted at 0:12 (2m wait). No old-style 'done' skew."""
    journal.append(_entry(T0, [{"node": "api", "from": "ready", "to": "active"},
                               {"node": "shared-model", "from": "ready", "to": "active"}]))
    _ev(journal, "run.finished", T0 + 600, "shared-model", card="t_s", outcome="completed",
        started_at=T0, ended_at=T0 + 600)
    _ev(journal, "owner.action", T0 + 720, "shared-model", action="accept", latency_s=120)
    journal.append(_entry(T0 + 720, [{"node": "shared-model", "from": "active", "to": "done"}]))
    _ev(journal, "run.finished", T0 + 2400, "api", card="t_a", outcome="completed",
        started_at=T0 + 600, ended_at=T0 + 2400)
    _ev(journal, "owner.action", T0 + 10800, "api", action="accept", latency_s=8400)
    journal.append(_entry(T0 + 10800, [{"node": "api", "from": "active", "to": "done"}]))


def test_retro_separates_worker_time_from_review_wait(env):
    svc, journal = env
    _events_journal(journal)
    from plangraph import retro
    d = retro.analyse(P)
    rows = {r["id"]: r for r in d["leaves"]}
    assert rows["api"]["elapsed_s"] == 10800            # active -> done, unchanged
    assert rows["api"]["worker_s"] == 1800
    assert rows["api"]["review_wait_s"] == 8400
    assert rows["shared-model"]["worker_s"] == 600 and rows["shared-model"]["review_wait_s"] == 120
    # calibration now uses worker time, not the review-inflated window
    assert d["calibration"]["M"]["median_s"] == 1800
    assert d["calibration"]["S"]["median_s"] == 600
    text = retro.report(P)
    assert "worker 30m" in text and "review wait 2h 20m" in text


def test_retro_concurrency_ignores_review_wait(env):
    svc, journal = env
    _events_journal(journal)
    from plangraph import retro
    # the plain windows overlap (api active 0 -> 3h); the real runs do not (api ran 10m -> 40m, other 0 -> 10m)
    assert retro.analyse(P)["concurrent_pairs"] == []


def test_retro_review_wait_falls_back_to_decision_time_without_latency(env):
    svc, journal = env
    journal.append(_entry(T0, [{"node": "api", "from": "ready", "to": "active"}]))
    _ev(journal, "run.finished", T0 + 100, "api", card="t_a", outcome="completed", started_at=T0, ended_at=T0 + 100)
    _ev(journal, "owner.action", T0 + 400, "api", action="accept", latency_s=None)
    journal.append(_entry(T0 + 400, [{"node": "api", "from": "active", "to": "done"}]))
    from plangraph import retro
    row = {r["id"]: r for r in retro.analyse(P)["leaves"]}["api"]
    assert row["worker_s"] == 100 and row["review_wait_s"] == 300


def test_retro_old_journal_unchanged_by_the_new_fields(env):
    svc, journal = env
    _synthetic_journal(journal)  # legacy entries without kind/v
    from plangraph import retro
    d = retro.analyse(P)
    rows = {r["id"]: r for r in d["leaves"]}
    assert rows["api"]["elapsed_s"] == 3600 and rows["api"]["worker_s"] is None and rows["api"]["review_wait_s"] is None
    assert d["calibration"]["M"]["median_s"] == 3600
    assert "worker" not in retro.report(P).split("Size calibration")[0].split("Leaves")[-1]


def test_retro_ignores_unknown_kinds_and_mixes_old_and_new(env):
    svc, journal = env
    _synthetic_journal(journal)
    _ev(journal, "trust.changed", T0 + 5, None, key="k", **{"from": 0, "to": 1})
    _ev(journal, "card.dispatched", T0 + 6, "api", card="t_a")
    from plangraph import retro
    d = retro.analyse(P)
    assert {r["id"]: r["elapsed_s"] for r in d["leaves"]}["api"] == 3600
    assert len(d["concurrent_pairs"]) == 1


# ---------------------------------------------------------------------- ledger --
import json  # noqa: E402
import sqlite3  # noqa: E402


def _fake_kanban(home: Path, cards: dict):
    """cards: id -> dict(status=..., result=..., runs=[(outcome, started_at, ended_at), ...]).
    Minimal read-only-compatible schema (same shape as test_journal.py's fake)."""
    home.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(home / "kanban.db")
    con.execute("create table tasks (id text, title text, status text, assignee text, branch_name text,"
                " completed_at int, started_at int, result text)")
    con.execute("create table task_runs (id integer primary key autoincrement, task_id text, status text,"
                " outcome text, summary text, ended_at int, started_at int)")
    for cid, c in cards.items():
        con.execute("insert into tasks values (?,?,?,?,?,?,?,?)",
                    (cid, "t", c.get("status", "done"), "worker", None, None, None, c.get("result", "")))
        for outcome, s_, e_ in c.get("runs", []):
            con.execute("insert into task_runs (task_id,status,outcome,summary,ended_at,started_at)"
                        " values (?,?,?,?,?,?)", (cid, "done", outcome, "", e_, s_))
    con.commit()
    con.close()


def _ledger_journal(journal):
    """api: 2 build rounds (auto-retry after a changes verdict), review t_r1 rate-limited 10m
    then ok, lands; its build result mentions two .png shots.
    shared-model: one review verdict, owner send-back, second round finished (journal run rows only).
    ui: checks go red, policy stops it. design/launch have no loop events."""
    _ev(journal, "card.dispatched", T0, "api", card="t_b1", skills=["plangraph-look"])
    _ev(journal, "run.finished", T0 + 1860, "api", card="t_b1", outcome="completed",
        started_at=T0 + 60, ended_at=T0 + 1860)
    _ev(journal, "verify.result", T0 + 1900, "api", ok=True, card="t_b1")
    _ev(journal, "card.dispatched", T0 + 2100, "api", card="t_r1", role="review", reviews_card="t_b1", round=1)
    _ev(journal, "run.finished", T0 + 2750, "api", card="t_r1", outcome="rate_limited",
        started_at=T0 + 2150, ended_at=T0 + 2750)
    _ev(journal, "review.verdict", T0 + 3300, "api", verdict="changes", card="t_r1", builds_card="t_b1")
    _ev(journal, "decision.made", T0 + 3400, "api", action="rework", tier="T2", card="t_b1", review_card="t_r1")
    _ev(journal, "factory.rework", T0 + 3500, "api", old_card="t_b1", card="t_b2", reason_by="checks", round=2)
    _ev(journal, "card.dispatched", T0 + 3600, "api", card="t_b2", round=2, skills=["plangraph-look"])
    _ev(journal, "run.finished", T0 + 4230, "api", card="t_b2", outcome="completed",
        started_at=T0 + 3630, ended_at=T0 + 4230)
    _ev(journal, "card.dispatched", T0 + 4500, "api", card="t_r2", role="review", reviews_card="t_b2", round=2)
    _ev(journal, "review.verdict", T0 + 5000, "api", verdict="approve", card="t_r2", builds_card="t_b2")
    _ev(journal, "decision.made", T0 + 5100, "api", action="land", tier="T1", card="t_b2", review_card="t_r2")
    _ev(journal, "factory.landed", T0 + 5200, "api", card="t_b2", commit="abc1234", tier="T1")
    _ev(journal, "lesson.proposed", T0 + 5210, "api", lesson="cover the parser first", card="t_r2")
    # shared-model: no review card dispatched, only its verdict is journaled
    _ev(journal, "card.dispatched", T0, "shared-model", card="t_s1")
    _ev(journal, "run.finished", T0 + 630, "shared-model", card="t_s1", outcome="completed",
        started_at=T0 + 30, ended_at=T0 + 630)
    _ev(journal, "review.verdict", T0 + 900, "shared-model", verdict="changes", card="t_sr1", builds_card="t_s1")
    _ev(journal, "factory.rework", T0 + 1200, "shared-model", old_card="t_s1", card="t_s2", reason_by="owner", round=2)
    _ev(journal, "card.dispatched", T0 + 1300, "shared-model", card="t_s2", round=2)
    _ev(journal, "run.finished", T0 + 1900, "shared-model", card="t_s2", outcome="completed",
        started_at=T0 + 1330, ended_at=T0 + 1900)
    # ui: dispatched, checks red, stopped by policy (no run rows anywhere: window fallback)
    _ev(journal, "card.dispatched", T0, "ui", card="t_u1")
    _ev(journal, "verify.result", T0 + 1500, "ui", ok=False, card="t_u1")
    _ev(journal, "decision.made", T0 + 1510, "ui", action="stop", tier="T3", card="t_u1")


def _ledger_env(env, tmp_path, monkeypatch, kanban=True):
    svc, journal = env
    _ledger_journal(journal)
    from plangraph import overlays
    home = tmp_path / "hermes"
    if kanban:
        _fake_kanban(home, {
            "t_b1": {"runs": [("completed", T0 + 60, T0 + 1860)]},
            "t_r1": {"runs": [("rate_limited", T0 + 2150, T0 + 2750), ("completed", T0 + 2750, T0 + 3200)]},
            "t_b2": {"runs": [("completed", T0 + 3630, T0 + 4230)]},
            "t_r2": {"runs": [("completed", T0 + 4530, T0 + 4900)]},
            "t_s1": {"runs": [("completed", T0 + 30, T0 + 630)]},
            "t_s2": {"runs": [("completed", T0 + 1330, T0 + 1900)]},
            # the build card's result text mentions two screenshots
        })
        con = sqlite3.connect(home / "kanban.db")
        con.execute("update tasks set result=? where id='t_b2'",
                    ("done: see shots/home.png and shots/detail.png",))
        con.commit()
        con.close()
    monkeypatch.setattr(overlays, "HERMES", home)  # home without kanban.db -> no boards, no crash


LEDGER_ROWS = {"api": dict(builder_rounds=2, builder_s=2400, review_calls=2, rate_limit_runs=1,
                           rate_limit_s=600, owner_rounds=0, auto_retries=1, state="landed"),
               "shared-model": dict(builder_rounds=2, builder_s=1170, review_calls=1,
                                    owner_rounds=1, auto_retries=0, state="in progress"),
               "ui": dict(builder_rounds=1, builder_s=1500, review_calls=0, owner_rounds=0, auto_retries=0,
                          state="stopped")}


def test_ledger_per_task_from_kanban(env, tmp_path, monkeypatch):
    svc, journal = env
    _ledger_env(env, tmp_path, monkeypatch)
    from plangraph import retro
    rows = {t["id"]: t for t in retro.ledger(P)["tasks"]}
    for nid, want in LEDGER_ROWS.items():
        assert rows[nid]["builder_rounds"] == want["builder_rounds"]
        assert rows[nid]["builder_s"] == want["builder_s"]
        # ui's card has no Kanban run rows: its time comes from the journal window even here
        assert rows[nid]["builder_source"] == ("journal" if nid == "ui" else "kanban")
        assert rows[nid]["review_calls"] == want["review_calls"]
        assert rows[nid]["owner_rounds"] == want["owner_rounds"]
        assert rows[nid]["auto_retries"] == want["auto_retries"] and rows[nid]["state"] == want["state"]
    assert rows["api"]["rate_limit_runs"] == 1 and rows["api"]["rate_limit_s"] == 600  # the review's wait
    assert rows["api"]["screenshots"] == 2 and rows["shared-model"]["screenshots"] == 0
    assert rows["design"]["state"] == "landed" and rows["design"]["builder_s"] is None  # done in the plan
    assert rows["launch"]["state"] == "in progress" and rows["launch"]["builder_rounds"] == 0


def test_ledger_plan_totals(env, tmp_path, monkeypatch):
    svc, journal = env
    _ledger_env(env, tmp_path, monkeypatch)
    from plangraph import retro
    tot = retro.ledger(P)["totals"]
    assert tot["tasks"] == 5  # api, ui, shared-model, design, launch (leaves only)
    assert tot["builder_rounds"] == 5 and tot["builder_s"] == 2400 + 1170 + 1500
    assert tot["review_calls"] == 3 and tot["rate_limit_runs"] == 1 and tot["rate_limit_s"] == 600
    assert tot["owner_rounds"] == 1 and tot["auto_retries"] == 1 and tot["screenshots"] == 2
    assert tot["states"] == {"landed": 2, "stopped": 1, "in progress": 2}


def test_ledger_without_kanban_falls_back_to_journal(env, tmp_path, monkeypatch):
    svc, journal = env
    _ledger_env(env, tmp_path, monkeypatch, kanban=False)  # HERMES points at a folder with no kanban.db
    from plangraph import retro
    rows = {t["id"]: t for t in retro.ledger(P)["tasks"]}
    assert rows["api"]["builder_source"] == "journal"
    for nid, want in LEDGER_ROWS.items():  # same numbers, timed from the journal
        assert rows[nid]["builder_rounds"] == want["builder_rounds"]
        assert rows[nid]["builder_s"] == want["builder_s"]
    assert rows["api"]["rate_limit_runs"] == 1 and rows["api"]["rate_limit_s"] == 600  # run.finished outcome
    assert all(t["screenshots"] == 0 for t in rows.values())  # no card result text readable -> 0, not a crash


def test_ledger_text_and_cli(env, tmp_path, monkeypatch, capsys):
    svc, journal = env
    _ledger_env(env, tmp_path, monkeypatch)
    from plangraph import cli, retro
    text = retro.render_ledger(retro.ledger(P))
    assert text.splitlines()[0] == f"Ledger: Demo plan ({P})"
    assert "API [api]" in text and "2 x 10m" not in text and "1 x 10m" in text
    assert "40m" in text  # api: 30m + 10m of builder time
    assert "TOTAL" in text and "2 landed, 1 stopped, 2 in progress" in text
    assert cli.main(["ledger", P]) == 0
    printed = capsys.readouterr().out
    assert "Ledger: Demo plan" in printed and "TOTAL" in printed
    assert cli.main(["ledger", P, "--json"]) == 0
    d = json.loads(capsys.readouterr().out)
    assert d["totals"] == retro.ledger(P)["totals"]
    assert len(d["tasks"]) == 5
