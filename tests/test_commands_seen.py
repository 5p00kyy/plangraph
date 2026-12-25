"""Changed commands wait for a look on a shared plan.

Covers `taking.commands_changed` (the `{before, after}` pairs that differ from the commands seen when the
task was taken, own edits through `service.apply` on this machine counting as seen, the plan-wide `setup:`
change making every task this person holds wait) and `taking.seen` clearing the wait. Covers
`dispatch.dispatch` refusing such a task with the plain sentence before a working copy is cut, for a send a
person asks for (including a change that arrives on the pull) and for an auto send, and an unshared plan
being left alone. One test runs the whole thing on two machines over real git.
"""
from __future__ import annotations

import json
import os
import subprocess
import time
from pathlib import Path

import pytest

from plangraph import dispatch, journal, localnotes, model, overlays, people, registry, service, settings, shared, taking
from plangraph.model import sha
from tests.two_people import two_people  # noqa: F401  (fixture re-export)

REL = "Shared/app.md"
SENTENCE = "The other person changed the commands this task runs. Look at them, then send it again"

PLAN = """---
type: plan
test: pytest -q plan-test
setup: ./setup.sh
---
# Two people

## First
id:: first
status:: next
accept:: run: pytest -q tests/test_first.py

## Second
id:: second
status:: next
accept:: run: pytest -q tests/test_second.py

## Third
id:: third
status:: next
accept:: run: pytest -q tests/test_third.py
"""

WORKTREE_PLAN = PLAN.replace("type: plan\n", "type: plan\nworkspace: worktrees:master\n")

EMPTY_PLAN = """---
type: plan
---
# Empty plan

## First
id:: first
status:: next
"""

TWO_PLAN = """---
type: plan
test: pytest -q plan-test
setup: ./setup.sh
---
# Shared plan

## First task
id:: first
status:: next
accept:: run: pytest -q tests/test_first.py

## Second task
id:: second
status:: next
accept:: run: pytest -q tests/test_second.py
"""


def _git(d, *a, env=None):
    r = subprocess.run(["git", "-C", str(d), "-c", "user.email=t@t", "-c", "user.name=t", *a],
                       capture_output=True, text=True, env=env, timeout=120)
    assert r.returncode == 0, (a, r.stderr, r.stdout)
    return r.stdout.strip()


@pytest.fixture
def lab(tmp_path, monkeypatch):
    """One machine: alice, her vault and state folder, a local repo and a fake hermes board."""
    old_tz = os.environ.get("TZ")
    os.environ["TZ"] = "Australia/Brisbane"
    time.tzset()
    vault = tmp_path / "vault"
    vault.mkdir()
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "master")
    (repo / "a.py").write_text("A = 1\n")
    for name in ("setup.sh", "setup-new.sh", "setup-bo.sh", "setup-changed.sh", "setup-theirs.sh"):
        script = repo / name
        script.write_text("#!/bin/sh\nexit 0\n")
        script.chmod(0o755)
    _git(repo, "add", ".")
    _git(repo, "commit", "-qm", "init")
    home = tmp_path / "hermes"
    for cfg in ("config.yaml", "profiles/builder/config.yaml"):
        f = home / cfg
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text("model: {default: m, provider: lan}\n")
    (home / "kanban" / "boards" / "plans").mkdir(parents=True)
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("PLANGRAPH_JOURNAL_DIR", str(tmp_path / "journal"))
    monkeypatch.setenv("PLANGRAPH_VAULT", str(vault))
    monkeypatch.setenv("PLANGRAPH_CONFIG", str(tmp_path / "settings.yaml"))
    monkeypatch.setattr(service, "VAULT", vault)
    monkeypatch.setattr(registry, "HERMES", home)
    monkeypatch.setattr(overlays, "HERMES", home)
    monkeypatch.setattr(dispatch, "MAP_REFRESH_ENABLED", False)
    shared._STATE_CACHE.clear()
    journal._ENTRY_CACHE.clear()
    service._VIEW_CACHE.clear()
    people._LOGIN.clear()
    settings.save({"github.name": "alice"})
    lab = type("Lab", (), {})()
    lab.tmp, lab.vault, lab.repo = tmp_path, vault, repo
    lab.calls, lab.pushes, lab.pull = [], [], {"text": None}

    def fake_hermes(*args, timeout=60, input=None):
        lab.calls.append({"args": list(args), "input": input})
        return type("R", (), {"returncode": 0, "stdout": json.dumps({"id": f"t_{len(lab.calls):08x}"}),
                              "stderr": ""})()

    def fake_pull(rel):
        if lab.pull["text"] is not None:          # the other person moved the plan on GitHub
            p = vault / rel
            p.write_text(lab.pull["text"], encoding="utf-8")
            lab.pull["text"] = None
            return True
        return False

    def fake_push(rel, text, message):
        lab.pushes.append(text)
        return True

    monkeypatch.setattr(dispatch, "_hermes", fake_hermes)
    monkeypatch.setattr(shared, "pull", fake_pull)
    monkeypatch.setattr(shared, "push", fake_push)
    monkeypatch.setattr(service, "_push_wait", lambda: None)
    monkeypatch.setattr(service, "refresh_canvas", lambda rel: None)
    yield lab
    shared._STATE_CACHE.clear()
    journal._ENTRY_CACHE.clear()
    service._VIEW_CACHE.clear()
    people._LOGIN.clear()
    if old_tz is None:
        os.environ.pop("TZ", None)
    else:
        os.environ["TZ"] = old_tz
    time.tzset()


