"""Journal and activity entries carry a plain `who` label next to the raw `actor` (additive)."""
import pytest

from plangraph import journal


@pytest.mark.parametrize("actor,who", [
    ("builder", "a builder"), ("lane-builder", "a builder"), ("lane-2", "a builder"),
    ("reviewer", "the reviewer"), ("reviewer_light", "the reviewer"), ("critic", "the reviewer"),
    ("spec-writer", "the planner"), ("planner", "the planner"),
    ("cli", "You"), ("terminal", "You"), ("owner", "You"), ("web", "You"),
    ("steward", "Your agent"), ("cron", "Your agent"),
    ("factory", "the factory"), ("", "Your agent"), (None, "Your agent"), ("Reviewer", "the reviewer"),
    ("some-odd-actor", "some-odd-actor"),
])
def test_who_label(actor, who):
    assert journal.who_label(actor) == who


def test_with_who_keeps_every_key():
    e = {"kind": "plan.apply", "actor": "lane-x", "rev": "r1"}
    out = journal.with_who(e)
    assert out == {**e, "who": "a builder"} and "who" not in e


@pytest.fixture()
def vault(tmp_path, monkeypatch):
    from plangraph import service
    d = tmp_path / "vault"
    (d / "P").mkdir(parents=True)
    (d / "P/Plan.md").write_text("---\ntype: plan\nproject: P\n---\n# P\nGoal.\n\n## A\n")
    monkeypatch.setattr(service, "VAULT", d)
    monkeypatch.setenv("PLANGRAPH_JOURNAL_DIR", str(tmp_path / "j"))
    return service


def test_history_and_the_journal_api_say_who(vault, monkeypatch, tmp_path):
    monkeypatch.setattr(journal, "journal_dir", lambda: tmp_path / "j")
    vault.apply("P/Plan.md", [{"op": "add", "parent": "root", "title": "B", "kind": "task"}], actor="lane-1")
    h = journal.history("P/Plan.md")
    assert h and h[0]["actor"] == "lane-1" and h[0]["who"] == "a builder"
    from fastapi.testclient import TestClient
    from plangraph import api
    r = TestClient(api.app).get("/api/journal", params={"path": "P/Plan.md"})
    assert r.status_code == 200
    rows = r.json()
    assert rows and all("who" in x and "actor" in x for x in rows)
    assert rows[0]["who"] == "a builder"


def test_digest_items_say_who(vault, monkeypatch, tmp_path):
    monkeypatch.setattr(journal, "journal_dir", lambda: tmp_path / "j")
    journal.emit("owner.action", "P/Plan.md", "web", "a", action="accept", commit="abc")
    from plangraph import factory
    items = factory.digest("P/Plan.md")["items"]
    assert items and items[0]["by"] == "you" and items[0]["who"] == "You"
