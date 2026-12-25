"""Tests for writing a shared plan: pull the newest text, edit it, push it, then count the change."""
from __future__ import annotations

import hashlib
import json
import subprocess
from contextlib import contextmanager
from pathlib import Path

import pytest

from plangraph import journal, localnotes, model, ops, paths, service, shared
from plangraph.model import sha
from plangraph.ops import Conflict, OpError
from tests import two_people as bench
from tests.two_people import two_people  # noqa: F401  (fixture re-export)

REL = "Shared/app.md"
PLAN_TEXT = """---
type: plan
board: bo-board
workspace: worktrees:dev
---
# Demo plan

## First step
id:: first
status:: next

## Second step
id:: second
status:: next
"""
NEW_TEXT = """---
type: plan
board: bo-board
workspace: worktrees:dev
---
# Demo plan

## First step
id:: first
status:: next

## Second step
id:: second
status:: next

## Third step
id:: third
status:: next
"""


def _put_plan(vault: Path, rel: str = REL, text: str = PLAN_TEXT) -> Path:
    p = vault / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")
    return p


def _write_shared(rel: str = REL, clone: Path | None = None, seen: str | None = None,
                  extra: dict | None = None) -> Path:
    d = paths.state_dir()
    d.mkdir(parents=True, exist_ok=True)
    p = d / shared.STATE_NAME
    data = json.loads(p.read_text(encoding="utf-8")) if p.is_file() else {}
    if extra is not None:
        data[rel] = extra
    else:
        data[rel] = {"url": "https://example.test/repo",
                     "clone": str(clone if clone is not None else d / "clone"),
                     "seen": sha(PLAN_TEXT) if seen is None else seen}
    p.write_text(json.dumps(data), encoding="utf-8")
    shared._STATE_CACHE.clear()
    return p


@pytest.fixture(autouse=True)
def _machine_state(tmp_path, monkeypatch):
    vault = tmp_path / "vault"
    vault.mkdir()
    clone = tmp_path / "clone"
    clone.mkdir()
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("PLANGRAPH_JOURNAL_DIR", str(tmp_path / "journal"))
    monkeypatch.setenv("PLANGRAPH_VAULT", str(vault))
    monkeypatch.setattr(service, "VAULT", vault)
    shared._STATE_CACHE.clear()
    journal._ENTRY_CACHE.clear()
    service._VIEW_CACHE.clear()
    yield tmp_path
    shared._STATE_CACHE.clear()
    journal._ENTRY_CACHE.clear()
    service._VIEW_CACHE.clear()


@pytest.fixture
def shared_plan(_machine_state):
    """A vault with one shared plan and a shared record whose clone folder is present."""
    vault = service.VAULT
    p = _put_plan(vault)
    clone = _machine_state / "clone"
    _write_shared(clone=clone)
    return vault, p, clone


# ---------------------------------------------------------------- the write path, with spies

def test_shared_write_locks_pulls_edits_pushes_and_only_then_journals_and_draws(shared_plan, monkeypatch):
    vault, p, _clone = shared_plan
    events = []
    real_locked = shared.locked

    @contextmanager
    def locked(rel):
        events.append("lock")
        with real_locked(rel):
            yield
        events.append("unlock")

    monkeypatch.setattr(shared, "locked", locked)
    monkeypatch.setattr(shared, "pull", lambda rel: events.append("pull"))

    pushed = {}

    def fake_push(rel, text, message):
        events.append("push")
        pushed.update(rel=rel, text=text, message=message)
        return True

    monkeypatch.setattr(shared, "push", fake_push)
    monkeypatch.setattr(journal, "record", lambda *a, **k: events.append("journal"))
    monkeypatch.setattr(service, "refresh_canvas", lambda rel: events.append("canvas"))
    monkeypatch.setattr(service, "_push_wait", lambda: events.append("wait"))

    res = service.apply(REL, [{"op": "status", "node": "first", "value": "active", "reason": "Start first"}])

    assert events == ["lock", "pull", "push", "journal", "canvas", "unlock"]
    assert pushed["rel"] == REL
    assert "status:: active" in pushed["text"] and "status:: next" in pushed["text"]
    assert pushed["message"] == "Start first"
    assert res["written"] == [REL]
    assert p.read_text(encoding="utf-8") == pushed["text"]


def test_shared_commit_message_falls_back_to_a_plain_one_line_summary(shared_plan, monkeypatch):
    monkeypatch.setattr(shared, "pull", lambda rel: False)
    messages = []

    def fake_push(rel, text, message):
        messages.append(message)
        return True

    monkeypatch.setattr(shared, "push", fake_push)
    monkeypatch.setattr(journal, "record", lambda *a, **k: None)
    monkeypatch.setattr(service, "refresh_canvas", lambda rel: None)

    service.apply(REL, [{"op": "status", "node": "first", "value": "active"},
                        {"op": "set", "node": "second", "field": "size", "value": "S"}])
    assert len(messages) == 1
    msg = messages[0]
    assert msg and "\n" not in msg
    assert "first" in msg and "second" in msg


