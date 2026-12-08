"""Inbox: per-plan items kept beside the journal (never in the plan file): add, list, accept, decline, duplicate, snooze."""
import json
import shutil
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

FIX = Path(__file__).parent / "fixtures" / "vault"
P = "Projects/Demo/Plan.md"
DAY = 86400


@pytest.fixture()
def env(tmp_path, monkeypatch):
    d = tmp_path / "vault"
    shutil.copytree(FIX, d)
    jd = tmp_path / "journal"
    monkeypatch.setenv("PLANGRAPH_JOURNAL_DIR", str(jd))
    from plangraph import inbox, journal, service
    monkeypatch.setattr(service, "VAULT", d)
    return inbox, journal, jd, d


def test_stored_beside_the_journal_and_never_in_the_plan(env):
    inbox, journal, jd, vault = env
    plan = vault / P
    before = plan.read_bytes()
    it = inbox.add(P, "Add dark mode", note="owner asked on the phone", source="chat", actor="web")
    f = inbox.inbox_file(P)
    assert f.parent == journal.plan_file(P).parent == jd
    assert f.exists() and json.loads(f.read_text())["items"][0]["text"] == "Add dark mode"
    assert it["id"] == "i1" and it["status"] == "open" and it["actor"] == "web" and it["source"] == "chat"
    assert plan.read_bytes() == before                                   # the plan file is untouched
    assert not [p for p in vault.rglob("*") if p.is_file() and "inbox" in p.name]
    inbox.decline(P, "i1", "out of scope")
    assert plan.read_bytes() == before


def test_add_validates_and_ids_are_stable(env):
    inbox, *_ = env
    for bad in ("", "   ", None):
        with pytest.raises(ValueError):
            inbox.add(P, bad)
    with pytest.raises(ValueError):
        inbox.add(P, "x" * 3000)
    a, b = inbox.add(P, "one"), inbox.add(P, "two")
    assert (a["id"], b["id"]) == ("i1", "i2")
    inbox.decline(P, "i2", "nope")
    assert inbox.add(P, "three")["id"] == "i3"                          # ids are never reused
    assert [i["text"] for i in inbox.list_items(P, "all")] == ["one", "two", "three"]


def test_plans_have_separate_inboxes(env):
    inbox, *_ = env
    inbox.add(P, "mine")
    inbox.add("Projects/Other/Plan.md", "theirs")
    assert [i["text"] for i in inbox.list_items(P)] == ["mine"]
    assert [i["text"] for i in inbox.list_items("Projects/Other/Plan.md")] == ["theirs"]
    assert inbox.list_items("Projects/Nothing/Plan.md") == []


def test_accept_keeps_the_node_it_became(env):
    inbox, *_ = env
    inbox.add(P, "Add search")
    it = inbox.accept(P, "i1", node="search", note="phase 2")
    assert it["status"] == "accepted" and it["node"] == "search" and it["decision_note"] == "phase 2"
    assert inbox.list_items(P) == []
    assert inbox.list_items(P, "accepted")[0]["id"] == "i1"


def test_decline_needs_a_reason(env):
    inbox, *_ = env
    inbox.add(P, "Rewrite in Rust")
    for bad in ("", "  ", None):
        with pytest.raises(ValueError, match="reason"):
            inbox.decline(P, "i1", bad)
    assert inbox.get(P, "i1")["status"] == "open"
    it = inbox.decline(P, "i1", "  not worth it  ")
    assert it["status"] == "declined" and it["reason"] == "not worth it"
    assert inbox.counts(P)["declined"] == 1


def test_duplicate_of_another_item_or_a_node(env):
    inbox, *_ = env
    inbox.add(P, "dark mode")
    inbox.add(P, "dark theme")
    inbox.add(P, "export csv")
    it = inbox.duplicate(P, "i2", "i1")
    assert it["status"] == "duplicate" and it["duplicate_of"] == "i1"
    assert inbox.duplicate(P, "i3", "api")["duplicate_of"] == "api"     # a plan node id
    with pytest.raises(ValueError):
        inbox.duplicate(P, "i1", "i1")
    inbox.add(P, "four")
    with pytest.raises(KeyError):
        inbox.duplicate(P, "i4", "i99")                                  # an inbox id that does not exist
    with pytest.raises(ValueError):
        inbox.duplicate(P, "i4", "")
    assert inbox.get(P, "i4")["status"] == "open"


def test_snooze_hides_until_it_runs_out(env):
    inbox, *_ = env
    inbox.add(P, "later")
    inbox.add(P, "now")
    t0 = 1_800_000_000.0
    it = inbox.snooze(P, "i1", days=3, now=t0)
    assert it["status"] == "snoozed" and it["snooze_until"] == t0 + 3 * DAY
    assert [i["id"] for i in inbox.list_items(P, now=t0 + DAY)] == ["i2"]
    assert [i["id"] for i in inbox.list_items(P, "snoozed", now=t0 + DAY)] == ["i1"]
    woke = inbox.list_items(P, now=t0 + 3 * DAY + 1)
    assert [i["id"] for i in woke] == ["i1", "i2"] and woke[0]["woke"] is True and woke[0]["status"] == "open"
    assert inbox.counts(P, now=t0 + DAY) == {"open": 1, "snoozed": 1, "accepted": 0, "declined": 0, "duplicate": 0}
    # a snoozed item can be snoozed again, or decided
    inbox.snooze(P, "i1", until=t0 + 10 * DAY, now=t0 + 4 * DAY)
    assert inbox.decline(P, "i1", "gone")["status"] == "declined"
    assert "snooze_until" not in inbox.get(P, "i1")


