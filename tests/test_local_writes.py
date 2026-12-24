"""Tests for edits that change local notes: per-machine values never reach a shared plan file."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from plangraph import journal, localnotes, model, ops, paths, registry, service, shared
from plangraph.ops import OpError, apply_ops

REL = "Shared/app.md"
PLAN_TEXT = """---
type: plan
repo: /srv/bo/code/app
repo_host: bo-host
board: bo-board
workspace: worktrees:dev
---
# Demo plan

Goal text.

## First step
id:: first
status:: next
card:: t_bo_card
worktree:: /srv/bo/worktrees/first
branch:: feat/first
"""


@pytest.fixture(autouse=True)
def _machine_state(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("PLANGRAPH_JOURNAL_DIR", str(tmp_path / "journal"))
    shared._STATE_CACHE.clear()
    journal._ENTRY_CACHE.clear()
    service._VIEW_CACHE.clear()
    yield tmp_path
    shared._STATE_CACHE.clear()
    journal._ENTRY_CACHE.clear()
    service._VIEW_CACHE.clear()


def _put_plan(root: Path, rel: str = REL, text: str = PLAN_TEXT) -> Path:
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")
    return p


def _write_shared(rel: str = REL) -> Path:
    d = paths.state_dir()
    d.mkdir(parents=True, exist_ok=True)
    p = d / shared.STATE_NAME
    data = json.loads(p.read_text(encoding="utf-8")) if p.is_file() else {}
    data[rel] = {"url": "https://example.test/repo", "clone": str(d / "clone"), "seen": "abc123"}
    p.write_text(json.dumps(data), encoding="utf-8")
    shared._STATE_CACHE.clear()
    return p


def test_editor_holds_local_field_changes_until_commit(tmp_path):
    vault = tmp_path / "vault"
    p = _put_plan(vault)
    _write_shared()

    ed = ops.Editor(vault, REL, None)
    ed.set_field("first", "card", "t_alice_card")
    ed.set_field("first", "worktree", "/srv/alice/wt/first")
    assert ed.touched == set()
    assert ed.plan.nodes["first"].f("card") == "t_alice_card"
    assert ed.plan.nodes["first"].f("worktree") == "/srv/alice/wt/first"
    assert not localnotes.notes_path(REL).exists()
    assert p.read_text(encoding="utf-8") == PLAN_TEXT

    res = ed.commit()
    assert res["written"] == []
    assert localnotes.load(REL)["nodes"] == {"first": {"card": "t_alice_card", "worktree": "/srv/alice/wt/first"}}
    assert p.read_text(encoding="utf-8") == PLAN_TEXT


def test_only_local_changes_report_written_empty(tmp_path):
    vault = tmp_path / "vault"
    p = _put_plan(vault)
    _write_shared()

    res = apply_ops(vault, REL, [
        {"op": "set", "node": "first", "field": "card", "value": "t_alice_card"},
        {"op": "set", "node": "first", "field": "worktree", "value": "/srv/alice/wt/first"},
    ])
    assert res["written"] == []
    assert res["diff"] == ""
    assert res["changes"] == []
    assert p.read_text(encoding="utf-8") == PLAN_TEXT
    assert localnotes.load(REL)["nodes"] == {"first": {"card": "t_alice_card", "worktree": "/srv/alice/wt/first"}}
    plan = model.load_plan(vault, REL)
    assert plan.nodes["first"].f("card") == "t_alice_card"
    assert plan.nodes["first"].f("worktree") == "/srv/alice/wt/first"


def test_dry_run_holds_local_changes_without_writing_notes(tmp_path):
    vault = tmp_path / "vault"
    p = _put_plan(vault)
    _write_shared()

    res = apply_ops(vault, REL, [
        {"op": "set", "node": "first", "field": "card", "value": "t_alice_card"},
        {"op": "meta", "field": "board", "value": "alice-board"},
    ], dry_run=True)
    assert res["would_write"] == []
    assert res["changes"] == []
    assert not localnotes.notes_path(REL).exists()
    assert p.read_text(encoding="utf-8") == PLAN_TEXT


def test_failed_batch_leaves_files_and_notes_untouched(tmp_path):
    vault = tmp_path / "vault"
    p = _put_plan(vault)
    _write_shared()

    with pytest.raises(OpError):
        apply_ops(vault, REL, [
            {"op": "set", "node": "first", "field": "status", "value": "active"},
            {"op": "set", "node": "first", "field": "card", "value": "t_alice_card"},
            {"op": "set", "node": "missing", "field": "size", "value": "S"},
        ])
    assert p.read_text(encoding="utf-8") == PLAN_TEXT
    assert not localnotes.notes_path(REL).exists()


def test_local_removal_updates_notes_not_text(tmp_path):
    vault = tmp_path / "vault"
    p = _put_plan(vault)
    _write_shared()
    localnotes.set_node(REL, "first", "card", "t_alice_card")

    res = apply_ops(vault, REL, [{"op": "set", "node": "first", "field": "card", "value": None}])
    assert res["written"] == []
    assert "card" not in localnotes.load(REL)["nodes"].get("first", {})
    assert p.read_text(encoding="utf-8") == PLAN_TEXT
    assert model.load_plan(vault, REL).nodes["first"].f("card") == ""


def test_removing_a_local_key_with_no_note_writes_no_notes_file(tmp_path):
    vault = tmp_path / "vault"
    p = _put_plan(vault)
    _write_shared()

    res = apply_ops(vault, REL, [{"op": "set", "node": "first", "field": "card", "value": ""}])
    assert res["written"] == []
    assert p.read_text(encoding="utf-8") == PLAN_TEXT
    assert not localnotes.notes_path(REL).exists()


def test_set_meta_local_keys_go_to_notes_and_other_keys_stay_shared(tmp_path):
    vault = tmp_path / "vault"
    p = _put_plan(vault)
    _write_shared()

    res = apply_ops(vault, REL, [
        {"op": "meta", "field": "board", "value": "alice-board"},
        {"op": "meta", "field": "repo", "value": "/srv/alice/code/app"},
        {"op": "meta", "field": "workspace", "value": "worktrees:other"},
    ])
    assert res["written"] == [REL]
    text = p.read_text(encoding="utf-8")
    assert "board: bo-board" in text
    assert "repo: /srv/bo/code/app" in text
    assert "workspace: worktrees:other" in text
    assert "alice-board" not in text
    assert "/srv/alice/code/app" not in text
    assert localnotes.load(REL)["meta"] == {"board": "alice-board", "repo": "/srv/alice/code/app"}
    plan = model.load_plan(vault, REL)
    assert plan.meta["board"] == "alice-board"
    assert plan.meta["repo"] == "/srv/alice/code/app"
    assert plan.meta["workspace"] == "worktrees:other"


def test_non_shared_plan_writes_local_keys_to_the_text(tmp_path):
    vault = tmp_path / "vault"
    p = _put_plan(vault)

    res = apply_ops(vault, REL, [
        {"op": "set", "node": "first", "field": "card", "value": "t_plain_card"},
        {"op": "meta", "field": "board", "value": "plain-board"},
    ])
    assert res["written"] == [REL]
    text = p.read_text(encoding="utf-8")
    assert "card:: t_plain_card" in text
    assert "board: plain-board" in text
    assert not localnotes.notes_path(REL).exists()


def test_commit_writes_notes_after_the_plan_file(tmp_path, monkeypatch):
    vault = tmp_path / "vault"
    p = _put_plan(vault)
    _write_shared()
    seen: dict = {}
    real = localnotes._save

    def spy(rel, data):
        seen["text"] = p.read_text(encoding="utf-8")
        return real(rel, data)

    monkeypatch.setattr(localnotes, "_save", spy)
    apply_ops(vault, REL, [
        {"op": "set", "node": "first", "field": "status", "value": "active"},
        {"op": "set", "node": "first", "field": "card", "value": "t_alice_card"},
    ])
    assert "status:: active" in seen["text"]
    assert "status:: next" not in seen["text"]


def test_commit_failure_restores_file_and_leaves_notes(tmp_path, monkeypatch):
    vault = tmp_path / "vault"
    p = _put_plan(vault)
    _write_shared()

    def boom(*_a, **_k):
        raise OSError("disk full")

    monkeypatch.setattr(localnotes, "_save", boom)
    with pytest.raises(OSError):
        apply_ops(vault, REL, [
            {"op": "set", "node": "first", "field": "status", "value": "active"},
            {"op": "set", "node": "first", "field": "card", "value": "t_alice_card"},
        ])
    assert p.read_text(encoding="utf-8") == PLAN_TEXT
    assert not localnotes.notes_path(REL).exists()


def test_reid_moves_local_notes_to_the_new_id(tmp_path):
    vault = tmp_path / "vault"
    p = _put_plan(vault)
    _write_shared()
    localnotes.set_node(REL, "first", "card", "t_alice_card")
    localnotes.set_node(REL, "first", "worktree", "/srv/alice/wt/first")

    res = apply_ops(vault, REL, [{"op": "rename", "node": "first", "title": "First step", "id": "renamed"}])
    notes = localnotes.load(REL)
    assert "first" not in notes["nodes"]
    assert notes["nodes"]["renamed"] == {"card": "t_alice_card", "worktree": "/srv/alice/wt/first"}
    assert "id:: renamed" in p.read_text(encoding="utf-8")
    assert res["written"] == [REL]
    assert model.load_plan(vault, REL).nodes["renamed"].f("card") == "t_alice_card"


def test_reid_carries_a_held_local_value_in_the_same_batch(tmp_path):
    vault = tmp_path / "vault"
    p = _put_plan(vault)
    _write_shared()

    apply_ops(vault, REL, [
        {"op": "set", "node": "first", "field": "card", "value": "t_alice_card"},
        {"op": "rename", "node": "first", "title": "First step", "id": "renamed"},
    ])
    assert localnotes.load(REL)["nodes"] == {"renamed": {"card": "t_alice_card"}}
    assert "t_alice_card" not in p.read_text(encoding="utf-8")


def test_dry_run_rename_leaves_notes_alone(tmp_path):
    vault = tmp_path / "vault"
    _put_plan(vault)
    _write_shared()
    localnotes.set_node(REL, "first", "card", "t_alice_card")

    apply_ops(vault, REL, [{"op": "rename", "node": "first", "title": "First", "id": "renamed"}], dry_run=True)
    assert localnotes.load(REL)["nodes"] == {"first": {"card": "t_alice_card"}}


def test_failed_batch_with_rename_leaves_notes_alone(tmp_path):
    vault = tmp_path / "vault"
    p = _put_plan(vault)
    _write_shared()
    localnotes.set_node(REL, "first", "card", "t_alice_card")

    with pytest.raises(OpError):
        apply_ops(vault, REL, [
            {"op": "rename", "node": "first", "title": "First step", "id": "renamed"},
            {"op": "set", "node": "missing", "field": "size", "value": "S"},
        ])
    assert localnotes.load(REL)["nodes"] == {"first": {"card": "t_alice_card"}}
    assert p.read_text(encoding="utf-8") == PLAN_TEXT


def test_add_with_local_key_keeps_it_out_of_shared_file(tmp_path):
    vault = tmp_path / "vault"
    p = _put_plan(vault)
    _write_shared()

    apply_ops(vault, REL, [{"op": "add", "parent": "first", "title": "Second step",
                            "fields": {"id": "second", "card": "t_second_card", "size": "S"}}])
    text = p.read_text(encoding="utf-8")
    assert "t_second_card" not in text
    assert "size:: S" in text
    assert localnotes.load(REL)["nodes"]["second"] == {"card": "t_second_card"}


def test_dispatch_style_apply_writes_card_and_worktree_to_notes(tmp_path, monkeypatch):
    vault = tmp_path / "vault"
    p = _put_plan(vault)
    _write_shared()
    monkeypatch.setattr(service, "VAULT", vault)

    res = service.apply(REL, [
        {"op": "set", "node": "first", "field": "card", "value": "t_dispatch_card"},
        {"op": "set", "node": "first", "field": "worktree", "value": "/srv/alice/wt/first"},
    ], actor="dispatch")
    assert res["written"] == []
    assert p.read_text(encoding="utf-8") == PLAN_TEXT
    assert localnotes.load(REL)["nodes"]["first"] == {
        "card": "t_dispatch_card", "worktree": "/srv/alice/wt/first"}
    plan = model.load_plan(vault, REL)
    assert plan.nodes["first"].f("card") == "t_dispatch_card"
    assert plan.nodes["first"].f("worktree") == "/srv/alice/wt/first"
    rev = journal.find_revision(REL, res["revision"])
    assert rev["written"] == []
    assert rev["files"] == []


def test_card_and_status_batch_keeps_card_out_of_file_and_undo_restores_status_only(tmp_path, monkeypatch):
    vault = tmp_path / "vault"
    p = _put_plan(vault)
    _write_shared()
    monkeypatch.setattr(service, "VAULT", vault)

    res = service.apply(REL, [
        {"op": "set", "node": "first", "field": "card", "value": "t_batch_card"},
        {"op": "status", "node": "first", "value": "active"},
    ])
    text = p.read_text(encoding="utf-8")
    assert "status:: active" in text
    assert "t_batch_card" not in text
    assert "card:: t_bo_card" in text
    assert localnotes.load(REL)["nodes"]["first"]["card"] == "t_batch_card"

    rev = res["revision"]
    entry = journal.find_revision(REL, rev)
    assert entry["written"] == [REL]
    hunks = [h for g in entry["files"] for h in g["hunks"]]
    after = [ln for h in hunks for ln in h["after"]]
    assert any("status:: active" in ln for ln in after)
    assert not any("t_batch_card" in ln for ln in after)

    journal.undo(REL, rev, actor="cli")
    text = p.read_text(encoding="utf-8")
    assert "status:: next" in text
    assert "status:: active" not in text
    assert "t_batch_card" not in text
    assert localnotes.load(REL)["nodes"]["first"]["card"] == "t_batch_card"
    plan = model.load_plan(vault, REL)
    assert plan.nodes["first"].f("status") == "next"
    assert plan.nodes["first"].f("card") == "t_batch_card"


def test_plan_boards_uses_local_board_for_a_shared_plan(tmp_path):
    vault = tmp_path / "vault"
    (vault / "Projects").mkdir(parents=True)
    (vault / "Projects" / "Mine.md").write_text("---\ntype: plan\ntitle: Mine\n---\n# Mine\n", encoding="utf-8")
    (vault / "Projects" / "Shared.md").write_text(
        "---\ntype: plan\ntitle: Shared\nboard: bo-board\n---\n# Shared\n", encoding="utf-8")
    (vault / "Projects" / "Plain.md").write_text(
        "---\ntype: plan\ntitle: Plain\nboard: plain-board\n---\n# Plain\n", encoding="utf-8")
    rel = "Projects/Shared.md"
    _write_shared(rel=rel)
    localnotes.set_meta(rel, "board", "alice-board")

    got = registry._plan_boards(vault, "Projects/Mine.md")
    assert got == {"alice-board": [rel], "plain-board": ["Projects/Plain.md"]}
    assert "bo-board" not in got


def test_plan_boards_ignores_a_shared_files_board_when_local_notes_have_none(tmp_path):
    vault = tmp_path / "vault"
    (vault / "Projects").mkdir(parents=True)
    (vault / "Projects" / "Mine.md").write_text("---\ntype: plan\ntitle: Mine\n---\n# Mine\n", encoding="utf-8")
    (vault / "Projects" / "Shared.md").write_text(
        "---\ntype: plan\ntitle: Shared\nboard: bo-board\n---\n# Shared\n", encoding="utf-8")
    _write_shared(rel="Projects/Shared.md")

    assert registry._plan_boards(vault, "Projects/Mine.md") == {}


def test_undo_of_reid_moves_notes_back_and_redo_moves_them_forward(tmp_path, monkeypatch):
    vault = tmp_path / "vault"
    p = _put_plan(vault)
    _write_shared()
    monkeypatch.setattr(service, "VAULT", vault)
    localnotes.set_node(REL, "first", "card", "t_alice_card")
    localnotes.set_node(REL, "first", "worktree", "/srv/alice/wt/first")

    res = service.apply(REL, [{"op": "rename", "node": "first", "title": "First step", "id": "renamed"}])
    assert localnotes.load(REL)["nodes"] == {"renamed": {"card": "t_alice_card", "worktree": "/srv/alice/wt/first"}}

    undone = journal.undo(REL, res["revision"], actor="cli")
    text = p.read_text(encoding="utf-8")
    assert "id:: first" in text and "id:: renamed" not in text
    assert localnotes.load(REL)["nodes"] == {"first": {"card": "t_alice_card", "worktree": "/srv/alice/wt/first"}}
    assert model.load_plan(vault, REL).nodes["first"].f("card") == "t_alice_card"

    redone = journal.undo(REL, undone["revision"], actor="cli")
    text = p.read_text(encoding="utf-8")
    assert "id:: renamed" in text and "id:: first" not in text
    assert localnotes.load(REL)["nodes"] == {"renamed": {"card": "t_alice_card", "worktree": "/srv/alice/wt/first"}}
    assert model.load_plan(vault, REL).nodes["renamed"].f("worktree") == "/srv/alice/wt/first"

    # undoing the undo of the undo puts the notes back under the old id again
    journal.undo(REL, redone["revision"], actor="cli")
    assert "id:: first" in p.read_text(encoding="utf-8")
    assert localnotes.load(REL)["nodes"] == {"first": {"card": "t_alice_card", "worktree": "/srv/alice/wt/first"}}


def test_dry_run_undo_of_reid_leaves_notes_alone(tmp_path, monkeypatch):
    vault = tmp_path / "vault"
    p = _put_plan(vault)
    _write_shared()
    monkeypatch.setattr(service, "VAULT", vault)
    localnotes.set_node(REL, "first", "card", "t_alice_card")
    res = service.apply(REL, [{"op": "rename", "node": "first", "title": "First step", "id": "renamed"}])
    text = p.read_text(encoding="utf-8")

    journal.undo(REL, res["revision"], actor="cli", dry_run=True)
    assert p.read_text(encoding="utf-8") == text
    assert localnotes.load(REL)["nodes"] == {"renamed": {"card": "t_alice_card"}}


def test_failed_undo_of_reid_writes_neither_text_nor_notes(tmp_path, monkeypatch):
    vault = tmp_path / "vault"
    p = _put_plan(vault)
    _write_shared()
    monkeypatch.setattr(service, "VAULT", vault)
    localnotes.set_node(REL, "first", "card", "t_alice_card")
    res = service.apply(REL, [{"op": "rename", "node": "first", "title": "First step", "id": "renamed"}])
    text = p.read_text(encoding="utf-8")
    real = ops._write_atomic

    def boom(path, body):
        if Path(path) == p:
            raise OSError("disk full")
        return real(path, body)

    monkeypatch.setattr(ops, "_write_atomic", boom)
    with pytest.raises(OSError):
        journal.undo(REL, res["revision"], actor="cli")
    assert p.read_text(encoding="utf-8") == text
    assert localnotes.load(REL)["nodes"] == {"renamed": {"card": "t_alice_card"}}


def test_undo_of_reid_that_also_changed_status_keeps_card_on_the_old_id(tmp_path, monkeypatch):
    vault = tmp_path / "vault"
    p = _put_plan(vault)
    _write_shared()
    monkeypatch.setattr(service, "VAULT", vault)
    localnotes.set_node(REL, "first", "card", "t_alice_card")

    res = service.apply(REL, [
        {"op": "rename", "node": "first", "title": "First step", "id": "renamed"},
        {"op": "status", "node": "renamed", "value": "active"},
    ])
    assert "status:: active" in p.read_text(encoding="utf-8")
    journal.undo(REL, res["revision"], actor="cli")
    text = p.read_text(encoding="utf-8")
    assert "status:: next" in text and "status:: active" not in text
    assert "card:: t_alice_card" not in text
    assert localnotes.load(REL)["nodes"] == {"first": {"card": "t_alice_card"}}
    node = model.load_plan(vault, REL).nodes["first"]
    assert node.f("card") == "t_alice_card" and node.f("status") == "next"


def test_add_does_not_inherit_notes_left_by_a_removed_node(tmp_path):
    vault = tmp_path / "vault"
    _put_plan(vault)
    _write_shared()
    localnotes.set_node(REL, "first", "card", "t_old_card")

    apply_ops(vault, REL, [{"op": "remove", "node": "first"}])
    assert localnotes.load(REL)["nodes"]["first"]["card"] == "t_old_card"  # kept for undoing the remove

    apply_ops(vault, REL, [{"op": "add", "parent": "root", "title": "Fresh", "fields": {"id": "first"}}])
    assert "card" not in localnotes.load(REL)["nodes"].get("first", {})
    node = model.load_plan(vault, REL).nodes["first"]
    assert node.title == "Fresh" and node.f("card") == ""


def test_add_after_remove_with_a_card_uses_only_the_new_card(tmp_path):
    vault = tmp_path / "vault"
    p = _put_plan(vault)
    _write_shared()
    localnotes.set_node(REL, "first", "card", "t_old_card")
    apply_ops(vault, REL, [{"op": "remove", "node": "first"}])

    apply_ops(vault, REL, [{"op": "add", "parent": "root", "title": "Fresh",
                            "fields": {"id": "first", "card": "t_new_card"}}])
    assert localnotes.load(REL)["nodes"]["first"] == {"card": "t_new_card"}
    text = p.read_text(encoding="utf-8")
    assert "t_new_card" not in text and "t_old_card" not in text


def test_undo_of_remove_restores_the_notes_kept_on_disk(tmp_path, monkeypatch):
    vault = tmp_path / "vault"
    p = _put_plan(vault)
    _write_shared()
    monkeypatch.setattr(service, "VAULT", vault)
    localnotes.set_node(REL, "first", "card", "t_old_card")
    res = service.apply(REL, [{"op": "remove", "node": "first"}])
    assert localnotes.load(REL)["nodes"]["first"]["card"] == "t_old_card"

    journal.undo(REL, res["revision"], actor="cli")
    assert "## First step" in p.read_text(encoding="utf-8")
    assert localnotes.load(REL)["nodes"]["first"]["card"] == "t_old_card"
    assert model.load_plan(vault, REL).nodes["first"].f("card") == "t_old_card"


TWO_TEXT = """---
type: plan
repo: /srv/bo/code/app
board: bo-board
---
# Demo plan