def test_local_notes_only_batch_does_not_fetch_or_push(shared_plan, monkeypatch):
    vault, p, _clone = shared_plan

    def no_network(*_a, **_k):
        raise AssertionError("a local-notes batch must not fetch or push")

    monkeypatch.setattr(shared, "pull", no_network)
    monkeypatch.setattr(shared, "push", no_network)

    res = service.apply(REL, [
        {"op": "set", "node": "first", "field": "card", "value": "t_alice"},
        {"op": "set", "node": "first", "field": "worktree", "value": "/srv/alice/wt/first"},
        {"op": "meta", "field": "board", "value": "alice-board"},
    ])

    assert res["written"] == []
    assert p.read_text(encoding="utf-8") == PLAN_TEXT
    assert localnotes.load(REL)["nodes"]["first"] == {"card": "t_alice", "worktree": "/srv/alice/wt/first"}
    assert localnotes.load(REL)["meta"]["board"] == "alice-board"


def test_local_notes_are_written_only_after_the_push_lands(shared_plan, monkeypatch):
    _vault, p, _clone = shared_plan
    localnotes.set_node(REL, "first", "card", "t_old")
    seen_in_push = {}

    monkeypatch.setattr(shared, "pull", lambda rel: False)

    def fake_push(rel, text, message):
        seen_in_push["text"] = text
        seen_in_push["notes"] = localnotes.load(REL)
        return True

    monkeypatch.setattr(shared, "push", fake_push)
    monkeypatch.setattr(journal, "record", lambda *a, **k: None)
    monkeypatch.setattr(service, "refresh_canvas", lambda rel: None)

    service.apply(REL, [
        {"op": "set", "node": "first", "field": "card", "value": "t_new"},
        {"op": "rename", "node": "first", "title": "First step", "id": "renamed"},
    ])

    assert "id:: renamed" in seen_in_push["text"]
    assert seen_in_push["notes"]["nodes"] == {"first": {"card": "t_old"}}
    assert localnotes.load(REL)["nodes"] == {"renamed": {"card": "t_new"}}
    assert "id:: renamed" in p.read_text(encoding="utf-8")


# ---------------------------------------------------------------- retries, base hashes, offline

def test_when_push_returns_false_the_remote_text_is_put_back_and_the_edit_runs_again(shared_plan, monkeypatch):
    vault, p, _clone = shared_plan
    pull_calls = []
    push_calls = []
    waits = []
    restored_before_second_pull = {}

    def fake_pull(rel):
        pull_calls.append(rel)
        if len(pull_calls) == 2:
            restored_before_second_pull["text"] = p.read_text(encoding="utf-8")
            p.write_text(NEW_TEXT, encoding="utf-8")
        return False

    def fake_push(rel, text, message):
        push_calls.append(text)
        return len(push_calls) > 1

    monkeypatch.setattr(shared, "pull", fake_pull)
    monkeypatch.setattr(shared, "push", fake_push)
    monkeypatch.setattr(service, "_push_wait", lambda: waits.append(1))
    monkeypatch.setattr(journal, "record", lambda *a, **k: None)
    monkeypatch.setattr(service, "refresh_canvas", lambda rel: None)

    service.apply(REL, [{"op": "remove", "node": "second"}])

    assert len(pull_calls) == 2 and len(push_calls) == 2 and len(waits) == 1
    assert restored_before_second_pull["text"] == PLAN_TEXT
    assert "## First step" in push_calls[0] and "## Third step" not in push_calls[0]
    assert "## Second step" not in push_calls[0]
    assert "## Third step" in push_calls[1] and "## Second step" not in push_calls[1]
    text = p.read_text(encoding="utf-8")
    assert "## Third step" in text and "## Second step" not in text


def test_after_eight_lost_races_the_batch_is_refused_and_nothing_is_left_half_written(shared_plan, monkeypatch):
    _vault, p, _clone = shared_plan
    localnotes.set_node(REL, "first", "card", "t_old")
    push_calls, waits, journals, canvases = [], [], [], []
    seen_in_push = []

    monkeypatch.setattr(shared, "pull", lambda rel: False)

    def fake_push(rel, text, message):
        push_calls.append(text)
        seen_in_push.append(localnotes.load(REL))
        return False

    monkeypatch.setattr(shared, "push", fake_push)
    monkeypatch.setattr(service, "_push_wait", lambda: waits.append(1))
    monkeypatch.setattr(journal, "record", lambda *a, **k: journals.append(1))
    monkeypatch.setattr(service, "refresh_canvas", lambda rel: canvases.append(1))

    with pytest.raises(OpError) as exc:
        service.apply(REL, [
            {"op": "set", "node": "first", "field": "card", "value": "t_new"},
            {"op": "status", "node": "first", "value": "active"},
        ])

    assert "wasn't made" in str(exc.value)
    assert len(push_calls) == service.SHARED_PUSH_TRIES == 8
    assert len(waits) == 7
    assert all(notes["nodes"] == {"first": {"card": "t_old"}} for notes in seen_in_push)
    assert localnotes.load(REL)["nodes"] == {"first": {"card": "t_old"}}
    assert p.read_text(encoding="utf-8") == PLAN_TEXT
    assert journals == [] and canvases == []
    assert not list(p.parent.glob(".pg-*.tmp"))


