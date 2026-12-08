"""The ledger counts tokens and cost per role (ledger-tokens node).

`overlays.session_usage` reads one session's usage from the running profile's state.db
(read-only, mode=ro, 2 s timeout); `journal.record_finished_runs` copies it into the
`run.finished` entry — tokens_in/tokens_out, cache_reads (its own counter) plus the new
cost_usd and model fields. Adversarial: a profile with no state.db — or a locked one —
journals the run with zero usage instead of raising; an already journaled run is not
re-journaled when usage later becomes readable; cache_reads stays separate from tokens_in.
"""
import json
import shutil
import sqlite3
import struct
from pathlib import Path

import pytest

FIX = Path(__file__).parent / "fixtures" / "vault"
P = "Projects/Demo/Plan.md"


@pytest.fixture()
def env(tmp_path, monkeypatch):
    d = tmp_path / "vault"
    shutil.copytree(FIX, d)
    monkeypatch.setenv("PLANGRAPH_JOURNAL_DIR", str(tmp_path / "journal"))
    from plangraph import journal, service
    monkeypatch.setattr(service, "VAULT", d)
    return service, journal


def _home(tmp_path, monkeypatch) -> Path:
    """A fake HERMES home the overlays point at (never the live ~/.hermes in tests)."""
    from plangraph import overlays
    home = tmp_path / "hermes"
    home.mkdir(exist_ok=True)
    monkeypatch.setattr(overlays, "HERMES", home)
    return home


def _kanban(home: Path, card: str, profile: str, runs: list[dict]):
    """A fake board with one card and its run attempts. Each run dict: started_at, ended_at and
    optionally profile (defaults to `profile`) and metadata (a JSON string, as Kanban stores it)."""
    con = sqlite3.connect(home / "kanban.db")
    con.execute("create table tasks (id text primary key, title text, status text, assignee text,"
                " branch_name text, completed_at int, started_at int, result text)")
    con.execute("create table task_runs (id integer primary key autoincrement, task_id text,"
                " profile text, status text, outcome text, summary text, started_at int,"
                " ended_at int, metadata text, error text)")
    con.execute("insert into tasks values (?,?,?,?,?,?,?,?)",
                (card, "card", "done", profile, None, runs[-1]["ended_at"], runs[0]["started_at"], ""))
    for r in runs:
        con.execute("insert into task_runs (task_id, profile, status, outcome, summary, started_at,"
                    " ended_at, metadata, error) values (?,?,?,?,?,?,?,?,?)",
                    (card, r.get("profile", profile), "done", r.get("outcome", "completed"), "",
                     r["started_at"], r["ended_at"], r.get("metadata"), ""))
    con.commit()
    con.close()


def _state_db(home: Path, profile: str, sessions: list[tuple]) -> Path:
    """A fake running profile's state.db. Each session: (id, model, input_tokens, output_tokens,
    cache_read_tokens, actual_cost_usd, estimated_cost_usd)."""
    db = home / "state.db" if profile == "default" else home / "profiles" / profile / "state.db"
    db.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(db)
    con.execute("create table sessions (id text primary key, model text, input_tokens int,"
                " output_tokens int, cache_read_tokens int, actual_cost_usd real,"
                " estimated_cost_usd real)")
    con.executemany("insert into sessions values (?,?,?,?,?,?,?)", sessions)
    con.commit()
    con.close()
    return db


def _lock(db: Path):
    """Leave a hot rollback journal beside `db`: a reader opened `mode=ro` must roll it back, but
    cannot (read-only), so the db is effectively locked — the state a state.db is in when the
    profile's writer is mid-transaction or crashed. A `mode=ro` query then fails with
    `attempt to write a readonly database` (a `sqlite3.Error`), never a hang."""
    data = db.read_bytes()
    cc = struct.unpack_from(">I", data, 24)[0]    # file change counter
    pgsz = struct.unpack_from(">I", data, 16)[0]  # page size
    npg = struct.unpack_from(">I", data, 28)[0]   # page count
    hdr = struct.pack(">IIIIIIIBBB4xI", 0xD8490A02, cc, npg, pgsz, 0, 4096, 512, 2, 0, 0, npg)
    (db.parent / (db.name + "-journal")).write_bytes(hdr + b"\x00" * (512 - len(hdr)))
    return db.parent / (db.name + "-journal")


def _unlock(db: Path):
    j = db.parent / (db.name + "-journal")
    if j.exists():
        j.unlink()


# ------------------------------------------------------------- session_usage --

