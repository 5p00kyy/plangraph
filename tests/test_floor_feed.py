"""The factory floor is one read of what the factory already records.

One row per live plan: its workers (board cards) grouped by stage, the last heartbeat the factory left
for the plan, the work that recently landed (journal digest) and what waits on the owner. A plan with no
workers still appears. The read writes nothing to disk - the floor stays correct when it is not looked at."""
import sqlite3
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from plangraph import api, journal, overlays, service

ALPHA = "Projects/Alpha/Plan.md"
BETA = "Projects/Beta/Plan.md"
QUIET = "Projects/Quiet/Plan.md"
FINISHED = "Projects/Finished/Plan.md"

# Autonomy off: no pipeline stages, so the floor falls back to the raw card statuses.
#   one: worker running            -> building
#   two: ticket ready, no worker    -> queued
#   three: worker finished (done)   -> review: the owner's turn to accept
#   four: landed (plan done)        -> no longer a worker on the floor
ALPHA_PLAN = """---
type: plan
autonomy: off
---
# Alpha

## One
id:: one
card:: t_one

## Two
id:: two
card:: t_two

## Three
id:: three
card:: t_three

## Four
id:: four
card:: t_four
status:: done
"""

# Autonomy auto: the factory assigns each node its stage; five is building, six has no ticket.
BETA_PLAN = """---
type: plan
autonomy: auto
---
# Beta

## Five
id:: five
card:: t_five

## Six
id:: six
"""

# Live, but with no workers on any board; a decision only the owner can make waits.
QUIET_PLAN = """---
type: plan
autonomy: off
---
# Quiet

## A choice
id:: pick
kind:: decision
status:: review
"""

# Nothing left to do: not live, no row.
FINISHED_PLAN = """---
type: plan
autonomy: off
---
# Finished

## Old
id:: old
status:: done
"""

_CARDS = [
    ("t_one", "One", "running", "builder"),
    ("t_two", "Two", "ready", "builder"),
    ("t_three", "Three", "done", "builder"),
    ("t_four", "Four", "done", "builder"),
    ("t_five", "Five", "running", "builder"),
]