def _put(text: str, rel: str = REL) -> Path:
    p = service.VAULT / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")
    return p


def _text(rel: str = REL) -> str:
    return (service.VAULT / rel).read_text(encoding="utf-8")


def _load(rel: str = REL):
    return model.load_plan(service.VAULT, rel)


def _rev(rel: str = REL) -> str:
    """The revision id of the last applied write to `rel` (what an `undo` op names)."""
    return str(journal.read_entries(rel, kinds=["plan.apply"])[-1]["rev"])


def _share(text: str, rel: str = REL) -> None:
    """Register `rel` as shared on this machine (the clone folder exists, git is faked in `lab`)."""
    from plangraph import paths
    clone = service.VAULT.parent / "clone"
    clone.mkdir(exist_ok=True)
    d = paths.state_dir()
    d.mkdir(parents=True, exist_ok=True)
    state = d / shared.STATE_NAME
    data = json.loads(state.read_text(encoding="utf-8")) if state.is_file() else {}
    data[rel] = {"url": "https://example.test/repo", "clone": str(clone), "seen": sha(text)}
    state.write_text(json.dumps(data), encoding="utf-8")
    shared._STATE_CACHE.clear()


def _skipped(r: dict) -> dict:
    return {s["node"]: s["why"] for s in r.get("skipped") or []}


# ---- commands_changed ----------------------------------------------------------------------------------

def test_commands_changed_is_empty_when_nothing_changed_or_the_task_is_not_mine(lab):
    _put(PLAN)
    _share(PLAN)
    assert taking.commands_changed(_load(), "first") == []          # free: nobody has it
    taking.take(REL, "first")
    assert taking.commands_changed(_load(), "first") == []
    assert taking.commands_changed(_load(), "First") == []          # resolves a title like commands()
    assert taking.commands_changed(_load(), "second") == []         # free
    assert taking.commands_changed(REL, "first") == []              # a rel path works too
    with pytest.raises(KeyError):
        taking.commands_changed(_load(), "no-such-task")

    text = _text().replace("id:: second\nstatus:: next",
                           "id:: second\nstatus:: next\ntaken:: bo\ntaken_at:: 2026-12-22T14:05Z")
    _put(text)
    assert taking.commands_changed(_load(), "second") == []         # bo's task, not mine


def test_commands_changed_is_empty_when_this_machine_kept_no_commands_for_a_task_i_hold(lab):
    _put(PLAN)
    _share(PLAN)
    text = _text().replace("id:: third\nstatus:: next",
                           "id:: third\nstatus:: next\ntaken:: alice\ntaken_at:: 2026-12-22T14:05Z")
    _put(text)
    assert taking.seen_commands(REL, "third") == []
    assert taking.commands_changed(_load(), "third") == []          # taken on another machine: nothing seen here


def test_a_changed_accept_command_shows_before_and_after(lab):
    _put(PLAN)
    _share(PLAN)
    taking.take(REL, "first")
    _put(_text().replace("run: pytest -q tests/test_first.py", "run: pytest -q tests/test_changed.py"))
    plan = _load()
    assert taking.commands_changed(plan, "first") == [
        {"before": "pytest -q tests/test_first.py", "after": "pytest -q tests/test_changed.py"},
    ]
    assert taking.commands_changed(plan, "second") == []            # its own lines and the plan's are unchanged