def test_offline_on_pull_refuses_the_change_with_the_plain_sentence(shared_plan, monkeypatch):
    _vault, p, _clone = shared_plan
    localnotes.set_node(REL, "first", "card", "t_old")
    calls = []

    def offline(rel):
        raise shared.Offline("GitHub can't be reached, so the plan couldn't be synced.")

    monkeypatch.setattr(shared, "pull", offline)
    monkeypatch.setattr(shared, "push", lambda *a, **k: calls.append("push") or True)
    monkeypatch.setattr(journal, "record", lambda *a, **k: calls.append("journal"))
    monkeypatch.setattr(service, "refresh_canvas", lambda rel: calls.append("canvas"))

    with pytest.raises(OpError) as exc:
        service.apply(REL, [{"op": "status", "node": "first", "value": "active"}])

    assert str(exc.value) == "GitHub can't be reached, so this change wasn't made. The plan is as it was."
    assert calls == []
    assert p.read_text(encoding="utf-8") == PLAN_TEXT
    assert localnotes.load(REL)["nodes"] == {"first": {"card": "t_old"}}


def test_offline_on_push_restores_the_plan_file_and_leaves_the_notes_untouched(shared_plan, monkeypatch):
    _vault, p, _clone = shared_plan
    localnotes.set_node(REL, "first", "card", "t_old")
    calls = []
    monkeypatch.setattr(shared, "pull", lambda rel: False)

    def offline(rel, text, message):
        raise shared.Offline("GitHub can't be reached, so the plan couldn't be synced.")

    monkeypatch.setattr(shared, "push", offline)
    monkeypatch.setattr(journal, "record", lambda *a, **k: calls.append("journal"))
    monkeypatch.setattr(service, "refresh_canvas", lambda rel: calls.append("canvas"))

    with pytest.raises(OpError) as exc:
        service.apply(REL, [
            {"op": "set", "node": "first", "field": "card", "value": "t_new"},
            {"op": "status", "node": "first", "value": "active"},
        ])

    assert str(exc.value) == "GitHub can't be reached, so this change wasn't made. The plan is as it was."
    assert calls == []
    assert p.read_text(encoding="utf-8") == PLAN_TEXT
    assert localnotes.load(REL)["nodes"] == {"first": {"card": "t_old"}}
    assert not list(p.parent.glob(".pg-*.tmp"))


CLASH_END = "Nothing was saved. Look at it, then send your change again if you still want it."


def test_base_hash_is_checked_against_the_freshly_pulled_file(shared_plan, monkeypatch):
    _vault, p, _clone = shared_plan
    old_base = {REL: sha(PLAN_TEXT)}
    new_base = {REL: sha(NEW_TEXT)}
    pushed = []
    remote = {"text": NEW_TEXT}

    def fake_pull(rel):
        p.write_text(remote["text"], encoding="utf-8")
        return True

    monkeypatch.setattr(shared, "pull", fake_pull)
    monkeypatch.setattr(shared, "push", lambda rel, text, msg: pushed.append(text) or True)
    monkeypatch.setattr(journal, "record", lambda *a, **k: None)
    monkeypatch.setattr(service, "refresh_canvas", lambda rel: None)

    # The screen was behind, but the pull only added another task: the edit lands on the pulled text.
    res = service.apply(REL, [{"op": "status", "node": "first", "value": "active"}], base=old_base)
    assert res["written"] == [REL]
    assert len(pushed) == 1
    assert "status:: active" in pushed[0] and "## Third step" in pushed[0]
    assert p.read_text(encoding="utf-8") == pushed[0]

    # A screen that saw the pulled text is accepted even though the disk was behind before the pull.
    res = service.apply(REL, [{"op": "status", "node": "second", "value": "active"}], base=new_base)
    assert res["written"] == [REL]
    assert len(pushed) == 2 and "status:: active" in pushed[1]

    # A pull that changed the task the screen edits is a clash: nothing is written and nothing is pushed.
    clashed = NEW_TEXT.replace("id:: first\nstatus:: next", "id:: first\nstatus:: done")
    p.write_text(PLAN_TEXT, encoding="utf-8")
    remote["text"] = clashed
    with pytest.raises(Conflict) as exc:
        service.apply(REL, [{"op": "status", "node": "first", "value": "active"}], base=old_base)
    assert str(exc.value) == (
        'First step changed since you read it: its status is now "done". ' + CLASH_END)
    assert len(pushed) == 2
    assert p.read_text(encoding="utf-8") == clashed