def test_snooze_input_is_checked(env):
    inbox, *_ = env
    inbox.add(P, "x")
    now = 1_800_000_000.0
    for kw in ({}, {"days": 0}, {"days": -1}, {"days": "soon"}, {"until": "tomorrow-ish"}, {"until": now - 5}):
        with pytest.raises(ValueError):
            inbox.snooze(P, "i1", now=now, **kw)
    assert inbox.snooze(P, "i1", until="2099-01-02", now=now)["snooze_until"] > now
    assert inbox.get(P, "i1")["status"] == "snoozed"


def test_a_decided_item_stays_decided(env):
    inbox, *_ = env
    inbox.add(P, "x")
    inbox.accept(P, "i1")
    for call in (lambda: inbox.decline(P, "i1", "r"), lambda: inbox.accept(P, "i1"),
                 lambda: inbox.duplicate(P, "i1", "api"), lambda: inbox.snooze(P, "i1", days=1)):
        with pytest.raises(ValueError, match="already accepted"):
            call()
    with pytest.raises(KeyError):
        inbox.accept(P, "nope")
    with pytest.raises(ValueError):
        inbox.list_items(P, "bogus")


def test_every_change_is_journaled(env):
    inbox, journal, *_ = env
    inbox.add(P, "a")
    inbox.add(P, "b")
    inbox.add(P, "c")
    inbox.add(P, "d")
    inbox.accept(P, "i1", node="n")
    inbox.decline(P, "i2", "no")
    inbox.duplicate(P, "i3", "api")
    inbox.snooze(P, "i4", days=1)
    kinds = [e["kind"] for e in journal.read_entries(P) if e["kind"].startswith("inbox.")]
    assert kinds == ["inbox.added"] * 4 + ["inbox.accepted", "inbox.declined", "inbox.duplicate", "inbox.snoozed"]
    declined = [e for e in journal.read_entries(P) if e["kind"] == "inbox.declined"][0]
    assert declined["item"] == "i2" and declined["reason"] == "no"


def test_a_torn_or_foreign_file_reads_as_empty_and_recovers(env):
    inbox, *_ = env
    f = inbox.inbox_file(P)
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text("{not json")
    assert inbox.list_items(P) == []
    assert inbox.add(P, "fresh")["id"] == "i1"
    f.write_text('["wrong shape"]')
    assert inbox.list_items(P, "all") == []


def test_survives_a_new_process_view(env):
    """State is on disk, not in memory: a second read of the file sees every decision."""
    inbox, *_ = env
    inbox.add(P, "x")
    inbox.decline(P, "i1", "why")
    d = json.loads(inbox.inbox_file(P).read_text())
    assert d["next"] == 2 and d["items"][0]["status"] == "declined"
    assert not inbox.inbox_file(P).with_suffix(".tmp").exists()


# ------------------------------------------------------------------ HTTP --
@pytest.fixture()
def client(env):
    from plangraph import api
    return TestClient(api.app, client=("127.0.0.1", 50000))


def test_http_round_trip(env, client):
    inbox, *_ = env
    r = client.post("/api/inbox", json={"path": P, "text": "Add dark mode", "source": "web"})
    assert r.status_code == 200 and r.json()["id"] == "i1" and r.json()["actor"] == "web"
    client.post("/api/inbox", json={"path": P, "text": "two"})
    client.post("/api/inbox", json={"path": P, "text": "three"})
    client.post("/api/inbox", json={"path": P, "text": "four"})
    assert client.post("/api/inbox/accept", json={"path": P, "id": "i1", "node": "dark"}).json()["status"] == "accepted"
    assert client.post("/api/inbox/decline", json={"path": P, "id": "i2", "reason": "no"}).json()["reason"] == "no"
    assert client.post("/api/inbox/duplicate", json={"path": P, "id": "i3", "of": "i4"}).json()["duplicate_of"] == "i4"
    got = client.get("/api/inbox", params={"path": P}).json()
    assert [i["id"] for i in got["items"]] == ["i4"]
    assert got["counts"]["accepted"] == 1 and got["counts"]["declined"] == 1 and got["counts"]["duplicate"] == 1
    assert client.post("/api/inbox/snooze", json={"path": P, "id": "i4", "days": 2}).json()["status"] == "snoozed"
    assert client.get("/api/inbox", params={"path": P}).json()["items"] == []
    assert len(client.get("/api/inbox", params={"path": P, "status": "all"}).json()["items"]) == 4


def test_http_errors(env, client):
    client.post("/api/inbox", json={"path": P, "text": "x"})
    assert client.post("/api/inbox/decline", json={"path": P, "id": "i1"}).status_code == 400   # reason missing
    assert client.post("/api/inbox/accept", json={"path": P, "id": "i9"}).status_code == 400    # no such item
    assert client.post("/api/inbox", json={"path": P, "text": " "}).status_code == 400
    assert client.post("/api/inbox/explode", json={"path": P, "id": "i1"}).status_code == 404
    assert client.post("/api/inbox", json={"path": "../../etc/passwd", "text": "x"}).status_code == 400
    assert client.get("/api/inbox", params={"path": P, "status": "bogus"}).status_code == 400
    assert client.get("/api/inbox", params={"path": "x.txt"}).status_code == 400
    # writes still go through the origin guard
    r = client.post("/api/inbox", json={"path": P, "text": "x"}, headers={"Origin": "http://evil.example"})
    assert r.status_code == 403