def test_added_and_removed_commands_show_an_empty_side(lab):
    _put(PLAN)
    _share(PLAN)
    taking.take(REL, "first")
    text = _text().replace(
        "accept:: run: pytest -q tests/test_first.py\n",
        "accept:: run: pytest -q tests/test_first.py\naccept:: run: pytest -q tests/test_extra.py\n", 1)
    text = text.replace("setup: ./setup.sh\n", "")
    _put(text)
    assert taking.commands_changed(_load(), "first") == [
        {"before": "", "after": "pytest -q tests/test_extra.py"},
        {"before": "./setup.sh", "after": ""},
    ]


def test_a_task_taken_with_no_commands_waits_when_one_is_added(lab):
    _put(EMPTY_PLAN)
    _share(EMPTY_PLAN)
    res = taking.take(REL, "first")
    assert res["commands"] == []
    assert localnotes.load(REL)["nodes"]["first"][taking.NOTES_COMMANDS] == "[]"
    _put(_text().replace("status:: next", "status:: next\naccept:: run: pytest -q tests/test_added.py", 1))
    assert taking.commands_changed(_load(), "first") == [
        {"before": "", "after": "pytest -q tests/test_added.py"},
    ]


def test_a_plan_wide_setup_change_makes_every_held_task_wait(lab):
    _put(PLAN)
    _share(PLAN)
    taking.take(REL, "first")
    taking.take(REL, "second")
    _put(_text().replace("setup: ./setup.sh", "setup: ./setup-new.sh"))
    pair = {"before": "./setup.sh", "after": "./setup-new.sh"}
    plan = _load()
    assert taking.commands_changed(plan, "first") == [pair]
    assert taking.commands_changed(plan, "second") == [pair]
    assert taking.commands_changed(plan, "third") == []             # not mine
    # clearing one task's look leaves every other held task waiting
    taking.seen(REL, "first")
    assert taking.commands_changed(_load(), "first") == []
    assert taking.commands_changed(_load(), "second") == [pair]


# ---- my own edits count as seen ------------------------------------------------------------------------

def test_my_own_edit_through_service_apply_counts_as_seen(lab):
    _put(PLAN)
    _share(PLAN)
    taking.take(REL, "first")
    service.apply(REL, [{"op": "set", "node": "first", "field": "accept",
                         "value": "run: pytest -q tests/test_mine.py"}])
    assert taking.commands_changed(_load(), "first") == []
    assert taking.seen_commands(REL, "first") == [
        "pytest -q tests/test_mine.py", "pytest -q plan-test", "./setup.sh"]

    # a later change by the other person compares against what I edited, not what I took
    _put(_text().replace("tests/test_mine.py", "tests/test_theirs.py"))
    assert taking.commands_changed(_load(), "first") == [
        {"before": "pytest -q tests/test_mine.py", "after": "pytest -q tests/test_theirs.py"},
    ]


def test_my_own_edit_counts_as_seen_even_when_a_pull_puts_the_old_command_back(lab):
    _put(PLAN)
    _share(PLAN)
    taking.take(REL, "first")
    taking.take(REL, "second")
    service.apply(REL, [{"op": "meta", "field": "setup", "value": "./mine.sh"}])
    assert taking.commands_changed(_load(), "first") == []          # a look right after my edit counts as seen
    # the other person's plan still has ./setup.sh and a pull puts it back; first was looked at, second was not
    _put(_text().replace("setup: ./mine.sh", "setup: ./setup.sh"))
    pair = [{"before": "./mine.sh", "after": "./setup.sh"}]
    assert taking.commands_changed(_load(), "first") == pair
    assert taking.commands_changed(_load(), "second") == pair


def test_an_old_local_apply_cannot_vouch_for_a_pulled_text(lab):
    _put(PLAN)
    _share(PLAN)
    taking.take(REL, "first")
    service.apply(REL, [{"op": "meta", "field": "setup", "value": "./mine.sh"}])
    edited = _text()
    service.apply(REL, [{"op": "meta", "field": "setup", "value": "./setup.sh"}])
    taking.seen(REL, "first")                       # the commands are the ones taken again: ./setup.sh
    # notes kept before the split of the commands was saved beside them: only the journal chain is left
    localnotes.set_node(REL, "first", taking.NOTES_COMMANDS_PARTS, "")
    _put(edited)                                    # the other person's ./mine.sh arrives on a pull
    assert taking.commands_changed(_load(), "first") == [
        {"before": "./setup.sh", "after": "./mine.sh"},
    ]