## A step
id:: a
status:: next

## B step
id:: b
status:: next
"""


def test_swap_of_ids_in_one_batch_moves_notes_and_undo_and_redo_put_them_back(tmp_path, monkeypatch):
    vault = tmp_path / "vault"
    _put_plan(vault, text=TWO_TEXT)
    _write_shared()
    monkeypatch.setattr(service, "VAULT", vault)
    localnotes.set_node(REL, "a", "card", "t_a")
    localnotes.set_node(REL, "b", "card", "t_b")

    res = service.apply(REL, [
        {"op": "rename", "node": "a", "title": "A step", "id": "tmp"},
        {"op": "rename", "node": "b", "title": "B step", "id": "a"},
        {"op": "rename", "node": "tmp", "title": "A step", "id": "b"},
    ])
    assert localnotes.load(REL)["nodes"] == {"a": {"card": "t_b"}, "b": {"card": "t_a"}}
    plan = model.load_plan(vault, REL)
    assert plan.nodes["a"].title == "B step" and plan.nodes["a"].f("card") == "t_b"
    assert plan.nodes["b"].title == "A step" and plan.nodes["b"].f("card") == "t_a"

    undone = journal.undo(REL, res["revision"], actor="cli")
    assert localnotes.load(REL)["nodes"] == {"a": {"card": "t_a"}, "b": {"card": "t_b"}}
    plan = model.load_plan(vault, REL)
    assert plan.nodes["a"].title == "A step" and plan.nodes["a"].f("card") == "t_a"
    assert plan.nodes["b"].title == "B step" and plan.nodes["b"].f("card") == "t_b"

    journal.undo(REL, undone["revision"], actor="cli")
    assert localnotes.load(REL)["nodes"] == {"a": {"card": "t_b"}, "b": {"card": "t_a"}}


def test_undo_of_reids_named_by_the_new_title_puts_notes_back(tmp_path, monkeypatch):
    vault = tmp_path / "vault"
    _put_plan(vault, text=TWO_TEXT)
    _write_shared()
    monkeypatch.setattr(service, "VAULT", vault)
    localnotes.set_node(REL, "a", "card", "t_a")
    localnotes.set_node(REL, "b", "card", "t_b")

    res = service.apply(REL, [
        {"op": "rename", "node": "a", "title": "Y", "id": "x"},
        {"op": "rename", "node": "Y", "title": "Y", "id": "y"},
    ])
    assert localnotes.load(REL)["nodes"] == {"y": {"card": "t_a"}, "b": {"card": "t_b"}}

    undone = journal.undo(REL, res["revision"], actor="cli")
    assert localnotes.load(REL)["nodes"] == {"a": {"card": "t_a"}, "b": {"card": "t_b"}}
    plan = model.load_plan(vault, REL)
    assert plan.nodes["a"].title == "A step" and plan.nodes["a"].f("card") == "t_a"
    assert plan.nodes["b"].f("card") == "t_b"

    journal.undo(REL, undone["revision"], actor="cli")
    assert localnotes.load(REL)["nodes"] == {"y": {"card": "t_a"}, "b": {"card": "t_b"}}
    assert model.load_plan(vault, REL).nodes["y"].f("card") == "t_a"


MERGE_SRC = """---
type: plan
repo: /srv/bo/code/app
board: bo-board
---
# Source plan