@pytest.fixture
def floor(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict:
    vault = tmp_path / "vault"
    vault.mkdir()
    (vault / ".plangraph-scratch").write_text("scratch")
    journal_dir = tmp_path / "journal"
    board = tmp_path / "board.db"
    for rel, text in ((ALPHA, ALPHA_PLAN), (BETA, BETA_PLAN), (QUIET, QUIET_PLAN), (FINISHED, FINISHED_PLAN)):
        f = vault / rel
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(text)
    con = sqlite3.connect(board)
    con.executescript(
        "create table tasks (id text primary key, title text, status text, assignee text,"
        " branch_name text, completed_at text, started_at text, result text);"
        "create table task_runs (id integer primary key, task_id text, status text, outcome text,"
        " summary text, ended_at text, started_at text);")
    con.executemany("insert into tasks (id, title, status, assignee) values (?,?,?,?)", _CARDS)
    con.commit()
    con.close()

    monkeypatch.setattr(service, "VAULT", vault)
    monkeypatch.setenv("PLANGRAPH_JOURNAL_DIR", str(journal_dir))
    monkeypatch.setattr(overlays, "kanban_dbs", lambda: [("plans", board)])

    now = time.time()
    journal.append(journal.envelope("factory.heartbeat", ALPHA, actor="factory", ts=now - 5))
    journal.append(journal.envelope("factory.heartbeat", QUIET, actor="factory", ts=now - 3600))
    journal.append(journal.envelope("factory.landed", ALPHA, actor="factory", node="four",
                                    commit="cafe", ts=now - 60))
    return {"vault": vault, "journal": journal_dir, "board": board}


def _snapshot(*dirs: Path) -> dict:
    out: dict = {}
    for d in dirs:
        for f in d.rglob("*") if d.exists() else []:
            if f.is_file():
                st = f.stat()
                out[str(f)] = (st.st_size, round(st.st_mtime, 3))
    return out


def test_floor_feed(floor):
    client = TestClient(api.app)
    before = _snapshot(floor["vault"], floor["journal"])
    r = client.get("/api/floor")
    after = _snapshot(floor["vault"], floor["journal"])
    assert r.status_code == 200
    body = r.json()
    assert before == after          # nothing written to disk

    # one row per live plan: Alpha, Beta and Quiet are live; Finished has no work left
    assert body["live"] == 3
    rows = {row["path"]: row for row in body["rows"]}
    assert set(rows) == {ALPHA, BETA, QUIET}
    for row in body["rows"]:
        assert set(row["stages"]) == {"queued", "building", "checking", "review", "stopped"}

    a = rows[ALPHA]
    assert a["workers"] == 3
    assert [w["card"] for w in a["stages"]["building"]] == ["t_one"]
    assert [w["card"] for w in a["stages"]["queued"]] == ["t_two"]
    assert [w["card"] for w in a["stages"]["review"]] == ["t_three"]
    assert a["stages"]["checking"] == [] and a["stages"]["stopped"] == []
    assert a["heartbeat"] is not None and a["heartbeat"]["age_s"] < 60     # the factory just checked
    landed = {i["node"]: i for i in a["landed"]}
    assert landed["four"]["commit"] == "cafe" and landed["four"]["by"] == "factory"
    assert landed["four"]["undone"] is False

    b = rows[BETA]
    assert b["workers"] == 1
    assert [w["card"] for w in b["stages"]["building"]] == ["t_five"]       # the factory's own stage
    assert b["heartbeat"] is None                                          # the factory never checked it

    q = rows[QUIET]
    assert q["workers"] == 0 and all(len(ws) == 0 for ws in q["stages"].values())
    assert q["heartbeat"] is not None and q["heartbeat"]["age_s"] > 3000   # went quiet an hour ago
    assert any(i["kind"] == "decision" and i["title"] == "A choice" for i in q["needs_you"])


def _served_mode(monkeypatch):
    """The API server's own settings: view cache on, a clean floor snapshot."""
    monkeypatch.setattr(service, "CACHE_VIEWS", True)
    service._VIEW_CACHE.clear()
    api._FLOOR.update(feed=None, at=0.0, key=None, building=False, error=None)


def test_served_floor_answers_from_a_snapshot_and_refreshes_in_the_background(floor, monkeypatch):
    _served_mode(monkeypatch)
    builds: list[float] = []
    real = api.floor_feed
    monkeypatch.setattr(api, "floor_feed", lambda *a, **k: (builds.append(time.time()), real(*a, **k))[1])
    first = api.floor_snapshot()                       # nothing built yet: this one waits for the build
    assert len(builds) == 1 and first["live"] == 3
    again = api.floor_snapshot()                       # fresh: served as is, no second build
    assert len(builds) == 1 and again["live"] == 3
    a_hb = next(r for r in again["rows"] if r["path"] == ALPHA)["heartbeat"]
    assert a_hb["age_s"] >= 5                          # ages are worked out at answer time

    api._FLOOR["at"] -= 60                             # the snapshot has gone stale
    stale = api.floor_snapshot()
    assert stale["live"] == 3 and stale["age_s"] >= 60 # still answered at once, from the old snapshot
    for _ in range(100):                               # while one rebuild runs in the background
        if not api._FLOOR["building"]:
            break
        time.sleep(0.05)
    assert len(builds) == 2 and api.floor_snapshot()["age_s"] < 5


def test_served_floor_never_queues_more_than_one_rebuild(floor, monkeypatch):
    import threading
    _served_mode(monkeypatch)
    api.floor_snapshot()
    gate = threading.Event()
    builds: list[int] = []
    real = api.floor_feed
    def slow(*a, **k):
        builds.append(1)
        gate.wait(5)
        return real(*a, **k)
    monkeypatch.setattr(api, "floor_feed", slow)
    api._FLOOR["at"] -= 60
    for _ in range(10):                                # ten polls while the server is slow
        assert api.floor_snapshot()["live"] == 3
    gate.set()
    for _ in range(100):
        if not api._FLOOR["building"]:
            break
        time.sleep(0.05)
    assert len(builds) == 1


def test_served_floor_keeps_the_last_good_snapshot_when_a_rebuild_fails(floor, monkeypatch):
    _served_mode(monkeypatch)
    api.floor_snapshot()
    monkeypatch.setattr(api, "floor_feed", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom")))
    api._FLOOR["at"] -= 60
    api.floor_snapshot()
    for _ in range(100):
        if not api._FLOOR["building"]:
            break
        time.sleep(0.05)
    assert api.floor_snapshot()["live"] == 3