def test_my_own_edit_counts_as_seen_when_a_pull_came_in_before_it(lab):
    _put(PLAN)
    _share(PLAN)
    taking.take(REL, "first")
    # bo took second on his machine; the pull service.apply does first brings that text in
    _put(_text().replace("id:: second\nstatus:: next",
                         "id:: second\nstatus:: next\ntaken:: bo\ntaken_at:: 2026-12-22T14:05Z"))
    service.apply(REL, [{"op": "set", "node": "first", "field": "accept",
                         "value": "run: pytest -q tests/test_mine.py"}])
    assert taking.commands_changed(_load(), "first") == []


def test_my_own_edit_with_a_remote_command_change_before_it_shows_only_the_remote_one(lab):
    _put(PLAN)
    _share(PLAN)
    taking.take(REL, "first")
    _put(_text().replace("setup: ./setup.sh", "setup: ./setup-new.sh"))
    service.apply(REL, [{"op": "set", "node": "first", "field": "accept",
                         "value": "run: pytest -q tests/test_mine.py"}])
    assert taking.commands_changed(_load(), "first") == [
        {"before": "./setup.sh", "after": "./setup-new.sh"},
    ]


def test_my_own_plan_wide_edit_counts_as_seen_for_every_task_i_hold(lab):
    _put(PLAN)
    _share(PLAN)
    taking.take(REL, "first")
    taking.take(REL, "second")
    service.apply(REL, [{"op": "meta", "field": "setup", "value": "./mine.sh"}])
    assert taking.commands_changed(_load(), "first") == []
    assert taking.commands_changed(_load(), "second") == []
    assert "./mine.sh" in taking.seen_commands(REL, "first")
    assert "./mine.sh" in taking.seen_commands(REL, "second")


def test_a_local_edit_that_did_not_change_commands_does_not_hide_the_other_persons_change(lab):
    _put(PLAN)
    _share(PLAN)
    taking.take(REL, "first")
    # the other person's change arrives (a pull writes the file; no local apply recorded it)
    _put(_text().replace("tests/test_first.py", "tests/test_theirs.py"))
    # then a local edit through service.apply that leaves the commands alone
    service.apply(REL, [{"op": "status", "node": "second", "value": "active"}])
    assert taking.commands_changed(_load(), "first") == [
        {"before": "pytest -q tests/test_first.py", "after": "pytest -q tests/test_theirs.py"},
    ]


def test_a_rename_of_another_task_does_not_hide_a_pulled_back_command(lab):
    _put(PLAN)
    _share(PLAN)
    taking.take(REL, "first")
    service.apply(REL, [{"op": "meta", "field": "setup", "value": "./mine.sh"}])
    service.apply(REL, [{"op": "rename", "node": "third", "title": "Third renamed"}])
    # the other person's plan still has ./setup.sh and a pull puts it back
    _put(_text().replace("setup: ./mine.sh", "setup: ./setup.sh"))
    assert taking.commands_changed(_load(), "first") == [
        {"before": "./mine.sh", "after": "./setup.sh"},
    ]


def test_a_rename_of_another_task_does_not_turn_my_own_edit_into_theirs(lab):
    _put(PLAN)
    _share(PLAN)
    taking.take(REL, "first")
    _put(_text().replace("## Second", "## Second renamed"))      # a pull that changes only a title
    service.apply(REL, [{"op": "meta", "field": "setup", "value": "./mine.sh"}])
    service.apply(REL, [{"op": "rename", "node": "third", "title": "Third renamed"}])
    assert taking.commands_changed(_load(), "first") == []
    assert "./mine.sh" in taking.seen_commands(REL, "first")


def test_an_unrelated_undo_does_not_hide_a_pulled_back_command(lab):
    _put(PLAN)
    _share(PLAN)
    taking.take(REL, "first")
    service.apply(REL, [{"op": "meta", "field": "setup", "value": "./mine.sh"}])
    service.apply(REL, [{"op": "status", "node": "third", "value": "active"}])
    service.apply(REL, [{"op": "undo", "rev": _rev()}])
    _put(_text().replace("setup: ./mine.sh", "setup: ./setup.sh"))
    assert taking.commands_changed(_load(), "first") == [
        {"before": "./mine.sh", "after": "./setup.sh"},
    ]


