"""Tests for plangraph.localnotes: a shared plan keeps per-machine notes beside the file."""
from __future__ import annotations

import hashlib
import json
import threading
from pathlib import Path

import pytest

from plangraph import localnotes, model, paths, service, shared

REL = "Shared/app.md"
PLAN_TEXT = """---
type: plan
repo: /srv/bo/code/app
repo_host: bo-host
board: bo-board
workspace: worktrees:dev
land: python land.py
test: pytest
setup: ./setup.sh
rebuild: make
generated: gen
custom: keep-me
---
# Demo plan

Goal text.

## First step
id:: first
status:: next
card:: t_bo_card
worktree:: /srv/bo/worktrees/first
branch:: feat/first
custom:: keep-node
"""


@pytest.fixture(autouse=True)
def _machine_state(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    shared._STATE_CACHE.clear()
    yield tmp_path
    shared._STATE_CACHE.clear()


def _put_plan(root: Path, rel: str = REL, text: str = PLAN_TEXT) -> Path:
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")
    return p


def _write_shared(state_dir: Path | None = None, rel: str = REL) -> Path:
    d = state_dir or paths.state_dir()
    d.mkdir(parents=True, exist_ok=True)
    p = d / shared.STATE_NAME
    data = json.loads(p.read_text(encoding="utf-8")) if p.is_file() else {}
    data[rel] = {"url": "https://example.test/repo", "clone": str(d / "clone"), "seen": "abc123"}
    p.write_text(json.dumps(data), encoding="utf-8")
    shared._STATE_CACHE.clear()
    return p


def test_notes_path_is_sha1_prefix_under_state_dir():
    rel = "Projects/Demo plan.md"
    want = paths.state_dir() / "shared" / (hashlib.sha1(rel.encode("utf-8")).hexdigest()[:12] + ".json")
    assert localnotes.notes_path(rel) == want


def test_load_missing_returns_empty_shape_and_writes_nothing():
    assert localnotes.load(REL) == {"meta": {}, "nodes": {}}
    assert not localnotes.notes_path(REL).exists()


def test_set_meta_set_node_delete_and_rename():
    localnotes.set_meta(REL, "repo", " /srv/alice/code/app ")
    localnotes.set_node(REL, "first", "card", "t_alice_card")
    localnotes.set_node(REL, "first", "worktree", "/srv/alice/wt/first")
    got = localnotes.load(REL)
    assert got["meta"] == {"repo": "/srv/alice/code/app"}
    assert got["nodes"] == {"first": {"card": "t_alice_card", "worktree": "/srv/alice/wt/first"}}

    raw = json.loads(localnotes.notes_path(REL).read_text(encoding="utf-8"))
    assert set(raw) == {"meta", "nodes"}
    assert list(localnotes.notes_path(REL).parent.glob(".pg-*.tmp")) == []

    localnotes.set_meta(REL, "repo", "")
    localnotes.set_node(REL, "first", "card", None)
    assert localnotes.load(REL)["meta"] == {}
    assert localnotes.load(REL)["nodes"]["first"] == {"worktree": "/srv/alice/wt/first"}

    localnotes.rename(REL, "first", "renamed")
    got = localnotes.load(REL)
    assert "first" not in got["nodes"]
    assert got["nodes"]["renamed"] == {"worktree": "/srv/alice/wt/first"}

    no_notes_rel = "Shared/never-touched.md"
    localnotes.rename(no_notes_rel, "old", "new")
    assert not localnotes.notes_path(no_notes_rel).exists()


def test_concurrent_writes_all_land_and_leave_valid_json():
    n = 12
    errors: list[BaseException] = []

    def work(i: int) -> None:
        try:
            localnotes.set_node(REL, f"node-{i}", "card", f"t_{i}")
        except BaseException as exc:  # pragma: no cover - surfaced by the assertion below
            errors.append(exc)

    threads = [threading.Thread(target=work, args=(i,)) for i in range(n)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert errors == []
    got = localnotes.load(REL)
    assert got["nodes"] == {f"node-{i}": {"card": f"t_{i}"} for i in range(n)}
    assert list(localnotes.notes_path(REL).parent.glob(".pg-*.tmp")) == []


def test_corrupt_notes_file_reads_as_empty_and_next_write_recovers():
    p = localnotes.notes_path(REL)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("{not json", encoding="utf-8")
    assert localnotes.load(REL) == {"meta": {}, "nodes": {}}
    localnotes.set_meta(REL, "board", "alice-board")
    assert localnotes.load(REL)["meta"] == {"board": "alice-board"}


def test_shared_plan_without_local_notes_ignores_shared_repo_and_card(tmp_path):
    vault = tmp_path / "vault"
    _put_plan(vault)
    _write_shared()
    plan = model.load_plan(vault, REL)

    assert "repo" not in plan.meta
    assert "repo_host" not in plan.meta
    assert "board" not in plan.meta
    assert plan.nodes["first"].f("card") == ""
    assert plan.nodes["first"].f("worktree") == ""
    assert model.effective_repo(plan, "first") == ""
    assert "/srv/bo" not in str(plan.meta)
    assert "/srv/bo" not in plan.nodes["first"].fields


def test_adversarial_shared_plan_uses_alice_local_notes_not_bo_values(tmp_path):
    vault = tmp_path / "vault"
    _put_plan(vault)
    _write_shared()
    localnotes.set_meta(REL, "repo", "/srv/alice/code/app")
    localnotes.set_meta(REL, "repo_host", "alice-host")
    localnotes.set_meta(REL, "board", "alice-board")
    localnotes.set_node(REL, "first", "card", "t_alice_card")
    localnotes.set_node(REL, "first", "worktree", "/srv/alice/wt/first")

    plan = model.load_plan(vault, REL)

    assert plan.meta["repo"] == "/srv/alice/code/app"
    assert plan.meta["repo_host"] == "alice-host"
    assert plan.meta["board"] == "alice-board"
    assert plan.meta["repo"] != "/srv/bo/code/app" and plan.meta["board"] != "bo-board"
    assert not plan.meta["repo"].startswith("/srv/bo")
    assert plan.nodes["first"].f("card") == "t_alice_card"
    assert plan.nodes["first"].f("worktree") == "/srv/alice/wt/first"
    assert model.effective_repo(plan, "first") == "/srv/alice/code/app"


def test_shared_values_and_other_node_fields_stay_shared(tmp_path):
    vault = tmp_path / "vault"
    _put_plan(vault)
    _write_shared()
    localnotes.set_meta(REL, "workspace", "worktrees:other")
    localnotes.set_meta(REL, "extra", "ignored")
    localnotes.set_node(REL, "first", "extra", "ignored")

    plan = model.load_plan(vault, REL)

    assert plan.meta["workspace"] == "worktrees:dev"
    assert plan.meta["land"] == "python land.py"
    assert plan.meta["test"] == "pytest"
    assert plan.meta["setup"] == "./setup.sh"
    assert plan.meta["rebuild"] == "make"
    assert plan.meta["generated"] == "gen"
    assert plan.meta["custom"] == "keep-me"
    assert "extra" not in plan.meta
    assert plan.nodes["first"].f("branch") == "feat/first"
    assert plan.nodes["first"].f("custom") == "keep-node"
    assert "extra" not in plan.nodes["first"].fields


def test_other_things_in_notes_are_not_laid_over(tmp_path):
    vault = tmp_path / "vault"
    _put_plan(vault)
    _write_shared()
    p = localnotes.notes_path(REL)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps({
        "meta": {"repo": "/srv/alice/code/app", "workspace": "worktrees:local", "other": "x", "board": ""},
        "nodes": {"first": {"card": "t_alice_card", "note": "y"}, "ghost": {"card": "t_ghost"}},
    }), encoding="utf-8")

    plan = model.load_plan(vault, REL)

    assert plan.meta["repo"] == "/srv/alice/code/app"
    assert "board" not in plan.meta
    assert "other" not in plan.meta
    assert plan.meta["workspace"] == "worktrees:dev"
    assert plan.nodes["first"].f("card") == "t_alice_card"
    assert "note" not in plan.nodes["first"].fields
    assert "ghost" not in plan.nodes


def test_lay_over_only_changes_a_shared_plan(tmp_path):
    vault = tmp_path / "vault"
    _put_plan(vault)
    localnotes.set_meta(REL, "repo", "/srv/alice/code/app")
    localnotes.set_node(REL, "first", "card", "t_alice_card")

    plan = model.load_plan(vault, REL)
    assert plan.meta["repo"] == "/srv/bo/code/app"
    assert plan.nodes["first"].f("card") == "t_bo_card"

    _write_shared()
    out = localnotes.lay_over(plan)
    assert out is plan
    assert plan.meta["repo"] == "/srv/alice/code/app"
    assert plan.nodes["first"].f("card") == "t_alice_card"


def test_two_machines_do_not_share_local_notes(tmp_path, monkeypatch):
    vault = tmp_path / "vault"
    _put_plan(vault)
    alice_state, bo_state = tmp_path / "alice-state", tmp_path / "bo-state"

    monkeypatch.setenv("XDG_STATE_HOME", str(alice_state))
    _write_shared()
    localnotes.set_meta(REL, "repo", "/srv/alice/code/app")
    localnotes.set_node(REL, "first", "card", "t_alice_card")
    alice_plan = model.load_plan(vault, REL)
    assert alice_plan.meta["repo"] == "/srv/alice/code/app"
    assert alice_plan.nodes["first"].f("card") == "t_alice_card"

    monkeypatch.setenv("XDG_STATE_HOME", str(bo_state))
    _write_shared()
    localnotes.set_meta(REL, "repo", "/srv/bo/code/app")
    localnotes.set_node(REL, "first", "card", "t_bo_card")
    bo_plan = model.load_plan(vault, REL)
    assert bo_plan.meta["repo"] == "/srv/bo/code/app"
    assert bo_plan.nodes["first"].f("card") == "t_bo_card"

    monkeypatch.setenv("XDG_STATE_HOME", str(alice_state))
    shared._STATE_CACHE.clear()
    again = model.load_plan(vault, REL)
    assert again.meta["repo"] == "/srv/alice/code/app"
    assert again.nodes["first"].f("card") == "t_alice_card"


def test_plan_files_stays_the_exact_text_on_disk(tmp_path):
    vault = tmp_path / "vault"
    p = _put_plan(vault)
    _write_shared()
    localnotes.set_meta(REL, "repo", "/srv/alice/code/app")
    localnotes.set_node(REL, "first", "card", "t_alice_card")
    localnotes.set_node(REL, "first", "worktree", "/srv/alice/wt/first")

    plan = model.load_plan(vault, REL)

    assert plan.files[REL] == PLAN_TEXT
    assert plan.file_hashes()[REL] == model.sha(p.read_text(encoding="utf-8"))
    assert "/srv/alice/code/app" not in plan.files[REL]
    assert "t_alice_card" not in plan.files[REL]


def test_view_key_changes_when_only_local_notes_change(tmp_path):
    vault = tmp_path / "vault"
    p = _put_plan(vault)
    files = [REL]
    k0 = service._view_key(REL, files, None, overlays=False)

    localnotes.set_meta(REL, "repo", "/srv/alice/code/app")
    k1 = service._view_key(REL, files, None, overlays=False)
    assert k1 != k0
    assert p.read_text(encoding="utf-8") == PLAN_TEXT

    localnotes.set_meta(REL, "repo", "/srv/alice/other-app")
    k2 = service._view_key(REL, files, None, overlays=False)
    assert k2 != k1

    _write_shared()
    k3 = service._view_key(REL, files, None, overlays=False)
    assert k3 != k2
