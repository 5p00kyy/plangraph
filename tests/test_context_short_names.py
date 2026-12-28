"""A project counts as named only when every word of its name, short words and numbers included, is in the goal."""
import json

import pytest

from plangraph import context_sources, journal, service

CFG = {"sources": [{"name": "Projects", "kind": "notes", "path": "Projects"}]}


def _w(v, rel, text):
    f = v / rel
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(text)


@pytest.fixture()
def vault(tmp_path, monkeypatch):
    v = tmp_path
    monkeypatch.setattr(service, "VAULT", v)
    monkeypatch.setenv("PLANGRAPH_JOURNAL_DIR", str(v / "journal"))
    journal.last_error = None
    (v / ".plangraph").mkdir()
    (v / ".plangraph" / "context.json").write_text(json.dumps(CFG))
    _w(v, "Projects/NAS Build/Plan.md",
       "# NAS Build\nNAS build notes: disks, raid, and serving the bakery website from the NAS.")
    _w(v, "Projects/IT Build/Plan.md",
       "# IT Build\nBuild the bakery website and the ordering system.")
    _w(v, "Projects/Next Build/Plan.md",
       "# Next Build\nBuild the bakery website, next step is the menu page.")
    return v


def test_a_short_word_in_a_project_name_has_to_be_in_the_goal(vault):
    # "build" alone is not the name: the goal has to say NAS too, or the project's notes are not read
    bakery = context_sources.gather("Build a bakery website")
    assert "Projects/NAS Build/Plan.md" not in {i["path"] for i in bakery["items"]}
    assert not context_sources.names_project(context_sources.word_stems("Build a bakery website"), "NAS Build")

    assert context_sources.names_project(context_sources.word_stems("Add a disk to the NAS build"), "NAS Build")
    disk = context_sources.gather("Add a disk to the NAS build")
    it = next(i for i in disk["items"] if i["path"] == "Projects/NAS Build/Plan.md")
    assert it["name"] == "NAS Build" and "names the project" in it["why"]


def test_a_number_in_a_project_name_is_needed_too():
    assert context_sources.names_project(context_sources.word_stems("plan the 2026 budget"), "2026 budget")
    assert not context_sources.names_project(context_sources.word_stems("plan the budget"), "2026 budget")
    assert context_sources.names_project(context_sources.word_stems("print a 3D sign"), "3D sign")
    assert not context_sources.names_project(context_sources.word_stems("print a sign"), "3D sign")


def test_generic_names_are_never_named_and_endings_and_capitals_are_ignored():
    assert not context_sources.names_project(context_sources.word_stems("plan the weekend"), "Plan")
    assert not context_sources.names_project(context_sources.word_stems("plan the project notes"), "Project Notes")
    assert context_sources.names_project(context_sources.word_stems("the house is MOVING"), "Move house")
    assert not context_sources.names_project(context_sources.word_stems("move the garden"), "Move house")


def test_function_words_in_a_project_name_are_needed_too(vault):
    # "build" alone does not name "IT Build" or "Next Build": their short words are part of the name
    bakery = context_sources.gather("Build a bakery website")
    paths = {i["path"] for i in bakery["items"]}
    assert "Projects/IT Build/Plan.md" not in paths
    assert "Projects/Next Build/Plan.md" not in paths
    assert not context_sources.names_project(context_sources.word_stems("Build a bakery website"), "IT Build")
    assert not context_sources.names_project(context_sources.word_stems("Build a bakery website"), "Next Build")

    assert context_sources.names_project(context_sources.word_stems("fix it and build the shed"), "IT Build")
    assert context_sources.names_project(context_sources.word_stems("the next build is the kitchen"), "Next Build")
    it_build = context_sources.gather("Add a disk to the IT build")
    assert "Projects/IT Build/Plan.md" in {i["path"] for i in it_build["items"]}


def test_short_words_other_than_nas_are_needed_in_the_goal():
    for name, fake_goal, real_goal in [
        ("US Tax", "Sort out the tax return", "sort out the us tax return"),
        ("Flat A", "Paint the flat", "paint flat a"),
        ("No Dig Garden", "Dig over the garden", "no dig over the garden"),
        ("Off Grid Cabin", "Wire the cabin grid", "wire off grid cabin"),
    ]:
        assert not context_sources.names_project(context_sources.word_stems(fake_goal), name), name
        assert context_sources.names_project(context_sources.word_stems(real_goal), name), name


def test_a_name_of_only_function_words_is_never_named():
    goal = context_sources.word_stems("do it this week and then up to you")
    for name in ("IT", "This Week", "Up To You"):
        assert not context_sources.names_project(goal, name), name
    assert not context_sources.names_project(context_sources.word_stems("it and the of"), "It And The")


def test_terms_still_keeps_only_long_words_for_ranking_notes():
    assert context_sources.terms("Add a disk to the NAS build") == ["disk", "build"]
    assert context_sources.word_stems("Add a disk to the NAS build") == ["add", "a", "disk", "to", "the", "nas", "build"]