def test_a_base_hash_that_goes_stale_on_a_retry_asks_the_person_to_reload(shared_plan, monkeypatch):
    _vault, p, _clone = shared_plan
    pulls, pushes = [], []
    clashed = PLAN_TEXT.replace("id:: first\nstatus:: next", "id:: first\nstatus:: done")

    def fake_pull(rel):
        pulls.append(1)
        if len(pulls) == 2:
            p.write_text(clashed, encoding="utf-8")
        return False

    monkeypatch.setattr(shared, "pull", fake_pull)
    monkeypatch.setattr(shared, "push", lambda rel, text, msg: pushes.append(text) or False)
    monkeypatch.setattr(service, "_push_wait", lambda: None)
    monkeypatch.setattr(journal, "record", lambda *a, **k: None)
    monkeypatch.setattr(service, "refresh_canvas", lambda rel: None)

    with pytest.raises(Conflict) as exc:
        service.apply(REL, [{"op": "status", "node": "first", "value": "active"}],
                      base={REL: sha(PLAN_TEXT)})
    assert str(exc.value) == (
        'First step changed since you read it: its status is now "done". ' + CLASH_END)
    assert len(pulls) == 2
    assert len(pushes) == 1          # only the first try, which lost the race; the clash stopped the retry
    assert "status:: active" in pushes[0]
    assert p.read_text(encoding="utf-8") == clashed   # the clash wrote nothing of its own


# ---------------------------------------------------------------- cross-plan moves and merges

def test_cross_plan_move_or_merge_from_a_shared_plan_is_refused(shared_plan, monkeypatch):
    vault, p, _clone = shared_plan
    other = _put_plan(vault, "Projects/Other.md", "---\ntype: plan\n---\n# Other\n\n## Inbox\nid:: inbox\n")
    calls = []
    monkeypatch.setattr(shared, "pull", lambda rel: calls.append("pull"))
    monkeypatch.setattr(shared, "push", lambda *a, **k: calls.append("push") or True)

    for ops_ in ([{"op": "move", "node": "first", "parent": "inbox", "into": "Projects/Other.md"}],
                 [{"op": "merge", "into": "Projects/Other.md", "parent": "inbox"}]):
        with pytest.raises(OpError) as exc:
            service.apply(REL, ops_)
        assert "the other file would skip pull and push" in str(exc.value)
        assert calls == []
        assert p.read_text(encoding="utf-8") == PLAN_TEXT
        assert "## First step" not in other.read_text(encoding="utf-8")


def test_cross_plan_move_or_merge_into_a_shared_plan_is_refused(tmp_path, monkeypatch):
    vault = service.VAULT
    plain = _put_plan(vault, "Projects/Plain.md", PLAN_TEXT)
    other = _put_plan(vault, "Shared/Target.md", "---\ntype: plan\n---\n# Target\n\n## Inbox\nid:: inbox\n")
    clone = tmp_path / "target-clone"
    clone.mkdir()
    _write_shared(rel="Shared/Target.md", clone=clone, extra={
        "url": "https://example.test/target", "clone": str(clone), "seen": sha(other.read_text(encoding="utf-8"))})
    calls = []
    monkeypatch.setattr(shared, "pull", lambda rel: calls.append("pull"))
    monkeypatch.setattr(shared, "push", lambda *a, **k: calls.append("push") or True)

    with pytest.raises(OpError) as exc:
        service.apply("Projects/Plain.md",
                      [{"op": "move", "node": "first", "parent": "inbox", "into": "Shared/Target.md"}])
    assert "the other file would skip pull and push" in str(exc.value)
    assert calls == []
    assert plain.read_text(encoding="utf-8") == PLAN_TEXT


def test_move_within_a_shared_plan_is_still_allowed(shared_plan, monkeypatch):
    _vault, p, _clone = shared_plan
    monkeypatch.setattr(shared, "pull", lambda rel: False)
    pushed = []
    monkeypatch.setattr(shared, "push", lambda rel, text, msg: pushed.append(text) or True)
    monkeypatch.setattr(journal, "record", lambda *a, **k: None)
    monkeypatch.setattr(service, "refresh_canvas", lambda rel: None)

    service.apply(REL, [{"op": "move", "node": "second", "parent": "root"}])
    assert len(pushed) == 1
    assert "## Second step" in p.read_text(encoding="utf-8")


# ---------------------------------------------------------------- a clone that is gone, and cross-plan undo