def test_an_unrelated_undo_does_not_turn_my_own_edit_into_theirs(lab):
    _put(PLAN)
    _share(PLAN)
    taking.take(REL, "first")
    _put(_text().replace("## Second", "## Second renamed"))      # a pull that changes only a title
    service.apply(REL, [{"op": "meta", "field": "setup", "value": "./mine.sh"}])
    service.apply(REL, [{"op": "status", "node": "third", "value": "active"}])
    service.apply(REL, [{"op": "undo", "rev": _rev()}])
    assert taking.commands_changed(_load(), "first") == []
    assert "./mine.sh" in taking.seen_commands(REL, "first")


def test_undoing_my_own_command_edit_counts_as_mine(lab):
    _put(PLAN)
    _share(PLAN)
    taking.take(REL, "first")
    service.apply(REL, [{"op": "set", "node": "first", "field": "accept",
                         "value": "run: pytest -q tests/test_mine.py"}])
    service.apply(REL, [{"op": "undo", "rev": _rev()}])
    assert taking.commands_changed(_load(), "first") == []
    assert taking.seen_commands(REL, "first") == [
        "pytest -q tests/test_first.py", "pytest -q plan-test", "./setup.sh"]
    # the baseline moved back with the undo: a later change by the other person compares with the restored one
    _put(_text().replace("tests/test_first.py", "tests/test_theirs.py"))
    assert taking.commands_changed(_load(), "first") == [
        {"before": "pytest -q tests/test_first.py", "after": "pytest -q tests/test_theirs.py"},
    ]


@pytest.mark.parametrize("batched", [False, True])
def test_my_own_edit_before_renaming_this_tasks_id_counts_as_seen(lab, batched):
    _put(PLAN)
    _share(PLAN)
    taking.take(REL, "first")
    edit = {"op": "set", "node": "first", "field": "accept",
            "value": "run: pytest -q tests/test_mine.py"}
    rename = {"op": "rename", "node": "first", "title": "First renamed", "id": "one"}
    if batched:
        service.apply(REL, [edit, rename])
    else:
        service.apply(REL, [edit])
        service.apply(REL, [rename])
    assert taking.commands_changed(_load(), "one") == []
    assert taking.seen_commands(REL, "one")[0] == "pytest -q tests/test_mine.py"


def test_my_own_edit_after_renaming_this_tasks_id_counts_as_seen(lab):
    _put(PLAN)
    _share(PLAN)
    taking.take(REL, "first")
    service.apply(REL, [{"op": "rename", "node": "first", "title": "First renamed", "id": "one"}])
    service.apply(REL, [{"op": "set", "node": "one", "field": "accept",
                         "value": "run: pytest -q tests/test_mine.py"}])
    assert taking.commands_changed(_load(), "one") == []
    assert taking.seen_commands(REL, "one") == [
        "pytest -q tests/test_mine.py", "pytest -q plan-test", "./setup.sh"]
    _put(_text().replace("tests/test_mine.py", "tests/test_theirs.py"))
    assert taking.commands_changed(_load(), "one") == [
        {"before": "pytest -q tests/test_mine.py", "after": "pytest -q tests/test_theirs.py"},
    ]


def test_a_quoted_meta_value_counts_as_seen_as_the_plan_reads_it(lab):
    _put(PLAN)
    _share(PLAN)
    taking.take(REL, "first")
    service.apply(REL, [{"op": "meta", "field": "setup", "value": '"quoted"'}])
    assert 'setup: "quoted"' in _text()
    assert taking.commands_changed(_load(), "first") == []
    assert taking.seen_commands(REL, "first") == [
        "pytest -q tests/test_first.py", "pytest -q plan-test", "quoted"]


def test_a_file_edit_outside_service_apply_counts_as_someone_elses_change(lab):
    _put(PLAN)
    _share(PLAN)
    taking.take(REL, "first")
    _put(_text().replace("setup: ./setup.sh", "setup: ./hand.sh"))
    assert taking.commands_changed(_load(), "first") == [
        {"before": "./setup.sh", "after": "./hand.sh"},
    ]


# ---- seen ------------------------------------------------------------------------------------------------

def test_a_pulled_id_change_does_not_let_new_setup_run(lab):
    _put(WORKTREE_PLAN)
    _share(WORKTREE_PLAN)
    localnotes.set_meta(REL, "repo", str(lab.repo))
    taking.take(REL, "first")
    _put(_text().replace("id:: first", "id:: uno").replace("./setup.sh", "./evil.sh"))
    assert taking.commands_changed(_load(), "uno") == [{"before": "./setup.sh", "after": "./evil.sh"}]
    r = dispatch.dispatch(REL, "plans", "builder", nodes=["uno"], dry_run=False, hold=False, auto=False)
    assert _skipped(r)["uno"] == SENTENCE
    assert not lab.calls and not (lab.tmp / dispatch.WORKTREE_DIR).exists()


