"""Suggest only what can be taken, and list each command once in what `take` shows.

Covers `taking.suggest` refusing a task that is still waiting on another with the sentence `take` gives
(and writing nothing), `taking.take` listing a command that appears as both a task's `run:` and the plan's
`test:` once in the order it first appears, the kept command texts and the "Looks fine" comparison staying
as they were (a plan taken earlier does not suddenly ask for a look), and a suggestion that was written
while the task was free staying in the file once the task starts waiting and clearing when anyone takes it.
"""
from __future__ import annotations

import json
import os
import time

import pytest

from plangraph import journal, localnotes, model, mcp_server, people, service, settings, shared, taking

REL = "Shared/suggest.md"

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

REPEAT_TEXT = """---
type: plan
test: pytest -q plan-test
setup: setup.sh
---
# Repeated commands plan

## Build it
id:: build
status:: next
accept:: run: pytest -q tests/a.py
accept:: run: pytest -q plan-test
accept:: run: pytest -q tests/a.py
"""

LATER_TEXT = """---
type: plan
---
# Waiting later plan

## Add farewell
id:: farewell
status:: next

## Add greeting
id:: greeting
status:: next
"""


@pytest.fixture(autouse=True)
def _machine_state(tmp_path, monkeypatch):
    """A vault, state folder, journal and settings file of this test only; the name is alice."""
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


def _put(text: str) -> None:
    p = service.VAULT / REL
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")


def _text() -> str:
    return (service.VAULT / REL).read_text(encoding="utf-8")


def _load():
    return model.load_plan(service.VAULT, REL)


# ---- suggest refuses what cannot be taken --------------------------------------------------------------

def test_suggest_refuses_a_waiting_task_with_the_sentence_take_gives():
    _put(WAIT_TEXT)
    before = _text()
    with pytest.raises(taking.NotFree) as exc:
        taking.suggest(REL, "checkout", "alice")
    assert str(exc.value) == "This waits on Payment page, which bo has"
    with pytest.raises(taking.NotFree) as taken:
        taking.take(REL, "checkout")
    assert str(exc.value) == str(taken.value)
    assert _text() == before
    assert "suggested::" not in _text()
    assert journal.read_entries(REL, kinds=["plan.apply"]) == []


def test_suggest_refuses_a_task_waiting_on_a_task_the_suggester_holds():
    _put(WAIT_TEXT.replace("taken:: bo", "taken:: alice"))
    with pytest.raises(taking.NotFree) as exc:
        taking.suggest(REL, "checkout", "bo")
    assert str(exc.value) == "This waits on Payment page, which you have"
    with pytest.raises(taking.NotFree) as taken:
        taking.take(REL, "checkout")
    assert str(exc.value) == str(taken.value)


def test_suggest_refuses_a_task_waiting_on_an_unheld_finished_away_task():
    _put(WAIT_TEXT.replace("taken:: bo\n", "").replace("taken_at:: 2026-12-22T14:05Z\n", ""))
    before = _text()
    with pytest.raises(taking.NotFree) as exc:
        taking.suggest(REL, "checkout", "bo")
    assert str(exc.value) == "'Checkout form' waits on Payment page first."
    with pytest.raises(taking.NotFree) as taken:
        taking.take(REL, "checkout")
    assert str(exc.value) == str(taken.value)
    assert _text() == before
    assert "suggested::" not in _text()


def test_suggest_refuses_a_task_that_is_not_ready():
    _put(WAIT_TEXT.replace("needs:: payment\n", "")
                .replace("id:: checkout\nstatus:: next", "id:: checkout\nstatus:: active"))
    before = _text()
    with pytest.raises(taking.NotFree) as exc:
        taking.suggest(REL, "checkout", "bo")
    assert str(exc.value) == "'Checkout form' is not ready to be taken (active)."
    assert _text() == before


# ---- take lists each command once ----------------------------------------------------------------------

def test_take_lists_each_command_once_in_the_order_it_first_appears():
    _put(REPEAT_TEXT)
    raw = taking.commands(_load(), "build")
    assert raw == ["pytest -q tests/a.py", "pytest -q plan-test", "pytest -q tests/a.py",
                   "pytest -q plan-test", "setup.sh"]

    res = taking.take(REL, "build")
    assert res["commands"] == ["pytest -q tests/a.py", "pytest -q plan-test", "setup.sh"]

    # the command line shows the same list, each line once
    out = mcp_server.plan_take(REL, "build")
    lines = out.splitlines()
    assert lines[1:] == ["It runs:", "- pytest -q tests/a.py", "- pytest -q plan-test", "- setup.sh"]


def test_take_keeps_every_command_in_local_notes_and_asks_for_no_look():
    _put(REPEAT_TEXT)
    raw = taking.commands(_load(), "build")
    taking.take(REL, "build")
    # what take records keeps the repeat, so the comparison with the plan is unchanged
    assert taking.seen_commands(REL, "build") == raw
    assert taking.commands_changed(_load(), "build") == []
    # looking again marks the same list seen and does not ask for a look either
    res = taking.seen(REL, "build")
    assert res["changed"] == []
    assert taking.commands_changed(_load(), "build") == []
    assert taking.seen_commands(REL, "build") == raw


def test_a_task_taken_on_an_earlier_version_does_not_ask_for_a_look():
    _put(REPEAT_TEXT)
    raw = taking.commands(_load(), "build")
    taking.take(REL, "build")
    # notes an earlier version kept: the full list with the repeat, and no split beside it
    localnotes.set_node(REL, "build", taking.NOTES_COMMANDS, json.dumps(raw, ensure_ascii=False))
    localnotes.set_node(REL, "build", taking.NOTES_COMMANDS_AT, "")
    localnotes.set_node(REL, "build", taking.NOTES_COMMANDS_PARTS, "")
    assert taking.commands_changed(_load(), "build") == []
    assert taking.seen_commands(REL, "build") == raw


# ---- a suggestion on a free task that later starts waiting ---------------------------------------------

def test_a_suggestion_stays_when_the_task_starts_waiting_and_clears_when_anyone_takes():
    _put(LATER_TEXT)
    res = taking.suggest(REL, "greeting", "bo")
    assert res["suggested"] == "bo"
    assert "suggested:: bo" in _text()

    # someone adds a `needs::` to the task: it now waits on another task
    service.apply(REL, [{"op": "set", "node": "greeting", "field": "needs", "value": "farewell"}])
    plan = _load()
    assert plan.nodes["greeting"].f("suggested") == "bo"
    assert taking.holder(plan.nodes["greeting"]) == ""

    # suggesting it again (or taking it) is refused, and the suggestion stays in the file
    before = _text()
    with pytest.raises(taking.NotFree) as exc:
        taking.suggest(REL, "greeting", "alice")
    assert str(exc.value) == "'Add greeting' waits on Add farewell first."
    with pytest.raises(taking.NotFree) as taken:
        taking.take(REL, "greeting")
    assert str(exc.value) == str(taken.value)
    assert _text() == before
    assert "suggested:: bo" in _text()

    # once the task it waits on is done, anyone who takes it clears the suggestion
    service.apply(REL, [{"op": "status", "node": "farewell", "value": "done"}])
    res = taking.take(REL, "greeting")
    assert res["taken"] == "alice"
    assert "suggested::" not in _text()
    assert "taken:: alice" in _text()