def test_a_shared_plan_whose_clone_folder_is_gone_refuses_the_write(tmp_path, monkeypatch):
    vault = service.VAULT
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    p = _put_plan(vault)
    url = "https://example.test/repo"
    clone = shared._clone_dir(url)
    assert not clone.exists()
    _write_shared(rel=REL, extra={"url": url, "clone": str(clone), "seen": sha(PLAN_TEXT)})
    localnotes.set_node(REL, "first", "card", "t_old")
    calls = []
    monkeypatch.setattr(shared, "pull", lambda rel: calls.append("pull"))
    monkeypatch.setattr(shared, "push", lambda *a, **k: calls.append("push") or True)

    with pytest.raises(OpError) as exc:
        service.apply(REL, [
            {"op": "set", "node": "first", "field": "card", "value": "t_new"},
            {"op": "status", "node": "first", "value": "active"},
        ])

    assert str(exc.value) == f"The shared copy of {REL} is missing from this computer, so this change wasn't made."
    assert calls == []
    assert p.read_text(encoding="utf-8") == PLAN_TEXT
    assert localnotes.load(REL)["nodes"] == {"first": {"card": "t_old"}}
    assert not list(p.parent.glob(".pg-*.tmp"))

    # A batch that only changes this machine's notes needs no clone, so it still goes through.
    res = service.apply(REL, [{"op": "set", "node": "first", "field": "card", "value": "t_new"}])
    assert res["written"] == []
    assert localnotes.load(REL)["nodes"]["first"]["card"] == "t_new"
    assert calls == [] and p.read_text(encoding="utf-8") == PLAN_TEXT


def test_a_cross_plan_move_into_a_shared_plan_whose_clone_is_gone_is_refused(tmp_path, monkeypatch):
    vault = service.VAULT
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    plain = _put_plan(vault, "Projects/Plain.md", PLAN_TEXT)
    target = _put_plan(vault, "Shared/Target.md", "---\ntype: plan\n---\n# Target\n\n## Inbox\nid:: inbox\n")
    url = "https://example.test/target"
    clone = shared._clone_dir(url)
    assert not clone.exists()
    _write_shared(rel="Shared/Target.md", extra={
        "url": url, "clone": str(clone), "seen": sha(target.read_text(encoding="utf-8"))})
    calls = []
    monkeypatch.setattr(shared, "pull", lambda rel: calls.append("pull"))
    monkeypatch.setattr(shared, "push", lambda *a, **k: calls.append("push") or True)

    with pytest.raises(OpError) as exc:
        service.apply("Projects/Plain.md",
                      [{"op": "move", "node": "first", "parent": "inbox", "into": "Shared/Target.md"}])

    assert "the other file would skip pull and push" in str(exc.value)
    assert calls == []
    assert plain.read_text(encoding="utf-8") == PLAN_TEXT
    assert "## First step" not in target.read_text(encoding="utf-8")


def test_undo_of_a_cross_plan_revision_that_writes_a_shared_plan_is_refused(tmp_path, monkeypatch):
    vault = service.VAULT
    a = _put_plan(vault, "Projects/A.md", PLAN_TEXT)
    t = _put_plan(vault, "Shared/T.md", "---\ntype: plan\n---\n# Target\n\n## Inbox\nid:: inbox\n")
    res = service.apply("Projects/A.md",
                        [{"op": "move", "node": "first", "parent": "inbox", "into": "Shared/T.md"}])
    a_after = a.read_text(encoding="utf-8")
    t_after = t.read_text(encoding="utf-8")
    assert "## First step" in t_after and "## First step" not in a_after

    clone = tmp_path / "clone"
    _write_shared(rel="Shared/T.md", extra={
        "url": "https://example.test/repo", "clone": str(clone), "seen": sha(t_after)})
    calls = []
    monkeypatch.setattr(shared, "pull", lambda rel: calls.append("pull"))
    monkeypatch.setattr(shared, "push", lambda *a, **k: calls.append("push") or True)

    with pytest.raises(OpError) as exc:
        service.apply("Projects/A.md", [{"op": "undo", "rev": res["revision"]}])

    assert "the other file would skip pull and push" in str(exc.value)
    assert calls == []
    assert a.read_text(encoding="utf-8") == a_after
    assert t.read_text(encoding="utf-8") == t_after