def test_session_usage_reads_the_running_profile_db(tmp_path, monkeypatch):
    from plangraph import overlays
    home = _home(tmp_path, monkeypatch)
    _state_db(home, "default", [("s1", "claude-x", 892, 13202, 1264467, None, 0.8447774)])
    _state_db(home, "builder", [("s2", "my-model", 67087, 9342, 771814, 0.5, None)])
    # estimated cost is used when actual is missing; actual wins when both are set
    assert overlays.session_usage("default", "s1") == {
        "model": "claude-x", "tokens_in": 892, "tokens_out": 13202,
        "cache_reads": 1264467, "cost_usd": 0.844777}
    u = overlays.session_usage("builder", "s2")
    assert u["model"] == "my-model" and u["cost_usd"] == 0.5 and u["cache_reads"] == 771814
    assert overlays.session_usage("default", "unknown") is None   # no such session
    assert overlays.session_usage("ghost", "s1") is None          # profile with no state.db
    assert overlays.session_usage("builder", "") is None          # no session id
    assert overlays.session_usage("", "s1") is None               # no profile
    assert overlays.session_usage("../profiles/builder", "s2") is None  # no path traversal


def test_session_usage_missing_db_never_raises(tmp_path, monkeypatch):
    from plangraph import overlays
    _home(tmp_path, monkeypatch)
    # no state.db at all: None, no exception
    assert overlays.session_usage("default", "s1") is None
    # a state.db without a sessions table: None, no exception
    bad = _home(tmp_path, monkeypatch) / "state.db"
    con = sqlite3.connect(bad)
    con.execute("create table other (x int)")
    con.commit()
    con.close()
    assert overlays.session_usage("default", "s1") is None


def test_session_usage_locked_db_never_raises(tmp_path, monkeypatch):
    from plangraph import overlays
    home = _home(tmp_path, monkeypatch)
    db = _state_db(home, "default", [("s1", "m", 1, 2, 3, 0.1, 0.2)])
    _lock(db)
    # a db a read-only reader cannot roll back: None, no exception
    assert overlays.session_usage("default", "s1") is None
    _unlock(db)
    # once the lock is gone, the row is readable
    assert overlays.session_usage("default", "s1")["tokens_in"] == 1


# ------------------------------------------------------- record_finished_runs --

def test_record_finished_runs_copies_usage_into_the_run_entry(env, tmp_path, monkeypatch):
    svc, journal = env
    home = _home(tmp_path, monkeypatch)
    _state_db(home, "builder", [("s1", "my-model", 1000, 100, 50, 0.12, None)])
    _state_db(home, "reviewer", [("s2", "claude-x", 2000, 300, 120, None, 0.3)])
    _kanban(home, "t_b1", "builder", [
        {"started_at": 1000, "ended_at": 1600, "metadata": json.dumps({"worker_session_id": "s1"})},
        {"profile": "reviewer", "started_at": 1700, "ended_at": 1900,
         "metadata": json.dumps({"worker_session_id": "s2"})},
    ])
    entries = journal.record_finished_runs(P, {"api": "t_b1"})
    assert [(e["role"], e["tokens_in"], e["tokens_out"], e["cache_reads"], e["cost_usd"], e["model"])
            for e in entries] == [
        ("builder", 1000, 100, 50, 0.12, "my-model"),
        ("reviewer", 2000, 300, 120, 0.3, "claude-x")]
    # cache_reads stays its own counter: it is never folded into tokens_in
    assert entries[0]["tokens_in"] == 1000 and entries[0]["cache_reads"] == 50
    assert entries[1]["tokens_in"] == 2000 and entries[1]["cache_reads"] == 120


def test_record_finished_runs_zero_usage_when_profile_db_missing(env, tmp_path, monkeypatch):
    svc, journal = env
    home = _home(tmp_path, monkeypatch)  # no state.db for any profile
    _kanban(home, "t_b1", "builder", [
        {"started_at": 1000, "ended_at": 1600, "metadata": json.dumps({"worker_session_id": "s1"})},
        {"started_at": 1700, "ended_at": 1900},  # no metadata at all
    ])
    entries = journal.record_finished_runs(P, {"api": "t_b1"})
    assert len(entries) == 2
    for e in entries:
        assert e["tokens_in"] == 0 and e["tokens_out"] == 0 and e["cache_reads"] == 0
        assert e["cost_usd"] == 0.0 and e["model"] == ""


