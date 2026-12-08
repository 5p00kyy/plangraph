"""Subagent overlay (overlays.py): a delegate_task child has no Kanban card or git branch, so a plan
node records the run as `agent:: <delegation_id>` and the overlay reads the run's live status from
the originating profile's state.db (`async_delegations`).

The adversarial case: a finished run, or an id that no longer exists (pruned after delivery), must
NOT read as active — the overlay reports a distinct `finished` / `unknown` state so the node stops
stalling as a live subagent.
"""
import json
import sqlite3
from pathlib import Path

import pytest

from plangraph import overlays as ov

# Real column subset of `async_delegations` (Hermes state.db). The reader only needs these,
# but keeping the real names means the test breaks the moment the engine's schema moves.
SCHEMA = """
CREATE TABLE async_delegations (
  delegation_id TEXT PRIMARY KEY,
  origin_session TEXT,
  origin_ui_session_id TEXT NOT NULL DEFAULT '',
  parent_session_id TEXT,
  state TEXT NOT NULL,
  dispatched_at REAL NOT NULL,
  completed_at REAL,
  updated_at REAL NOT NULL,
  event_json TEXT,
  result_json TEXT,
  delivery_state TEXT NOT NULL DEFAULT 'pending',
  delivery_attempts INTEGER NOT NULL DEFAULT 0,
  delivered_at REAL,
  owner_pid INTEGER,
  owner_started_at INTEGER,
  task_json TEXT,
  delivery_claim TEXT,
  delivery_claimed_at REAL,
  origin_session_id TEXT NOT NULL DEFAULT '',
  owner_execution_id TEXT
);
"""

DONE_RESULT = json.dumps({"results": [
    {"task_index": 0, "status": "completed", "summary": "  built the mockup, screenshots attached "},
    {"task_index": 1, "status": "interrupted", "summary": ""},
]})


def make_db(path: Path) -> sqlite3.Connection:
    path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(str(path))
    con.executescript(SCHEMA)
    return con


def add(con: sqlite3.Connection, rid: str, state: str, dispatched_at: float = 1000.0,
        completed_at: float | None = None, result_json: str | None = None) -> None:
    con.execute(
        "insert into async_delegations(delegation_id, origin_session, state, dispatched_at, "
        "completed_at, updated_at, result_json, owner_pid) values (?,?,?,?,?,?,?,1)",
        (rid, "sess-1", state, dispatched_at, completed_at, completed_at or dispatched_at, result_json))
    con.commit()


@pytest.fixture
def home(tmp_path):
    """A fake Hermes home: root state.db + two profile dbs, laid out like a real install."""
    h = tmp_path / "hermes"
    root = make_db(h / "state.db")
    add(root, "deleg_live", "running")                       # in flight
    add(root, "deleg_final", "finalizing", completed_at=1500.0)  # in flight, wrapping up
    add(root, "deleg_done", "completed", completed_at=2000.0, result_json=DONE_RESULT)
    add(root, "deleg_err", "error", completed_at=3000.0, result_json=json.dumps({"results": []}))
    add(root, "deleg_recovered", "unknown", completed_at=4000.0)  # engine's own recovery state
    add(root, "deleg_bad", "completed", completed_at=5000.0, result_json="not json at all")
    add(root, "deleg_root_only", "completed", completed_at=6000.0)
    builder = make_db(h / "profiles" / "builder" / "state.db")
    add(builder, "deleg_profile", "running")                  # lives only in the profile db
    reviewer = make_db(h / "profiles" / "reviewer" / "state.db")
    reviewer.close()
    root.close()
    return h


def test_live_run_reads_active(home):
    r = ov.agent_run("deleg_live", home=home)
    assert r["status"] == "active" and r["state"] == "running"
    assert r["completed_at"] is None and r["dispatched_at"] == 1000.0
    assert r["db"] == str(home / "state.db")
    f = ov.agent_run("deleg_final", home=home)
    assert f["status"] == "active" and f["state"] == "finalizing"


def test_finished_run_reads_finished_not_active(home):
    r = ov.agent_run("deleg_done", home=home)
    assert r["status"] == "finished" and r["state"] == "completed"
    assert r["completed_at"] == 2000.0
    assert r["summary"].startswith("built the mockup")       # latest non-empty summary, flattened
    e = ov.agent_run("deleg_err", home=home)
    assert e["status"] == "finished" and e["state"] == "error" and e["summary"] == ""


def test_engine_unknown_state_is_finished_not_active(home):
    """The engine's recovery state is 'unknown' (owner died mid-run): the run exists and is over."""
    r = ov.agent_run("deleg_recovered", home=home)
    assert r["status"] == "finished" and r["state"] == "unknown"


def test_id_that_no_longer_exists_reads_unknown(home):
    """Pruned after delivery (or never existed): no row anywhere → distinct unknown state, no error."""
    r = ov.agent_run("deleg_pruned", home=home)
    assert r["status"] == "unknown" and r["state"] is None
    assert r["dispatched_at"] is None and r["completed_at"] is None and r["db"] is None
    assert ov.agent_run("", home=home)["status"] == "unknown"
    assert ov.agent_run("   ", home=home)["status"] == "unknown"
    assert ov.agent_run(None, home=home)["status"] == "unknown"  # node without an id yet


def test_run_in_a_profile_db_is_found(home):
    """The originating profile's db is a sibling of the home, not the home itself."""
    r = ov.agent_run("deleg_profile", home=home)
    assert r["status"] == "active" and r["state"] == "running"
    assert r["db"] == str(home / "profiles" / "builder" / "state.db")


def test_profile_home_reaches_root_db(home):
    """Running as a profile (HERMES_HOME is the profile dir): the root home's db is above profiles/."""
    r = ov.agent_run("deleg_root_only", home=home / "profiles" / "builder")
    assert r["status"] == "finished" and r["state"] == "completed"
    assert r["db"] == str(home / "state.db")


def test_malformed_result_json_gives_empty_summary(home):
    r = ov.agent_run("deleg_bad", home=home)
    assert r["status"] == "finished" and r["summary"] == ""


def test_home_with_no_dbs_reads_unknown(tmp_path):
    empty = tmp_path / "no-hermes"
    empty.mkdir()
    r = ov.agent_run("deleg_live", home=empty)
    assert r["status"] == "unknown" and r["db"] is None


def test_db_without_the_table_is_skipped(tmp_path):
    """An older state.db without `async_delegations` degrades to unknown, never an error."""
    h = tmp_path / "hermes"
    con = make_db(h / "state.db")
    con.execute("drop table async_delegations")
    con.commit()
    con.close()
    assert ov.agent_run("deleg_live", home=h)["status"] == "unknown"


def test_state_dbs_listing(home):
    dbs = ov.state_dbs(home)
    assert dbs == [home / "state.db",
                   home / "profiles" / "builder" / "state.db",
                   home / "profiles" / "reviewer" / "state.db"]
    # a profile home: own db first, siblings after, root home's db last, no duplicates
    p = home / "profiles" / "builder"
    assert ov.state_dbs(p) == [p / "state.db",
                               home / "profiles" / "reviewer" / "state.db",
                               home / "state.db"]