def test_undo_with_the_shared_plan_as_the_primary_plan_is_refused(tmp_path, monkeypatch):
    vault = service.VAULT
    t = _put_plan(vault, "Shared/T.md", PLAN_TEXT)
    b = _put_plan(vault, "Projects/B.md", "---\ntype: plan\n---\n# B\n\n## Inbox\nid:: inbox\n")
    res = service.apply("Shared/T.md",
                        [{"op": "move", "node": "first", "parent": "inbox", "into": "Projects/B.md"}])
    t_after = t.read_text(encoding="utf-8")
    b_after = b.read_text(encoding="utf-8")
    assert "## First step" in b_after and "## First step" not in t_after

    clone = tmp_path / "clone"
    _write_shared(rel="Shared/T.md", extra={
        "url": "https://example.test/repo", "clone": str(clone), "seen": sha(t_after)})
    calls = []
    monkeypatch.setattr(shared, "pull", lambda rel: calls.append("pull"))
    monkeypatch.setattr(shared, "push", lambda *a, **k: calls.append("push") or True)

    with pytest.raises(OpError) as exc:
        service.apply("Shared/T.md", [{"op": "undo", "rev": res["revision"]}])

    assert "the other file would skip pull and push" in str(exc.value)
    assert calls == []
    assert t.read_text(encoding="utf-8") == t_after
    assert b.read_text(encoding="utf-8") == b_after


def test_undo_inside_a_shared_plan_still_pulls_and_pushes(shared_plan, monkeypatch):
    _vault, p, _clone = shared_plan
    pulled, pushed = [], []
    monkeypatch.setattr(shared, "pull", lambda rel: pulled.append(rel) or False)
    monkeypatch.setattr(shared, "push", lambda rel, text, message: pushed.append(text) or True)
    monkeypatch.setattr(service, "refresh_canvas", lambda rel: None)

    res = service.apply(REL, [{"op": "status", "node": "first", "value": "active"}])
    assert "status:: active" in p.read_text(encoding="utf-8")

    service.apply(REL, [{"op": "undo", "rev": res["revision"]}])
    assert "status:: active" not in p.read_text(encoding="utf-8")
    assert "status:: next" in p.read_text(encoding="utf-8")
    assert len(pulled) == 2 and len(pushed) == 2


# ---------------------------------------------------------------- a damaged shared.json

@pytest.mark.parametrize("body", ["{not json", "[]", "null", '"text"', ""])
def test_damaged_shared_json_never_reads_as_nothing_shared(body, _machine_state, monkeypatch):
    vault = service.VAULT
    p = _put_plan(vault)
    state = paths.state_dir() / shared.STATE_NAME
    state.parent.mkdir(parents=True, exist_ok=True)
    state.write_text(body, encoding="utf-8")
    shared._STATE_CACHE.clear()
    before = state.read_bytes()
    plain = _put_plan(vault, "Projects/Plain.md", "---\ntype: plan\n---\n# Plain\n\n## Do it\nid:: do\nstatus:: next\n")

    msg = "The list of shared plans on this computer is damaged, so nothing was changed."
    for call in (lambda: shared.entry(REL), shared._state, shared._read_state,
                 lambda: shared._update(REL, seen="x"), lambda: shared.register(REL, "https://example.test/repo"),
                 lambda: shared.pull(REL), lambda: model.load_plan(vault, REL),
                 lambda: service.apply(REL, [{"op": "status", "node": "first", "value": "active"}])):
        with pytest.raises(OpError) as exc:
            call()
        assert msg in str(exc.value)
        assert str(state) in str(exc.value)
    assert state.read_bytes() == before
    assert p.read_text(encoding="utf-8") == PLAN_TEXT
    assert not (paths.data_dir() / "shared").exists() or not list((paths.data_dir() / "shared").glob("*/"))

    # Plans outside Shared/ that were never shared keep loading and writing normally.
    assert shared.entry("Projects/Plain.md") is None
    plan = model.load_plan(vault, "Projects/Plain.md")
    assert "do" in plan.nodes
    res = service.apply("Projects/Plain.md", [{"op": "status", "node": "do", "value": "active"}])
    assert res["written"] == ["Projects/Plain.md"]
    assert "status:: active" in plain.read_text(encoding="utf-8")
    assert state.read_bytes() == before


def test_shared_json_that_is_a_directory_is_damaged(_machine_state):
    vault = service.VAULT
    _put_plan(vault)
    state = paths.state_dir() / shared.STATE_NAME
    state.parent.mkdir(parents=True, exist_ok=True)
    state.mkdir()
    shared._STATE_CACHE.clear()

    with pytest.raises(OpError) as exc:
        shared.entry(REL)
    assert "The list of shared plans on this computer is damaged, so nothing was changed." in str(exc.value)
    assert str(state) in str(exc.value)


def test_a_missing_shared_json_still_means_nothing_is_shared(_machine_state):
    vault = service.VAULT
    _put_plan(vault)
    assert not (paths.state_dir() / shared.STATE_NAME).exists()
    assert shared.entry(REL) is None
    assert shared._state() == {}
    assert shared._read_state() == {}


def test_stale_cached_state_is_dropped_when_the_file_is_damaged(_machine_state):
    vault = service.VAULT
    _put_plan(vault)
    state = _write_shared(clone=_machine_state / "clone")
    assert shared.entry(REL) is not None
    state.write_text("{broken", encoding="utf-8")
    shared._STATE_CACHE.clear()
    with pytest.raises(OpError):
        shared.entry(REL)