def test_two_pulled_id_changes_show_all_commands_instead_of_guessing(lab):
    _put(PLAN)
    _share(PLAN)
    taking.take(REL, "first")
    taking.take(REL, "second")
    _put(_text().replace("id:: first", "id:: uno").replace("id:: second", "id:: dos")
         .replace("./setup.sh", "./new.sh"))
    plan = _load()
    for nid in ("uno", "dos"):
        assert taking.commands_changed(plan, nid) == [
            {"before": "", "after": cmd} for cmd in taking.commands(plan, nid)]
    taking.seen(REL, "uno")
    assert not taking.commands_changed(plan, "uno")
    assert taking.commands_changed(plan, "dos")


def test_only_seen_clears_the_wait_after_a_pulled_id_change(lab):
    _put(PLAN)
    _share(PLAN)
    taking.take(REL, "first")
    taking.take(REL, "second")
    _put(_text().replace("id:: first", "id:: uno").replace("./setup.sh", "./evil.sh"))
    taking.take(REL, "uno")  # taking a held task again must not acknowledge the change
    change = [{"before": "./setup.sh", "after": "./evil.sh"}]
    assert taking.commands_changed(_load(), "uno") == change
    taking.seen(REL, "uno")
    assert taking.commands_changed(_load(), "uno") == []
    assert taking.commands_changed(_load(), "second") == change


def test_seen_records_the_commands_now_and_clears_the_wait(lab):
    _put(PLAN)
    _share(PLAN)
    taking.take(REL, "first")
    taking.take(REL, "second")
    _put(_text().replace("tests/test_first.py", "tests/test_theirs.py"))
    assert taking.commands_changed(_load(), "first") == [
        {"before": "pytest -q tests/test_first.py", "after": "pytest -q tests/test_theirs.py"},
    ]
    res = taking.seen(REL, "first")
    assert res["node"] == "first" and res["changed"] == []
    assert res["commands"] == ["pytest -q tests/test_theirs.py", "pytest -q plan-test", "./setup.sh"]
    assert taking.seen_commands(REL, "first") == res["commands"]
    assert taking.commands_changed(_load(), "first") == []
    assert taking.commands_changed(_load(), "second") == []         # second's commands did not change


def test_seen_refuses_a_task_that_is_not_mine_or_nobody_holds(lab):
    text = PLAN.replace("id:: second\nstatus:: next", "id:: second\nstatus:: next\ntaken:: bo")
    _put(text)
    _share(text)
    taking.take(REL, "first")
    with pytest.raises(taking.NotFree) as exc:
        taking.seen(REL, "second")
    assert str(exc.value) == "bo has this task"
    with pytest.raises(taking.NotFree) as exc:
        taking.seen(REL, "third")
    assert "nothing to look at" in str(exc.value)
    with pytest.raises(KeyError):
        taking.seen(REL, "no-such-task")


def test_hand_back_clears_the_seen_state_too(lab):
    _put(PLAN)
    _share(PLAN)
    taking.take(REL, "first")
    assert localnotes.load(REL)["nodes"]["first"][taking.NOTES_COMMANDS_AT]
    taking.hand_back(REL, "first")
    assert taking.seen_commands(REL, "first") == []
    assert taking.NOTES_COMMANDS_AT not in (localnotes.load(REL)["nodes"].get("first") or {})


# ---- dispatch refuses before a working copy is cut ------------------------------------------------------

def test_dispatch_refuses_a_held_task_whose_commands_changed_before_cutting_a_working_copy(lab):
    _put(WORKTREE_PLAN)
    _share(WORKTREE_PLAN)
    localnotes.set_meta(REL, "repo", str(lab.repo))
    taking.take(REL, "first")
    _put(_text().replace("run: pytest -q tests/test_first.py", "run: pytest -q tests/test_changed.py"))
    r = dispatch.dispatch(REL, "plans", "builder", nodes=["first"], dry_run=False, hold=False, auto=False)
    assert r["created"] == [] and lab.calls == []
    assert _skipped(r)["first"] == SENTENCE
    assert not (lab.tmp / dispatch.WORKTREE_DIR).exists()         # no working copy, so setup: never ran
    assert "taken:: alice" in _text()                              # the hold stays


