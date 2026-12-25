"""Tests for taking a task on a shared plan, handing it back and suggesting it.

Covers the held-name lines (`taken::`, `taken_at::`, `suggested::`), the commands a task runs and the local
note kept of them, the refusals (`NotFree`), the guard that runs on freshly pulled text inside `service.apply`'s
retry, real two-machine git sharing, and the race where alice and bo take eight tasks at once as separate
processes.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from plangraph import journal, localnotes, model, paths, people, service, settings, shared, taking
from plangraph import overlays as ov
from plangraph.model import sha
from tests import two_people as bench
from tests.two_people import two_people  # noqa: F401  (fixture re-export)

REL = "Shared/app.md"

TASKS_TEXT = """---
type: plan
---
# Tasks

## First
id:: first
status:: next

## Second
id:: second
status:: next

## Third
id:: third
status:: next

## Decision
id:: choice
kind:: decision
status:: next
option:: A
option:: B

## Group
id:: group
status:: next

### Child task
id:: child
status:: next

## Finished task
id:: finished
status:: done
taken:: alice
"""

SIMPLE_TEXT = """---
type: plan
test: pytest -q plan-test
---
# Simple plan

## First task
id:: first
status:: next
suggested:: bo
accept:: run: pytest -q tests/test_first.py
"""

COMMANDS_TEXT = """---
type: plan
test: pytest -q
typecheck: mypy .
precheck: precheck.sh
ci_check: ci.sh
setup: setup.sh
rebuild: build.sh
---
# Commands plan