# ---------------------------------------------------------------- real git: two people, one plan

def _git(cwd: Path, *args: str, env: dict[str, str] | None = None) -> str:
    r = subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=True, env=env, timeout=120)
    assert r.returncode == 0, f"git {' '.join(args)} failed in {cwd}:\n{r.stderr}"
    return r.stdout.strip()


def _seed_plan(origin: Path, tmp_path: Path, text: str = PLAN_TEXT) -> None:
    home = tmp_path / "seed-home"
    home.mkdir(exist_ok=True)
    env = bench._setup_env(home)
    seed = tmp_path / "plan-seed"
    _git(tmp_path, "clone", "-q", str(origin), str(seed), env=env)
    _git(seed, "checkout", "-q", "--orphan", shared.BRANCH, env=env)
    _git(seed, "rm", "-qrf", ".", env=env)
    (seed / shared.FILE).write_text(text, encoding="utf-8")
    _git(seed, "add", shared.FILE, env=env)
    _git(seed, "-c", "user.name=seed", "-c", "user.email=seed@example.com",
         "commit", "-qm", "Start the plan", env=env)
    _git(seed, "push", "-q", "origin", f"{shared.BRANCH}:{shared.BRANCH}", env=env)


@pytest.fixture
def bench_plan(two_people, tmp_path):  # noqa: F811
    alice, bo, origin = two_people
    _seed_plan(origin, tmp_path)
    return alice, bo, origin


def _open(person, origin, rel: str = REL, text: str = PLAN_TEXT):
    out = person.run(
        "from plangraph import shared\n"
        f"s = shared.register({rel!r}, {str(origin)!r})\n"
        "print(s.clone)\n"
    ).strip()
    _put_plan(person.vault, rel, text)
    return out


def _apply(person, rel: str = REL, ops_: list[dict] | None = None, base=None) -> dict:
    snippet = (
        "import json\n"
        "from plangraph import service\n"
        f"ops_ = {ops_!r}\n"
        "try:\n"
        f"    r = service.apply({rel!r}, ops_, base={base!r}, actor='cli')\n"
        "    print(json.dumps({'ok': True, 'written': r.get('written'), 'revision': r.get('revision'),"
        " 'base': r.get('base')}))\n"
        "except Exception as e:\n"
        "    print(json.dumps({'ok': False, 'type': type(e).__name__, 'error': str(e)}))\n"
    )
    return json.loads(person.run(snippet).strip().splitlines()[-1])


def _park_other_commit(person, origin, text: str, message: str) -> str:
    snippet = (
        "import os\n"
        "import subprocess\n"
        "from pathlib import Path\n"
        "from plangraph import shared\n"
        f"s = shared.register({REL!r}, {str(origin)!r})\n"
        f"(s.clone / shared.FILE).write_text({text!r}, encoding='utf-8')\n"
        "env = os.environ\n"
        "subprocess.run(['git', '-C', str(s.clone), '-c', 'user.name=bo', '-c', 'user.email=bo@example.com',"
        f" 'commit', '-qam', {message!r}], check=True, env=env)\n"
        "rev = subprocess.run(['git', '-C', str(s.clone), 'rev-parse', 'HEAD'], capture_output=True, text=True,"
        " env=env).stdout.strip()\n"
        "subprocess.run(['git', '-C', str(s.clone), 'push', '-q', 'origin', 'HEAD:refs/heads/other'],"
        " check=True, env=env)\n"
        "print(rev)\n"
    )
    return person.run(snippet).strip()


def test_a_real_shared_apply_pulls_edits_pushes_and_commits_with_the_reason(bench_plan):
    alice, bo, origin = bench_plan
    _open(alice, origin)
    _open(bo, origin)

    res = _apply(alice, ops_=[{"op": "status", "node": "first", "value": "active",
                               "reason": "Start the first step"}])
    assert res["ok"] and res["written"] == [REL]
    text = _git(origin, "show", f"{shared.BRANCH}:{shared.FILE}") + "\n"
    assert "status:: active" in text
    assert _git(origin, "log", "-1", "--format=%s", shared.BRANCH) == "Start the first step"
    assert (alice.vault / REL).read_text(encoding="utf-8") == text
    raw = json.loads((Path(alice.env["XDG_STATE_HOME"]) / "plangraph" / "shared.json").read_text(encoding="utf-8"))
    assert raw[REL]["seen"] == sha(text)

    # Bo's copy is still the old text; his next change pulls Alice's first and lands on top of it.
    res2 = _apply(bo, ops_=[{"op": "status", "node": "second", "value": "active"}])
    assert res2["ok"]
    final = _git(origin, "show", f"{shared.BRANCH}:{shared.FILE}") + "\n"
    assert "status:: active" in final
    assert final.count("status:: active") == 2
    assert _git(origin, "rev-list", "--count", shared.BRANCH) == "3"
    assert _git(origin, "log", "-1", "--format=%s", shared.BRANCH) == "set second to active"