def test_record_finished_runs_zero_usage_when_db_locked(env, tmp_path, monkeypatch):
    svc, journal = env
    home = _home(tmp_path, monkeypatch)
    db = _state_db(home, "builder", [("s1", "my-model", 999, 888, 777, 1.0, None)])
    _lock(db)  # the profile's state.db is locked: the run is still journaled, with zero usage
    _kanban(home, "t_b1", "builder", [
        {"started_at": 1000, "ended_at": 1600, "metadata": json.dumps({"worker_session_id": "s1"})}])
    entries = journal.record_finished_runs(P, {"api": "t_b1"})  # never raises
    _unlock(db)
    assert len(entries) == 1
    e = entries[0]
    assert (e["tokens_in"], e["tokens_out"], e["cache_reads"], e["cost_usd"], e["model"]) == (0, 0, 0, 0.0, "")


def test_already_journaled_run_not_rejournaled_when_usage_becomes_readable(env, tmp_path, monkeypatch):
    svc, journal = env
    home = _home(tmp_path, monkeypatch)
    _kanban(home, "t_b1", "builder", [
        {"started_at": 1000, "ended_at": 1600, "metadata": json.dumps({"worker_session_id": "s1"})}])
    # first poll: the session row is not readable yet (no state.db) -> journaled with zero usage
    first = journal.record_finished_runs(P, {"api": "t_b1"})
    assert len(first) == 1
    assert first[0]["tokens_in"] == 0 and first[0]["cost_usd"] == 0.0 and first[0]["model"] == ""
    # later the session row becomes readable: no re-journal, the entry keeps the journaled zeros
    _state_db(home, "builder", [("s1", "my-model", 1000, 100, 50, 0.12, None)])
    assert journal.record_finished_runs(P, {"api": "t_b1"}) == []
    entries = journal.read_entries(P, kinds=["run.finished"])
    assert len(entries) == 1
    assert entries[0]["tokens_in"] == 0 and entries[0]["cost_usd"] == 0.0 and entries[0]["model"] == ""


# ------------------------------------------------------------- run_finished ----

def test_run_finished_carries_cost_usd_and_model(env):
    svc, journal = env
    e = journal.run_finished(P, "api", "t_b1", "completed", 1000, 1600, role="builder",
                             tokens_in=1000, tokens_out=100, cache_reads=50,
                             cost_usd=0.12, model="my-model")
    assert (e["cost_usd"], e["model"]) == (0.12, "my-model")
    # unknown usage: the fields are present with zero/empty defaults
    plain = journal.run_finished(P, "api", "t_b2", "completed", 1000, 1600)
    assert plain["cost_usd"] == 0.0 and plain["model"] == ""
    assert plain["tokens_in"] == 0 and plain["tokens_out"] == 0 and plain["cache_reads"] == 0


# ---------------------------------------------------------------- ledger cost ---

def test_ledger_sums_cost_usd_per_role_and_prints_it(env, tmp_path, monkeypatch):
    """The dollar total: `collect_ledger` sums `cost_usd` per role over every run and
    `render_ledger` prints it in the per-role totals (not just the token counts)."""
    svc, journal = env
    home = tmp_path / "hermes"
    home.mkdir(exist_ok=True)
    from plangraph import overlays
    monkeypatch.setattr(overlays, "HERMES", home)   # no kanban.db: journal entries are the only run source
    T0 = 1_800_000_000.0
    journal.append(journal.envelope("card.dispatched", P, "test", "api", ts=T0, card="t_b1"))
    journal.run_finished(P, "api", "t_b1", "completed", T0 + 60, T0 + 660,
                         role="builder", tokens_in=1000, tokens_out=100, cache_reads=50,
                         cost_usd=0.123456, model="my-model")
    journal.run_finished(P, "api", "t_b1", "completed", T0 + 700, T0 + 1600,
                         role="builder", cost_usd=0.07)          # rework run: summed into the same role
    journal.run_finished(P, "api", "t_b1", "completed", T0 + 1700, T0 + 2000,
                         role="reviewer", tokens_in=2000, tokens_out=300,
                         cost_usd=0.3, model="claude-x")
    from plangraph import retro
    d = retro.ledger(P)
    # per-role cost: builder 0.123456 + 0.07 (both runs, incl. the rework), reviewer 0.3
    assert d["costs"] == {"builder": 0.1935, "reviewer": 0.3}
    assert d["totals"]["cost_usd"] == 0.4935
    # cache_reads stays separate from tokens_in (50 cache reads, not folded into the 3000)
    assert d["totals"]["tokens_in"] == 3000 and d["totals"]["cache_reads"] == 50
    # the per-role block prints the cost, and so does the plan total
    text = retro.render_ledger(d)
    assert "- builder: 2 runs, 1,000 tokens in / 100 out" in text
    assert "cost $0.1935" in text and "cost $0.3000" in text
    assert "TOTAL: 3,000 tokens in / 400 out, cache reads 50, worker wall 30m, cost $0.4935" in text
