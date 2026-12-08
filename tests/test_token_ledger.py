"""Token and cost accounting per role (token-ledger node).

The journal carries per-run token numbers (`run_finished` with role/tokens_in/tokens_out/
cache_reads/tool_calls), `record_finished_runs` journals EVERY ended run of a card (not just
the latest), and the retro ledger totals them per role over every run — builds, reviews,
reworks and retries.
"""
import shutil
import sqlite3
from pathlib import Path

import pytest

FIX = Path(__file__).parent / "fixtures" / "vault"
P = "Projects/Demo/Plan.md"
T0 = 1_800_000_000.0


@pytest.fixture()
def env(tmp_path, monkeypatch):
    d = tmp_path / "vault"
    shutil.copytree(FIX, d)
    monkeypatch.setenv("PLANGRAPH_JOURNAL_DIR", str(tmp_path / "journal"))
    from plangraph import journal, service
    monkeypatch.setattr(service, "VAULT", d)
    return service, journal


def _no_kanban(tmp_path, monkeypatch):
    """Point the overlays at a home with no kanban.db: journal entries are the only run source."""
    from plangraph import overlays
    home = tmp_path / "hermes"
    home.mkdir(exist_ok=True)
    monkeypatch.setattr(overlays, "HERMES", home)


def _ev(journal, kind, ts, node, **f):
    journal.append(journal.envelope(kind, P, "test", node, ts=ts, **f))


def _fake_kanban(home: Path, cards: dict):
    """cards: id -> dict(status, started_at, assignee, runs=[(outcome, started_at, ended_at), ...]).
    Minimal read-only-compatible schema (same shape as the fakes in test_journal.py / test_retro.py)."""
    home.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(home / "kanban.db")
    con.execute("create table tasks (id text, title text, status text, assignee text, branch_name text,"
                " completed_at int, started_at int, result text)")
    con.execute("create table task_runs (id integer primary key autoincrement, task_id text, status text,"
                " outcome text, summary text, ended_at int, started_at int)")
    for cid, c in cards.items():
        con.execute("insert into tasks values (?,?,?,?,?,?,?,?)",
                    (cid, "t", c["status"], c.get("assignee", "builder"), None,
                     c.get("completed_at"), c["started_at"], ""))
        for outcome, s_, e_ in c["runs"]:
            con.execute("insert into task_runs (task_id,status,outcome,summary,ended_at,started_at)"
                        " values (?,?,?,?,?,?)", (cid, "done", outcome, "", e_, s_))
    con.commit()
    con.close()


def _fake_kanban_with_profiles(home: Path, cards: dict):
    """Like _fake_kanban, but task_runs carries the real `profile` column (one row per attempt).
    cards: id -> dict(status, started_at, assignee, runs=[(profile, outcome, started_at, ended_at), ...])."""
    home.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(home / "kanban.db")
    con.execute("create table tasks (id text, title text, status text, assignee text, branch_name text,"
                " completed_at int, started_at int, result text)")
    con.execute("create table task_runs (id integer primary key autoincrement, task_id text, profile text,"
                " status text, outcome text, summary text, ended_at int, started_at int, metadata text,"
                " error text)")
    for cid, c in cards.items():
        con.execute("insert into tasks values (?,?,?,?,?,?,?,?)",
                    (cid, "t", c["status"], c.get("assignee", "builder"), None,
                     c.get("completed_at"), c["started_at"], ""))
        for profile, outcome, s_, e_ in c["runs"]:
            con.execute("insert into task_runs (task_id,profile,status,outcome,summary,ended_at,started_at)"
                        " values (?,?,?,?,?,?,?)", (cid, profile, "done", outcome, "", e_, s_))
    con.commit()
    con.close()


# ------------------------------------------------------------------ journal fields --
def test_run_finished_carries_explicit_per_run_fields(env):
    svc, journal = env
    e = journal.run_finished(P, "api", "t_b1", "completed", T0, T0 + 600,
                             role="builder", tokens_in=1000, tokens_out=100,
                             cache_reads=50, tool_calls=5)
    assert (e["role"], e["tokens_in"], e["tokens_out"], e["cache_reads"], e["tool_calls"]) == \
        ("builder", 1000, 100, 50, 5)
    plain = journal.run_finished(P, "api", "t_b2", "completed", T0, T0 + 60)
    assert plain["role"] == "" and plain["tokens_in"] == 0 and plain["tokens_out"] == 0
    assert plain["cache_reads"] == 0 and plain["tool_calls"] == 0