def test_whoever_is_second_sees_the_new_text_or_gets_a_plain_refusal(bench_plan):
    alice, bo, origin = bench_plan
    _open(alice, origin)
    _open(bo, origin)

    # Alice drops the task first.
    res = _apply(alice, ops_=[{"op": "remove", "node": "first", "reason": "Drop first"}])
    assert res["ok"]
    laned = _git(origin, "show", f"{shared.BRANCH}:{shared.FILE}") + "\n"
    assert "## First step" not in laned and "id:: first" not in laned

    # Bo still has the old text with the task in it and tries to rename it.
    res2 = _apply(bo, ops_=[{"op": "rename", "node": "first", "title": "First step", "id": "renamed"}])
    assert not res2["ok"] and res2["type"] == "OpError"
    assert "first" in res2["error"]
    after = _git(origin, "show", f"{shared.BRANCH}:{shared.FILE}") + "\n"
    assert after == laned                         # the dropped task never comes back
    assert "renamed" not in after
    assert (bo.vault / REL).read_text(encoding="utf-8") == after
    assert not list((bo.vault / "Shared").glob(".pg-*.tmp"))


def test_whoever_renames_first_has_the_drop_land_on_the_new_text(bench_plan):
    alice, bo, origin = bench_plan
    _open(alice, origin)
    _open(bo, origin)

    res = _apply(bo, ops_=[{"op": "rename", "node": "first", "title": "First step, retitled"}])
    assert res["ok"]
    assert "First step, retitled" in (_git(origin, "show", f"{shared.BRANCH}:{shared.FILE}") + "\n")

    res2 = _apply(alice, ops_=[{"op": "remove", "node": "first", "reason": "Drop first"}])
    assert res2["ok"]
    final = _git(origin, "show", f"{shared.BRANCH}:{shared.FILE}") + "\n"
    assert "First step" not in final and "id:: first" not in final
    assert "## Second step" in final
    assert _git(origin, "rev-list", "--count", shared.BRANCH) == "3"


def test_a_lost_push_race_is_retried_against_the_new_remote_text(bench_plan, tmp_path):
    alice, bo, origin = bench_plan
    _open(alice, origin)
    bo_text = PLAN_TEXT + "\nA note from bo.\n"
    other = _park_other_commit(bo, origin, bo_text, "Bo's change")

    counter = tmp_path / "hook-calls"
    hook = origin / "hooks" / "pre-receive"
    hook.parent.mkdir(parents=True, exist_ok=True)
    hook.write_text(
        "#!/bin/sh\n"
        "cat >/dev/null\n"
        f"if [ ! -f \"{counter}\" ]; then echo called > \"{counter}\"; "
        f'env -u GIT_QUARANTINE_PATH git -C "{origin}" update-ref "refs/heads/{shared.BRANCH}" "{other}"; fi\n'
        "exit 0\n", encoding="utf-8")
    hook.chmod(0o755)
    try:
        res = _apply(alice, ops_=[{"op": "status", "node": "first", "value": "active"}])
    finally:
        hook.unlink(missing_ok=True)

    assert res["ok"]
    final = _git(origin, "show", f"{shared.BRANCH}:{shared.FILE}") + "\n"
    assert "A note from bo." in final
    assert "status:: active" in final
    assert _git(origin, "rev-list", "--count", shared.BRANCH) == "3"
    assert counter.read_text(encoding="utf-8").strip() == "called"


def test_offline_on_a_real_remote_keeps_the_plan_as_it_was(bench_plan):
    alice, bo, origin = bench_plan
    _open(alice, origin)
    gone = origin.with_name("origin-gone")
    origin.rename(gone)
    try:
        res = _apply(alice, ops_=[{"op": "set", "node": "first", "field": "card", "value": "t_alice"},
                                  {"op": "status", "node": "first", "value": "active"}])
    finally:
        gone.rename(origin)

    assert not res["ok"] and res["type"] == "OpError"
    assert res["error"] == "GitHub can't be reached, so this change wasn't made. The plan is as it was."
    assert (alice.vault / REL).read_text(encoding="utf-8") == PLAN_TEXT
    raw = json.loads((Path(alice.env["XDG_STATE_HOME"]) / "plangraph" / "shared.json").read_text(encoding="utf-8"))
    assert raw[REL]["seen"] == sha(PLAN_TEXT)
    notes_file = Path(alice.env["XDG_STATE_HOME"]) / "plangraph" / "shared" / (
        hashlib.sha1(REL.encode("utf-8")).hexdigest()[:12] + ".json")
    assert not notes_file.exists() or "card" not in notes_file.read_text(encoding="utf-8")
    assert _git(origin, "rev-list", "--count", shared.BRANCH) == "1"