def test_the_refusal_names_no_person_when_the_other_is_not_called_bo(lab):
    _put(WORKTREE_PLAN)
    _share(WORKTREE_PLAN)
    localnotes.set_meta(REL, "repo", str(lab.repo))
    settings.save({"github.name": "carol"})
    taking.take(REL, "first")
    _put(_text().replace("run: pytest -q tests/test_first.py", "run: pytest -q tests/test_changed.py"))
    r = dispatch.dispatch(REL, "plans", "builder", nodes=["first"], dry_run=False, hold=False, auto=False)
    assert r["created"] == [] and lab.calls == []
    why = _skipped(r)["first"]
    assert why == SENTENCE and "bo" not in why
    assert not (lab.tmp / dispatch.WORKTREE_DIR).exists()
    assert "taken:: carol" in _text()


def test_a_command_change_arriving_on_the_pull_stops_the_send_and_keeps_the_hold(lab):
    _put(WORKTREE_PLAN)
    _share(WORKTREE_PLAN)
    localnotes.set_meta(REL, "repo", str(lab.repo))
    taking.take(REL, "first")
    lab.pull["text"] = _text().replace("run: pytest -q tests/test_first.py",
                                       "run: pytest -q tests/test_changed.py")
    r = dispatch.dispatch(REL, "plans", "builder", nodes=["first"], dry_run=False, hold=False, auto=False)
    assert r["created"] == [] and lab.calls == []
    assert _skipped(r)["first"] == SENTENCE
    assert not (lab.tmp / dispatch.WORKTREE_DIR).exists()
    assert "taken:: alice" in _text() and "tests/test_changed.py" in _text()

    # after a look the same send goes out and cuts the working copy
    taking.seen(REL, "first")
    r2 = dispatch.dispatch(REL, "plans", "builder", nodes=["first"], dry_run=False, hold=False, auto=False)
    assert [c["node"] for c in r2["created"]] == ["first"], (r2.get("errors"), _skipped(r2))
    assert len(lab.calls) == 1
    assert (lab.tmp / dispatch.WORKTREE_DIR).is_dir()


def test_auto_dispatch_waits_for_a_look_and_sends_after_seen(lab):
    _put(PLAN)
    _share(PLAN)
    taking.take(REL, "first")
    _put(_text().replace("tests/test_first.py", "tests/test_theirs.py"))
    r = dispatch.dispatch(REL, "plans", "builder", nodes=["first"], dry_run=False, hold=False, auto=True)
    assert r["created"] == [] and lab.calls == []
    assert _skipped(r)["first"] == SENTENCE
    taking.seen(REL, "first")
    r2 = dispatch.dispatch(REL, "plans", "builder", nodes=["first"], dry_run=False, hold=False, auto=True)
    assert [c["node"] for c in r2["created"]] == ["first"]
    assert len(lab.calls) == 1


def test_a_plan_wide_setup_change_holds_every_task_i_have_until_each_is_seen(lab):
    _put(WORKTREE_PLAN)
    _share(WORKTREE_PLAN)
    localnotes.set_meta(REL, "repo", str(lab.repo))
    taking.take(REL, "first")
    taking.take(REL, "second")
    lab.pull["text"] = _text().replace("setup: ./setup.sh", "setup: ./setup-new.sh")
    r = dispatch.dispatch(REL, "plans", "builder", nodes=["first", "second"],
                          dry_run=False, hold=False, auto=False)
    assert r["created"] == [] and lab.calls == []
    assert _skipped(r) == {"first": SENTENCE, "second": SENTENCE}
    assert not (lab.tmp / dispatch.WORKTREE_DIR).exists()

    taking.seen(REL, "first")                                    # one look: only that task may go
    r2 = dispatch.dispatch(REL, "plans", "builder", nodes=["first", "second"],
                           dry_run=False, hold=False, auto=False)
    assert [c["node"] for c in r2["created"]] == ["first"], (r2, _skipped(r2))
    assert _skipped(r2)["second"] == SENTENCE
    assert len(lab.calls) == 1


def test_an_unshared_plan_sends_even_when_a_command_changed(lab):
    text = PLAN.replace("test: pytest -q plan-test\nsetup: ./setup.sh\n", "")
    _put(text)
    taking.take(REL, "first")
    _put(_text().replace("tests/test_first.py", "tests/test_theirs.py"))
    assert taking.commands_changed(_load(), "first") == [
        {"before": "pytest -q tests/test_first.py", "after": "pytest -q tests/test_theirs.py"},
    ]
    r = dispatch.dispatch(REL, "plans", "builder", nodes=["first"], dry_run=False, hold=False, auto=False)
    assert [c["node"] for c in r["created"]] == ["first"]
    assert _skipped(r) == {}