## A task
id:: a
status:: next

## B task
id:: b
status:: next
"""

MERGE_DST = """---
type: plan
repo: /srv/bo/code/app
board: bo-board
---
# Target plan

## Inbox
id:: inbox
status:: active

## A task
id:: a
status:: next
"""


def test_undo_of_merge_moves_reid_notes_back_and_redo_moves_them_forward(tmp_path, monkeypatch):
    vault = tmp_path / "vault"
    _put_plan(vault, text=MERGE_SRC)
    _put_plan(vault, rel="Shared/target.md", text=MERGE_DST)
    _write_shared()
    monkeypatch.setattr(service, "VAULT", vault)
    localnotes.set_node(REL, "a", "card", "t_a")
    localnotes.set_node(REL, "b", "card", "t_b")

    res = service.apply(REL, [{"op": "merge", "into": "Shared/target.md", "parent": "inbox"}])
    assert localnotes.load(REL)["nodes"] == {"app-a": {"card": "t_a"}, "b": {"card": "t_b"}}
    assert "id:: app-a" in (vault / "Shared/target.md").read_text(encoding="utf-8")

    undone = journal.undo(REL, res["revision"], actor="cli")
    src = model.load_plan(vault, REL)
    assert src.nodes["a"].title == "A task" and src.nodes["a"].f("card") == "t_a"
    assert src.nodes["b"].f("card") == "t_b"
    assert localnotes.load(REL)["nodes"] == {"a": {"card": "t_a"}, "b": {"card": "t_b"}}

    journal.undo(REL, undone["revision"], actor="cli")
    assert localnotes.load(REL)["nodes"] == {"app-a": {"card": "t_a"}, "b": {"card": "t_b"}}
    dst = model.load_plan(vault, "Shared/target.md")
    assert "app-a" in dst.nodes and "a" in dst.nodes  # the target's own a is its own


def test_chain_of_ids_in_one_batch_moves_notes_and_undo_and_redo_put_them_back(tmp_path, monkeypatch):
    vault = tmp_path / "vault"
    _put_plan(vault, text=TWO_TEXT)
    _write_shared()
    monkeypatch.setattr(service, "VAULT", vault)
    localnotes.set_node(REL, "a", "card", "t_a")
    localnotes.set_node(REL, "b", "card", "t_b")

    res = service.apply(REL, [
        {"op": "rename", "node": "b", "title": "B step", "id": "c"},
        {"op": "rename", "node": "a", "title": "A step", "id": "b"},
    ])
    assert localnotes.load(REL)["nodes"] == {"b": {"card": "t_a"}, "c": {"card": "t_b"}}
    plan = model.load_plan(vault, REL)
    assert plan.nodes["b"].f("card") == "t_a" and plan.nodes["c"].f("card") == "t_b"

    undone = journal.undo(REL, res["revision"], actor="cli")
    assert localnotes.load(REL)["nodes"] == {"a": {"card": "t_a"}, "b": {"card": "t_b"}}
    plan = model.load_plan(vault, REL)
    assert plan.nodes["a"].f("card") == "t_a" and plan.nodes["b"].f("card") == "t_b"

    journal.undo(REL, undone["revision"], actor="cli")
    assert localnotes.load(REL)["nodes"] == {"b": {"card": "t_a"}, "c": {"card": "t_b"}}


def test_reusing_a_vacated_id_in_one_batch_does_not_copy_notes(tmp_path, monkeypatch):
    vault = tmp_path / "vault"
    _put_plan(vault, text=TWO_TEXT)
    _write_shared()
    monkeypatch.setattr(service, "VAULT", vault)
    localnotes.set_node(REL, "a", "card", "t_a")

    res = service.apply(REL, [
        {"op": "rename", "node": "a", "title": "A step", "id": "tmp"},
        {"op": "rename", "node": "b", "title": "B step", "id": "a"},
        {"op": "rename", "node": "a", "title": "B step", "id": "c"},
    ])
    assert localnotes.load(REL)["nodes"] == {"tmp": {"card": "t_a"}}
    plan = model.load_plan(vault, REL)
    assert plan.nodes["tmp"].f("card") == "t_a"
    assert plan.nodes["c"].f("card") == ""

    undone = journal.undo(REL, res["revision"], actor="cli")
    assert localnotes.load(REL)["nodes"] == {"a": {"card": "t_a"}}
    plan = model.load_plan(vault, REL)
    assert plan.nodes["a"].f("card") == "t_a" and plan.nodes["b"].f("card") == ""

    journal.undo(REL, undone["revision"], actor="cli")
    assert localnotes.load(REL)["nodes"] == {"tmp": {"card": "t_a"}}


def test_rename_onto_a_removed_nodes_id_does_not_inherit_its_notes(tmp_path):
    vault = tmp_path / "vault"
    _put_plan(vault, text=TWO_TEXT)
    _write_shared()
    localnotes.set_node(REL, "a", "card", "t_old")

    apply_ops(vault, REL, [{"op": "remove", "node": "a"}])
    assert localnotes.load(REL)["nodes"] == {"a": {"card": "t_old"}}
    apply_ops(vault, REL, [{"op": "rename", "node": "b", "title": "B step", "id": "a"}])
    assert localnotes.load(REL)["nodes"] == {}
    node = model.load_plan(vault, REL).nodes["a"]
    assert node.f("card") == ""


def test_commit_keeps_notes_written_by_another_process_during_the_batch(tmp_path):
    vault = tmp_path / "vault"
    _put_plan(vault, text=TWO_TEXT)
    _write_shared()

    ed = ops.Editor(vault, REL, None)
    ed.set_field("a", "card", "t_a")
    localnotes.set_node(REL, "b", "card", "t_b")     # written while this edit is open
    ed.commit()
    assert localnotes.load(REL)["nodes"] == {"a": {"card": "t_a"}, "b": {"card": "t_b"}}
