"""`superseded_by:` frontmatter: find_plans flags the plan, Waiting on you skips it, the API carries the field."""
import pytest
from fastapi.testclient import TestClient

from plangraph import api, needs, service
from plangraph.model import find_plans

OPEN_DECISION = "## Pick a name\nid:: name\nkind:: decision\nowner:: you\nstatus:: next\n"


@pytest.fixture()
def vault(tmp_path, monkeypatch):
    monkeypatch.setattr(service, "VAULT", tmp_path)
    (tmp_path / "new.md").write_text(f"---\ntype: plan\ntitle: New plan\n---\n# New plan\n\n{OPEN_DECISION}")
    (tmp_path / "old.md").write_text(f"---\ntype: plan\ntitle: Old plan\nsuperseded_by: new.md\n---\n# Old plan\n\n{OPEN_DECISION}")
    (tmp_path / "linked.md").write_text(f"---\ntype: plan\nsuperseded_by: \"[[new]]\"\n---\n# Linked\n\n{OPEN_DECISION}")
    return tmp_path


@pytest.fixture()
def local():
    return TestClient(api.app, client=("127.0.0.1", 50000))


def test_find_plans_flags_a_superseded_plan(vault):
    by = {p["path"]: p for p in find_plans(vault)}
    assert by["old.md"]["superseded_by"] == "new.md"
    assert by["linked.md"]["superseded_by"] == "new.md"        # a [[wikilink]] resolves to the path
    assert by["new.md"]["superseded_by"] == ""


def test_needs_leaves_out_a_superseded_plan(vault):
    assert {i["plan"] for i in needs.needs()} == {"new.md"}


def test_api_returns_the_field_in_the_list_and_on_the_plan(vault, local):
    by = {p["path"]: p for p in local.get("/api/plans").json()}
    assert by["old.md"]["superseded_by"] == "new.md" and by["new.md"]["superseded_by"] == ""
    assert local.get("/api/plan", params={"path": "old.md"}).json()["superseded_by"] == "new.md"
    assert local.get("/api/plan", params={"path": "new.md"}).json()["superseded_by"] == ""
    assert {i["plan"] for i in local.get("/api/needs").json()} == {"new.md"}