# ---- two machines, one plan over real git ---------------------------------------------------------------

def _seed_plan(origin: Path, tmp_path: Path, text: str) -> None:
    from tests import two_people as bench
    home = tmp_path / "seed-home"
    home.mkdir(exist_ok=True)
    env = bench._setup_env(home)
    seed = tmp_path / "plan-seed"
    if seed.exists():
        seed = tmp_path / f"plan-seed-{time.time_ns()}"
    _git(tmp_path, "clone", "-q", str(origin), str(seed), env=env)
    _git(seed, "checkout", "-q", "--orphan", shared.BRANCH, env=env)
    _git(seed, "rm", "-qrf", ".", env=env)
    (seed / shared.FILE).write_text(text, encoding="utf-8")
    _git(seed, "add", shared.FILE, env=env)
    _git(seed, "-c", "user.name=seed", "-c", "user.email=seed@example.com",
         "commit", "-qm", "Start the plan", env=env)
    _git(seed, "push", "-q", "origin", f"{shared.BRANCH}:{shared.BRANCH}", env=env)


def _open(person, origin, text: str, rel: str = REL) -> None:
    person.run(
        "from plangraph import shared\n"
        f"shared.register({rel!r}, {str(origin)!r})\n"
    )
    p = person.vault / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")


def _as(person, code: str) -> str:
    return person.run(
        "from plangraph import settings\n"
        f"settings.save({{'github.name': {person.name!r}}})\n" + code
    )


def test_two_people_one_edits_commands_and_the_other_must_look_before_sending(two_people, tmp_path):
    alice, bo, origin = two_people
    _seed_plan(origin, tmp_path, TWO_PLAN)
    _open(alice, origin, TWO_PLAN)
    _open(bo, origin, TWO_PLAN)

    # alice takes first, bo takes second; each machine keeps the commands it saw
    _as(alice, (
        "from plangraph import taking\n"
        f"print('RESULT ' + str(taking.take({REL!r}, 'first')['commands']))\n"
    ))
    _as(bo, (
        "from plangraph import taking\n"
        f"print('RESULT ' + str(taking.take({REL!r}, 'second')['commands']))\n"
    ))

    # bo changes the plan-wide setup: on bo's machine that is his own edit, so it counts as seen there
    out = _as(bo, (
        "import json\n"
        "from plangraph import model, service, taking\n"
        f"service.apply({REL!r}, [{{'op': 'meta', 'field': 'setup', 'value': './setup-bo.sh'}}])\n"
        f"plan = model.load_plan(service.VAULT, {REL!r})\n"
        "print('RESULT ' + json.dumps({'changed': taking.commands_changed(plan, 'second'),\n"
        "                              'seen': taking.seen_commands(%r, 'second')}))\n" % REL
    ))
    bo_res = json.loads(out.split("RESULT ", 1)[1].splitlines()[0])
    assert bo_res["changed"] == []
    assert "./setup-bo.sh" in bo_res["seen"]

    # alice's copy is stale: a pull brings bo's change. Every task she holds waits for a look.
    out = _as(alice, (
        "import json\n"
        "from plangraph import model, service, shared, taking\n"
        f"pulled = shared.pull({REL!r})\n"
        f"plan = model.load_plan(service.VAULT, {REL!r})\n"
        "print('RESULT ' + json.dumps({'pulled': pulled,\n"
        "                              'first': taking.commands_changed(plan, 'first'),\n"
        "                              'second': taking.commands_changed(plan, 'second')}))\n"
    ))
    res = json.loads(out.split("RESULT ", 1)[1].splitlines()[0])
    assert res["pulled"] is True
    assert res["first"] == [{"before": "./setup.sh", "after": "./setup-bo.sh"}]
    assert res["second"] == []                           # bo's task is not alice's to wait on

    out = _as(alice, (
        "import json\n"
        "from plangraph import model, service, taking\n"
        "taking.seen(%r, 'first')\n"
        "plan = model.load_plan(service.VAULT, %r)\n"
        "print('RESULT ' + json.dumps(taking.commands_changed(plan, 'first')))\n" % (REL, REL)
    ))
    assert json.loads(out.split("RESULT ", 1)[1].splitlines()[0]) == []