# ---------------------------------------------------------------------- per-role ledger --
def test_per_role_ledger_sums_build_and_rework(env, tmp_path, monkeypatch):
    svc, journal = env
    _no_kanban(tmp_path, monkeypatch)
    # Card t_b1 is built once, rejected and re-builts: two ended runs, different role and tokens.
    _ev(journal, "card.dispatched", T0, "api", card="t_b1")
    journal.run_finished(P, "api", "t_b1", "completed", T0 + 60, T0 + 660,
                         role="builder", tokens_in=1000, tokens_out=100, cache_reads=50, tool_calls=5)
    journal.run_finished(P, "api", "t_b1", "completed", T0 + 1300, T0 + 2500,
                         role="reviewer", tokens_in=2000, tokens_out=300, cache_reads=120, tool_calls=9)
    from plangraph import retro
    d = retro.ledger(P)
    # Per-role totals include BOTH runs, not just the latest one.
    assert set(d["roles"]) == {"builder", "reviewer"}
    assert d["roles"]["builder"] == {"runs": 1, "tokens_in": 1000, "tokens_out": 100, "cache_reads": 50,
                                     "tool_calls": 5, "wall_s": 600.0, "wait_s": 0.0}
    assert d["roles"]["reviewer"] == {"runs": 1, "tokens_in": 2000, "tokens_out": 300, "cache_reads": 120,
                                      "tool_calls": 9, "wall_s": 1200.0, "wait_s": 0.0}
    # Plan totals span every run: 1000 + 2000 in, not just the final run's 2000.
    t = d["totals"]
    assert t["tokens_in"] == 3000 and t["tokens_out"] == 400 and t["tool_calls"] == 14
    assert t["worker_wall_s"] == 1800.0
    # cache_reads stays its own counter and is not folded into tokens_in.
    assert t["cache_reads"] == 170 and t["tokens_in"] == 3000  # not 3000 + 170
    # The per-task builder time counts both runs as well (rework included, not only the final run).
    row = {x["id"]: x for x in d["tasks"] if x["id"] == "api"}["api"]
    assert row["builder_s"] == 1800.0 and row["builder_source"] == "journal"


def test_rate_limit_wait_is_excluded_from_worker_wall(env, tmp_path, monkeypatch):
    svc, journal = env
    _no_kanban(tmp_path, monkeypatch)
    _ev(journal, "card.dispatched", T0, "api", card="t_b1")
    journal.run_finished(P, "api", "t_b1", "rate_limited", T0, T0 + 600, role="builder")
    journal.run_finished(P, "api", "t_b1", "completed", T0 + 600, T0 + 1800, role="builder")
    from plangraph import retro
    r = retro.ledger(P)["roles"]["builder"]
    assert r["runs"] == 2 and r["wall_s"] == 1200.0 and r["wait_s"] == 600.0  # the same split work_wait does


def test_render_ledger_surfaces_the_per_role_block(env, tmp_path, monkeypatch):
    svc, journal = env
    _no_kanban(tmp_path, monkeypatch)
    _ev(journal, "card.dispatched", T0, "api", card="t_b1")
    journal.run_finished(P, "api", "t_b1", "completed", T0 + 60, T0 + 660,
                         role="builder", tokens_in=1000, tokens_out=100, cache_reads=50, tool_calls=5)
    from plangraph import retro
    text = retro.render_ledger(retro.ledger(P))
    assert "Per-role totals (every worker run, incl. rework and retries):" in text
    assert "- builder: 1 runs, 1,000 tokens in / 100 out" in text
    assert "cache reads 50" in text and "5 tool calls" in text and "wall 10m" in text
    assert "TOTAL: 1,000 tokens in / 100 out, cache reads 50, worker wall 10m" in text


# ------------------------------------------------------- full run history, not just last --
def test_record_finished_runs_journals_every_ended_run(env, tmp_path, monkeypatch):
    svc, journal = env
    from plangraph import overlays
    home = tmp_path / "hermes"
    # A card built once, rejected, re-built: by the time the first poll lands, BOTH runs have ended.
    # Last-run-only journaling would have kept only the rework (2000 -> 3100).
    _fake_kanban(home, {"t_b1": {"status": "done", "started_at": 1000, "completed_at": 3100,
                                 "runs": [("completed", 1000, 1600), ("completed", 2000, 3100)]}})
    monkeypatch.setattr(overlays, "HERMES", home)
    first = journal.record_finished_runs(P, {"api": "t_b1"})
    assert [(e["node"], e["card"], e["started_at"], e["ended_at"]) for e in first] == \
        [("api", "t_b1", 1000, 1600), ("api", "t_b1", 2000, 3100)]
    assert all(e["outcome"] == "completed" and e["role"] == "builder" for e in first)  # the card's assignee
    # Idempotency guard: a second poll adds nothing.
    assert journal.record_finished_runs(P, {"api": "t_b1"}) == []
    assert journal.last_run_end(P, "api") == 3100


def test_record_finished_runs_labels_each_run_with_its_own_profile(env, tmp_path, monkeypatch):
    """The card's CURRENT assignee is not the profile that ran: after a builder -> reviewer hand-off
    the card sits with the reviewer, yet the build run's role must stay builder. The fake here has
    the real task_runs shape (profile column), so `record_finished_runs` reads it through
    `overlays.card_runs` like production does."""
    svc, journal = env
    from plangraph import overlays
    home = tmp_path / "hermes"
    _fake_kanban_with_profiles(home, {"t_x1": {"status": "done", "started_at": 1000,
                                               "assignee": "reviewer",
                                               "runs": [("builder", "completed", 1000, 1600),
                                                        ("reviewer", "completed", 1700, 1900)]}})
    monkeypatch.setattr(overlays, "HERMES", home)
    entries = journal.record_finished_runs(P, {"api": "t_x1"})
    # Each journaled entry carries its own run's profile, not the card's current assignee.
    assert [(e["started_at"], e["ended_at"], e["role"]) for e in entries] == \
        [(1000, 1600, "builder"), (1700, 1900, "reviewer")]
    # And the per-role ledger splits them accordingly (both runs, one per role).
    from plangraph import retro
    roles = retro.ledger(P)["roles"]
    assert set(roles) == {"builder", "reviewer"}
    assert roles["builder"]["runs"] == 1 and roles["builder"]["wall_s"] == 600.0
    assert roles["reviewer"]["runs"] == 1 and roles["reviewer"]["wall_s"] == 200.0
    assert retro.ledger(P)["totals"]["worker_wall_s"] == 800.0