## Build it
id:: build
status:: next
accept:: run: pytest -q tests/test_a.py
accept:: test: tests/test_b.py::test_one
accept:: `npm test` passes
accept:: node --test tests/c.test.js passes
accept:: file: out.txt exists
accept:: screen: no-bars
accept:: look: shots/*.png min 8
accept:: you: it looks right
accept:: 23 tests pass
accept:: the build works
"""

BENCH_TEXT = """---
type: plan
test: pytest -q plan-test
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

WAIT_TEXT = """---
type: plan
---
# Wait plan

## Payment page
id:: payment
status:: next
taken:: bo
taken_at:: 2026-12-22T14:05Z

## Checkout form
id:: checkout
status:: next
needs:: payment
"""


@pytest.fixture(autouse=True)
def _machine_state(tmp_path, monkeypatch):
    """A vault, state folder, journal and settings file of this test only; the name is alice. `TZ` is pinned so
    the local-time sentences and the child processes see the same clock (Brisbane, UTC+10)."""
    old_tz = os.environ.get("TZ")
    os.environ["TZ"] = "Australia/Brisbane"
    time.tzset()
    vault = tmp_path / "vault"
    vault.mkdir()
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("PLANGRAPH_JOURNAL_DIR", str(tmp_path / "journal"))
    monkeypatch.setenv("PLANGRAPH_VAULT", str(vault))
    monkeypatch.setenv("PLANGRAPH_CONFIG", str(tmp_path / "plangraph-settings.yaml"))
    monkeypatch.setattr(service, "VAULT", vault)
    shared._STATE_CACHE.clear()
    journal._ENTRY_CACHE.clear()
    service._VIEW_CACHE.clear()
    people._LOGIN.clear()
    settings.save({"github.name": "alice"})
    yield tmp_path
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


def _load(rel: str = REL):
    return model.load_plan(service.VAULT, rel)


def _section(text: str, title: str) -> str:
    """The part of a plan file from `## <title>` to the next `## ` heading."""
    marker = f"## {title}"
    i = text.index(marker) + len(marker)
    rest = text[i:]
    j = rest.find("\n## ")
    return rest if j < 0 else rest[:j]


# ---- holder and held_by ---------------------------------------------------------------------------------

def test_holder_is_the_name_in_taken_or_empty():
    _put(TASKS_TEXT)
    plan = _load()
    assert taking.holder(plan.nodes["finished"]) == "alice"
    assert taking.holder(plan.nodes["first"]) == ""
    assert taking.holder(None) == ""


def test_held_by_lists_open_leaves_only_and_ignores_case():
    text = TASKS_TEXT.replace("id:: first\nstatus:: next", "id:: first\nstatus:: next\ntaken:: alice") \
                    .replace("id:: second\nstatus:: next", "id:: second\nstatus:: next\ntaken:: bo") \
                    .replace("id:: third\nstatus:: next", "id:: third\nstatus:: next\ntaken:: ALICE") \
                    .replace("id:: group\nstatus:: next", "id:: group\nstatus:: next\ntaken:: alice")
    _put(text)
    plan = _load()
    assert taking.held_by(plan, "alice") == ["first", "third"]   # finished and the group are not open leaves
    assert taking.held_by(plan, "bo") == ["second"]
    assert taking.held_by(plan, "nobody") == []
    assert taking.held_by(plan, "") == []


# ---- commands -------------------------------------------------------------------------------------------

def test_commands_are_every_shell_command_for_the_task_in_order():
    _put(COMMANDS_TEXT)
    plan = _load()
    assert taking.commands(plan, "build") == [
        "pytest -q tests/test_a.py",
        "python -m pytest tests/test_b.py::test_one",
        "npm test",
        "node --test tests/c.test.js",
        "pytest -q",
        "mypy .",
        "precheck.sh",
        "ci.sh",
        "setup.sh",
        "build.sh",
    ]


def test_commands_is_empty_when_nothing_reaches_a_shell():
    _put(TASKS_TEXT)
    plan = _load()
    assert taking.commands(plan, "first") == []


def test_commands_resolves_a_title_and_unknown_id_raises():
    _put(COMMANDS_TEXT)
    plan = _load()
    assert taking.commands(plan, "Build it") == taking.commands(plan, "build")
    with pytest.raises(KeyError):
        taking.commands(plan, "no-such-task")


# ---- take -----------------------------------------------------------------------------------------------

def test_take_writes_both_lines_clears_suggested_and_keeps_command_texts_in_local_notes():
    p = _put(SIMPLE_TEXT)
    res = taking.take(REL, "first")
    plan = _load()
    n = plan.nodes["first"]
    assert taking.holder(n) == "alice"
    assert re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}Z", n.f("taken_at")), n.f("taken_at")
    assert res["taken"] == "alice" and res["taken_at"] == n.f("taken_at") and res["node"] == "first"
    assert res["commands"] == ["pytest -q tests/test_first.py", "pytest -q plan-test"]
    text = p.read_text(encoding="utf-8")
    assert "taken:: alice" in text and f"taken_at:: {n.f('taken_at')}" in text
    assert "suggested::" not in text

    notes = localnotes.load(REL)["nodes"]["first"]
    assert json.loads(notes["commands"]) == res["commands"]
    assert taking.seen_commands(REL, "first") == res["commands"]
    assert "tests/test_first.py" in notes["commands"]          # the text itself, not only a hash


def test_take_resolves_a_title_and_is_idempotent_for_the_holder():
    _put(TASKS_TEXT)
    res = taking.take(REL, "First")
    assert res["node"] == "first"
    again = taking.take(REL, "first")
    assert again["node"] == "first" and again["taken"] == "alice"
    text = (service.VAULT / REL).read_text(encoding="utf-8")
    assert _section(text, "First").count("taken:: alice") == 1


def test_fresh_take_replaces_commands_left_over_from_an_earlier_hold():
    _put(SIMPLE_TEXT)
    old = taking.take(REL, "first")
    # A hand-back elsewhere clears the shared fields but not this machine's notes.
    service.apply(REL, [
        {"op": "set", "node": "first", "field": "taken", "value": ""},
        {"op": "set", "node": "first", "field": "taken_at", "value": ""},
        {"op": "set", "node": "first", "field": "accept", "value": "run: pytest -q tests/test_second.py"},
    ])
    assert taking.seen_commands(REL, "first") == old["commands"]
    fresh = taking.take(REL, "first")
    assert fresh["commands"] == ["pytest -q tests/test_second.py", "pytest -q plan-test"]
    assert taking.seen_commands(REL, "first") == fresh["commands"]


def test_a_repeat_take_keeps_taken_at_and_the_kept_command_texts():
    p = _put(SIMPLE_TEXT)
    first = taking.take(REL, "first")
    assert taking.seen_commands(REL, "first") == ["pytest -q tests/test_first.py", "pytest -q plan-test"]

    # the plan changes while alice still holds the task: a new command and another taken_at
    service.apply(REL, [
        {"op": "set", "node": "first", "field": "taken_at", "value": "2026-12-22T14:05Z"},
        {"op": "set", "node": "first", "field": "accept", "value": "run: pytest -q tests/test_second.py"},
    ])
    again = taking.take(REL, "first")
    assert again["commands"] == ["pytest -q tests/test_second.py", "pytest -q plan-test"]
    assert again["taken_at"] == "2026-12-22T14:05Z"
    text = p.read_text(encoding="utf-8")
    assert text.count("taken_at::") == 1 and "taken_at:: 2026-12-22T14:05Z" in text

    # the earlier command text is still what this machine kept when it took the task
    assert taking.seen_commands(REL, "first") == first["commands"]
    notes = localnotes.load(REL)["nodes"]["first"]["commands"]
    assert "tests/test_first.py" in notes and "tests/test_second.py" not in notes


def test_a_repeat_take_keeps_the_kept_commands_even_when_they_were_empty():
    _put(SIMPLE_TEXT.replace("accept:: run: pytest -q tests/test_first.py\n", "")
         .replace("test: pytest -q plan-test\n", ""))
    taking.take(REL, "first")
    assert taking.seen_commands(REL, "first") == [] and localnotes.load(REL)["nodes"]["first"]["commands"] == "[]"
    service.apply(REL, [{"op": "set", "node": "first", "field": "accept",
                         "value": "run: pytest -q tests/test_added.py"}])
    again = taking.take(REL, "first")
    assert again["commands"] == ["pytest -q tests/test_added.py"]
    assert taking.seen_commands(REL, "first") == []        # nothing kept before stays nothing
    assert localnotes.load(REL)["nodes"]["first"]["commands"] == "[]"


def test_a_repeat_take_stores_commands_when_this_machine_has_kept_none():
    _put(SIMPLE_TEXT.replace("suggested:: bo\n", "taken:: alice\ntaken_at:: 2026-12-22T14:05Z\n"))
    assert taking.seen_commands(REL, "first") == []
    res = taking.take(REL, "first")
    assert res["taken_at"] == "2026-12-22T14:05Z"
    assert taking.seen_commands(REL, "first") == res["commands"]


def test_refusal_shows_local_time_while_the_file_keeps_utc():
    # TZ is pinned to Australia/Brisbane (UTC+10) by the fixture: 14:05Z is 00:05 the next day there.
    p = _put(WAIT_TEXT)
    with pytest.raises(taking.NotFree) as exc:
        taking.take(REL, "payment")
    assert str(exc.value) == "bo has had this since Wednesday 00:05"
    assert "taken_at:: 2026-12-22T14:05Z" in p.read_text(encoding="utf-8")


def test_take_refuses_a_task_another_person_holds_with_since():
    p = _put(WAIT_TEXT)
    before = p.read_text(encoding="utf-8")
    with pytest.raises(taking.NotFree) as exc:
        taking.take(REL, "payment")
    assert str(exc.value) == "bo has had this since Wednesday 00:05"
    assert p.read_text(encoding="utf-8") == before
    assert taking.holder(_load().nodes["payment"]) == "bo"


def test_take_refuses_when_the_person_already_holds_three_tasks():
    p = _put(TASKS_TEXT)
    for nid in ("first", "second", "third"):
        assert taking.take(REL, nid)["taken"] == "alice"
    before = p.read_text(encoding="utf-8")
    with pytest.raises(taking.NotFree) as exc:
        taking.take(REL, "child")
    assert str(exc.value) == "You already have 3 tasks: finish or hand one back first"
    assert p.read_text(encoding="utf-8") == before
    assert taking.holder(_load().nodes["child"]) == ""

    taking.hand_back(REL, "third")
    assert taking.take(REL, "child")["taken"] == "alice"


def test_hold_limit_comes_from_the_plan_frontmatter():
    _put(TASKS_TEXT.replace("type: plan\n---", "type: plan\nhold_limit: 1\n---"))
    taking.take(REL, "first")
    with pytest.raises(taking.NotFree) as exc:
        taking.take(REL, "second")
    assert str(exc.value) == "You already have 1 task: finish or hand one back first"


def test_take_refuses_a_task_waiting_on_something_the_other_person_holds():
    _put(WAIT_TEXT)
    before = (service.VAULT / REL).read_text(encoding="utf-8")
    with pytest.raises(taking.NotFree) as exc:
        taking.take(REL, "checkout")
    assert str(exc.value) == "This waits on Payment page, which bo has"
    assert (service.VAULT / REL).read_text(encoding="utf-8") == before

    # Once the task it waits on is done, bo's name stays as the record and it no longer holds it up.
    service.apply(REL, [{"op": "status", "node": "payment", "value": "done"}])
    res = taking.take(REL, "checkout")
    assert res["taken"] == "alice"
    assert taking.holder(_load().nodes["payment"]) == "bo"


def test_take_refuses_a_task_waiting_on_an_unheld_unfinished_task():
    _put(WAIT_TEXT.replace("taken:: bo\n", "").replace("taken_at:: 2026-12-22T14:05Z\n", ""))
    with pytest.raises(taking.NotFree) as exc:
        taking.take(REL, "checkout")
    assert "waits on Payment page first" in str(exc.value)


def test_only_ready_leaves_that_are_not_decisions_can_be_taken():
    _put(TASKS_TEXT)
    for nid in ("choice", "group", "finished"):
        with pytest.raises(taking.NotFree):
            taking.take(REL, nid)
    plan = _load()
    assert taking.holder(plan.nodes["choice"]) == ""
    assert taking.holder(plan.nodes["group"]) == ""
    assert taking.holder(plan.nodes["finished"]) == "alice"   # unchanged record


def test_take_refuses_an_active_task():
    _put(TASKS_TEXT.replace("id:: first\nstatus:: next", "id:: first\nstatus:: active"))
    with pytest.raises(taking.NotFree) as exc:
        taking.take(REL, "first")
    assert "not ready" in str(exc.value)


def test_take_requires_a_known_valid_name(monkeypatch):
    _put(TASKS_TEXT)
    monkeypatch.setattr(people, "me", lambda: "")
    with pytest.raises(ValueError) as exc:
        taking.take(REL, "first")
    assert "doesn't know who you are" in str(exc.value)
    monkeypatch.setattr(people, "me", lambda: "not a name")
    with pytest.raises(ValueError):
        taking.take(REL, "first")
    assert taking.holder(_load().nodes["first"]) == ""


def test_take_unknown_task_raises_key_error():
    _put(TASKS_TEXT)
    with pytest.raises(KeyError):
        taking.take(REL, "no-such-task")


# ---- hand_back ------------------------------------------------------------------------------------------

def test_hand_back_clears_both_lines_and_keeps_a_suggestion():
    text = TASKS_TEXT.replace("id:: first\nstatus:: next",
                              "id:: first\nstatus:: next\ntaken:: alice\ntaken_at:: 2026-12-22T14:05Z\nsuggested:: bo")
    p = _put(text)
    localnotes.set_node(REL, "first", taking.NOTES_COMMANDS, json.dumps(["pytest -q"]))
    taking.hand_back(REL, "first")
    after = p.read_text(encoding="utf-8")
    first = _section(after, "First")
    assert "taken::" not in first and "taken_at::" not in first
    assert "suggested:: bo" in first
    plan = _load()
    assert taking.holder(plan.nodes["first"]) == ""
    assert taking.seen_commands(REL, "first") == []


def test_hand_back_is_refused_while_someone_else_holds_it_or_nobody_does():
    p = _put(WAIT_TEXT)
    before = p.read_text(encoding="utf-8")
    with pytest.raises(taking.NotFree) as exc:
        taking.hand_back(REL, "payment")
    assert str(exc.value) == "bo has had this since Wednesday 00:05"
    assert p.read_text(encoding="utf-8") == before
    with pytest.raises(taking.NotFree) as exc:
        taking.hand_back(REL, "checkout")
    assert "nothing to hand back" in str(exc.value)
    assert p.read_text(encoding="utf-8") == before


def test_hand_back_is_refused_while_a_builder_of_this_machine_is_on_the_task(monkeypatch):
    text = TASKS_TEXT.replace("id:: first\nstatus:: next",
                              "id:: first\nstatus:: next\ntaken:: alice\ntaken_at:: 2026-12-22T14:05Z\ncard:: t_abc")
    _put(text)
    monkeypatch.setattr(ov, "kanban_lookup", lambda ids: {"t_abc": {"status": "running", "board": "plans"}})
    with pytest.raises(taking.NotFree) as exc:
        taking.hand_back(REL, "first")
    assert "builder on this machine" in str(exc.value)
    assert taking.holder(_load().nodes["first"]) == "alice"

    # the card is gone from the board: nothing is building it here any more
    monkeypatch.setattr(ov, "kanban_lookup", lambda ids: {})
    taking.hand_back(REL, "first")
    assert taking.holder(_load().nodes["first"]) == ""


def test_hand_back_is_refused_while_a_process_is_working_in_its_worktree(tmp_path):
    from plangraph import factory
    wt = tmp_path / "wt-first"
    wt.mkdir()
    text = TASKS_TEXT.replace("id:: first\nstatus:: next",
                              f"id:: first\nstatus:: next\ntaken:: alice\ntaken_at:: 2026-12-22T14:05Z\nworktree:: {wt}")
    _put(text)
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"], cwd=str(wt))
    try:
        for _ in range(100):
            if child.pid in factory.procs_in(wt):
                break
            time.sleep(0.02)
        assert child.pid in factory.procs_in(wt)
        with pytest.raises(taking.NotFree) as exc:
            taking.hand_back(REL, "first")
        assert "builder on this machine" in str(exc.value)
        assert taking.holder(_load().nodes["first"]) == "alice"
    finally:
        child.terminate()
        child.wait(timeout=10)
    taking.hand_back(REL, "first")
    assert taking.holder(_load().nodes["first"]) == ""


def test_hand_back_is_refused_while_an_agent_run_on_this_machine_is_active(monkeypatch):
    held = TASKS_TEXT.replace(
        "id:: first\nstatus:: next",
        "id:: first\nstatus:: next\ntaken:: alice\ntaken_at:: 2026-12-22T14:05Z\nagent:: deleg_1")
    _put(held)
    seen = []
    monkeypatch.setattr(ov, "agent_run", lambda rid, **k: seen.append(rid) or {"id": rid, "status": "active"})
    with pytest.raises(taking.NotFree) as exc:
        taking.hand_back(REL, "first")
    assert "builder on this machine" in str(exc.value)
    assert seen == ["deleg_1"]
    assert taking.holder(_load().nodes["first"]) == "alice"

    # once the run is finished the task can be handed back
    monkeypatch.setattr(ov, "agent_run", lambda rid, **k: {"id": rid, "status": "finished"})
    taking.hand_back(REL, "first")
    assert taking.holder(_load().nodes["first"]) == ""


# ---- suggest --------------------------------------------------------------------------------------------

def test_suggest_writes_the_name_holds_nothing_and_expires_when_anyone_takes():
    p = _put(TASKS_TEXT)
    res = taking.suggest(REL, "first", "bo")
    assert res["suggested"] == "bo"
    plan = _load()
    assert plan.nodes["first"].f("suggested") == "bo"
    assert taking.holder(plan.nodes["first"]) == ""
    assert taking.held_by(plan, "bo") == []
    assert "suggested:: bo" in p.read_text(encoding="utf-8")

    # bo takes it: the suggestion is cleared and the task is his
    settings.save({"github.name": "bo"})
    res = taking.take(REL, "first")
    assert res["taken"] == "bo"
    text = p.read_text(encoding="utf-8")
    assert "suggested::" not in text and "taken:: bo" in text


def test_suggest_rejects_a_name_that_is_not_a_github_name_and_a_held_task():
    _put(WAIT_TEXT)
    with pytest.raises(ValueError):
        taking.suggest(REL, "checkout", "not a name")
    with pytest.raises(taking.NotFree) as exc:
        taking.suggest(REL, "payment", "alice")
    assert str(exc.value) == "bo has had this since Wednesday 00:05"


# ---- the guard in service.apply -------------------------------------------------------------------------

def _write_shared_record(tmp_path: Path, text: str, rel: str = REL) -> Path:
    clone = tmp_path / "clone"
    clone.mkdir(exist_ok=True)
    d = paths.state_dir()
    d.mkdir(parents=True, exist_ok=True)
    p = d / shared.STATE_NAME
    data = json.loads(p.read_text(encoding="utf-8")) if p.is_file() else {}
    data[rel] = {"url": "https://example.test/repo", "clone": str(clone), "seen": sha(text)}
    p.write_text(json.dumps(data), encoding="utf-8")
    shared._STATE_CACHE.clear()
    return p


def test_take_checks_still_free_on_the_freshly_pulled_text_on_each_retry(tmp_path, monkeypatch):
    p = _put(SIMPLE_TEXT.replace("suggested:: bo\n", ""))
    _write_shared_record(tmp_path, p.read_text(encoding="utf-8"))
    bo_text = SIMPLE_TEXT.replace("status:: next", "status:: next\ntaken:: bo\ntaken_at:: 2026-12-22T14:05Z")
    pulls, pushes, waits, seen, journals = [], [], [], [], []

    def fake_pull(rel):
        pulls.append(1)
        if len(pulls) == 2:
            p.write_text(bo_text, encoding="utf-8")
            return True
        return False

    def fake_push(rel, text, message):
        pushes.append(text)
        return False                               # alice loses the race on her first attempt

    monkeypatch.setattr(shared, "pull", fake_pull)
    monkeypatch.setattr(shared, "push", fake_push)
    monkeypatch.setattr(service, "_push_wait", lambda: waits.append(1))
    monkeypatch.setattr(journal, "record", lambda *a, **k: journals.append(1))
    monkeypatch.setattr(service, "refresh_canvas", lambda rel: None)

    real_check = taking._check_free

    def spy(plan, nid, me):
        seen.append(taking.holder(plan.nodes[nid]))
        return real_check(plan, nid, me)

    monkeypatch.setattr(taking, "_check_free", spy)
    with pytest.raises(taking.NotFree) as exc:
        taking.take(REL, "first")
    assert str(exc.value) == "bo has had this since Wednesday 00:05"
    assert pulls == [1, 1] and len(pushes) == 1 and len(waits) == 1
    assert seen == ["", "bo"]                    # guard ran on attempt 2 against the freshly pulled text
    assert journals == []
    assert p.read_text(encoding="utf-8") == bo_text
    assert taking.seen_commands(REL, "first") == []


def test_take_clears_a_suggestion_that_arrived_on_the_freshly_pulled_text(tmp_path, monkeypatch):
    p = _put(SIMPLE_TEXT.replace("suggested:: bo\n", ""))
    _write_shared_record(tmp_path, p.read_text(encoding="utf-8"))
    fresh = SIMPLE_TEXT                         # carries suggested:: bo, no taken yet
    pushed = []
    monkeypatch.setattr(shared, "pull", lambda rel: p.write_text(fresh, encoding="utf-8") or True)
    monkeypatch.setattr(shared, "push", lambda rel, text, message: pushed.append(text) or True)
    monkeypatch.setattr(journal, "record", lambda *a, **k: None)
    monkeypatch.setattr(service, "refresh_canvas", lambda rel: None)

    res = taking.take(REL, "first")
    assert res["taken"] == "alice"
    assert len(pushed) == 1
    assert "suggested::" not in pushed[0] and "taken:: alice" in pushed[0]
    assert "suggested::" not in p.read_text(encoding="utf-8")


def test_apply_guard_runs_once_without_sharing_and_refuses_without_writing():
    p = _put(TASKS_TEXT)
    before = p.read_text(encoding="utf-8")
    calls = []

    def guard(plan):
        calls.append(len(taking.held_by(plan, "alice")))
        raise taking.NotFree("not this one")

    with pytest.raises(taking.NotFree) as exc:
        service.apply(REL, [{"op": "set", "node": "first", "field": "taken", "value": "alice"}], guard=guard)
    assert str(exc.value) == "not this one"
    assert calls == [0]
    assert p.read_text(encoding="utf-8") == before


# ---- real git: two people, one plan ---------------------------------------------------------------------

def _git(cwd: Path, *args: str, env: dict[str, str] | None = None) -> str:
    r = subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=True, env=env, timeout=120)
    assert r.returncode == 0, f"git {' '.join(args)} failed in {cwd}:\n{r.stderr}"
    return r.stdout.strip()


def _seed_plan(origin: Path, tmp_path: Path, text: str) -> None:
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


@pytest.fixture
def bench_plan(two_people, tmp_path):  # noqa: F811
    alice, bo, origin = two_people
    _seed_plan(origin, tmp_path, BENCH_TEXT)
    return alice, bo, origin


def _as(person, code: str) -> str:
    """Run `code` as `person` in a child process with `person.name` as their GitHub name."""
    return person.run(
        "from plangraph import settings\n"
        f"settings.save({{'github.name': {person.name!r}}})\n" + code
    )


def test_a_real_shared_take_pulls_pushes_and_refuses_the_other_person(bench_plan):
    alice, bo, origin = bench_plan
    _open(alice, origin, BENCH_TEXT)
    _open(bo, origin, BENCH_TEXT)

    out = _as(alice, (
        "import json\n"
        "from plangraph import taking\n"
        f"res = taking.take({REL!r}, 'first')\n"
        "print('RESULT ' + json.dumps(res))\n"
    ))
    res = json.loads(out.split("RESULT ", 1)[1].splitlines()[0])
    assert res["taken"] == "alice"
    assert res["commands"] == ["pytest -q tests/test_first.py", "pytest -q plan-test"]
    remote = _git(origin, "show", f"{shared.BRANCH}:{shared.FILE}") + "\n"
    assert "taken:: alice" in remote and "taken_at::" in remote
    assert _git(origin, "log", "-1", "--format=%s", shared.BRANCH) == "alice takes First task"
    notes = _as(alice, (
        "import json\n"
        "from plangraph import taking\n"
        f"print('RESULT ' + json.dumps(taking.seen_commands({REL!r}, 'first')))\n"
    ))
    assert json.loads(notes.split("RESULT ", 1)[1].splitlines()[0]) == res["commands"]

    # bo's copy is stale (no taken line); his take pulls alice's text and is refused with her name and time.
    out = _as(bo, (
        "import json\n"
        "from plangraph import taking\n"
        f"try:\n    taking.take({REL!r}, 'first')\nexcept taking.NotFree as e:\n"
        "    print('RESULT ' + json.dumps({'error': str(e)}))\n"
    ))
    err = json.loads(out.split("RESULT ", 1)[1].splitlines()[0])["error"]
    assert err.startswith("alice has had this since ")
    assert _git(origin, "show", f"{shared.BRANCH}:{shared.FILE}") + "\n" == remote
    bo_local = (bo.vault / REL).read_text(encoding="utf-8")
    assert "taken:: alice" in bo_local

    # bo takes the second task; alice hands the first back; bo can take it now.
    _as(bo, f"from plangraph import taking\ntaking.take({REL!r}, 'second')\n")
    _as(alice, f"from plangraph import taking\ntaking.hand_back({REL!r}, 'first')\n")
    remote = _git(origin, "show", f"{shared.BRANCH}:{shared.FILE}") + "\n"
    assert "taken:: alice" not in remote and "taken:: bo" in remote
    assert "taken_at::" in remote                  # second is still held by bo
    _as(bo, f"from plangraph import taking\ntaking.take({REL!r}, 'first')\n")
    remote = _git(origin, "show", f"{shared.BRANCH}:{shared.FILE}") + "\n"
    assert remote.count("taken:: bo") == 2


# ---- the adversarial race: eight tasks, alice and bo, separate processes -------------------------------

def _eight_tasks_text() -> str:
    parts = ["---", "type: plan", "hold_limit: 4", "---", "# Race plan", ""]
    for i, nid in enumerate(("a1", "a2", "a3", "a4", "a5", "a6", "a7", "a8"), 1):
        parts += [f"## Task {i}", f"id:: {nid}", "status:: next",
                  f"accept:: run: pytest -q tests/test_task_{i}.py", ""]
    return "\n".join(parts)


def test_eight_tasks_alice_and_bo_as_separate_processes_take_at_once(two_people, tmp_path):  # noqa: F811
    alice, bo, origin = two_people
    text = _eight_tasks_text()
    _seed_plan(origin, tmp_path, text)
    _open(alice, origin, text)
    _open(bo, origin, text)
    ids = ["a1", "a2", "a3", "a4", "a5", "a6", "a7", "a8"]

    script = (
        "import json\n"
        "from plangraph import settings, taking\n"
        "NAME = settings.get('github.name')\n"
        f"IDS = {ids!r}\n"
        "out = []\n"
        "for nid in IDS:\n"
        "    try:\n"
        f"        r = taking.take({REL!r}, nid)\n"
        "        out.append({'task': nid, 'ok': True, 'taken': r['taken']})\n"
        "    except taking.NotFree as e:\n"
        "        out.append({'task': nid, 'ok': False, 'error': str(e)})\n"
        "print('RESULT ' + json.dumps(out))\n"
    )

    def run(person):
        return _as(person, script)

    with ThreadPoolExecutor(max_workers=2) as pool:
        fa = pool.submit(run, alice)
        fb = pool.submit(run, bo)
        alice_out, bo_out = fa.result(), fb.result()

    def parse(out):
        return json.loads(out.split("RESULT ", 1)[1].splitlines()[0])

    results = {"alice": parse(alice_out), "bo": parse(bo_out)}
    assert all(len(v) == 8 for v in results.values())

    # the final shared plan is the ground truth: every task has exactly one name on it
    final_text = _git(origin, "show", f"{shared.BRANCH}:{shared.FILE}") + "\n"
    fv = tmp_path / "final-vault"
    (fv / REL).parent.mkdir(parents=True, exist_ok=True)
    (fv / REL).write_text(final_text, encoding="utf-8")
    plan = model.load_plan(fv, REL)
    assert final_text.count("taken:: ") == 8
    assert final_text.count("taken_at:: ") == 8
    names = {nid: taking.holder(plan.nodes[nid]) for nid in ids}
    assert all(n in ("alice", "bo") for n in names.values()), names

    successes = {"alice": {}, "bo": {}}
    for who, rows in results.items():
        for row in rows:
            if row["ok"]:
                assert row["taken"] == who
                assert row["task"] not in successes["alice"] and row["task"] not in successes["bo"]
                successes[who][row["task"]] = row["taken"]
            else:
                assert row["error"]
    for nid in ids:
        told = [who for who in ("alice", "bo") if nid in successes[who]]
        assert len(told) == 1, (nid, told)          # exactly one person was told they got it
        assert told[0] == names[nid]                # and that is who the plan says has it
    for who in ("alice", "bo"):
        assert len(successes[who]) <= 4
        assert len(taking.held_by(plan, who)) == len(successes[who]) <= 4
