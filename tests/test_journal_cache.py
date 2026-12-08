"""journal.read_entries keeps parsed entries per file: an unchanged file is not re-parsed, an appended one
parses only the new tail, and any other change (shrink, replace) reads it from the start. Callers get
their own copies, so one caller tagging entries never shows up in another's read."""
import json
import os

import pytest

from plangraph import journal

PLAN = "Projects/Alpha/Plan.md"


@pytest.fixture
def jdir(tmp_path, monkeypatch):
    monkeypatch.setenv("PLANGRAPH_JOURNAL_DIR", str(tmp_path))
    journal._ENTRY_CACHE.clear()
    yield tmp_path
    journal._ENTRY_CACHE.clear()


def _add(kind: str, **kw) -> None:
    journal.append(journal.envelope(kind, PLAN, actor="t", **kw))


def test_appends_are_seen_and_only_the_tail_is_parsed(jdir, monkeypatch):
    _add("factory.heartbeat", n=1)
    _add("factory.landed", node="a")
    assert [e["kind"] for e in journal.read_entries(PLAN)] == ["factory.heartbeat", "factory.landed"]
    parsed: list[int] = []
    real = journal._parse_lines
    monkeypatch.setattr(journal, "_parse_lines", lambda raw, out: (parsed.append(raw.count(b"\n")), real(raw, out)))
    assert len(journal.read_entries(PLAN)) == 2
    assert parsed == []                                    # unchanged: nothing parsed
    _add("factory.heartbeat", n=2)
    got = journal.read_entries(PLAN)
    assert [e.get("n") for e in got] == [1, None, 2]
    assert parsed == [1]                                   # only the appended line


def test_kinds_filter_and_legacy_entries(jdir):
    f = journal.plan_file(PLAN)
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(json.dumps({"ops": []}) + "\n")           # pre-envelope: reads as plan.apply
    _add("factory.landed", node="a")
    assert len(journal.read_entries(PLAN, kinds=["plan.apply"])) == 1
    assert [e["node"] for e in journal.read_entries(PLAN, kinds=["factory.landed"])] == ["a"]


def test_callers_get_their_own_copies(jdir):
    _add("factory.landed", node="a")
    first = journal.read_entries(PLAN)
    first[0]["_i"] = 7
    first[0]["node"] = "changed"
    again = journal.read_entries(PLAN)
    assert "_i" not in again[0] and again[0]["node"] == "a"


def test_a_torn_last_line_is_picked_up_once_it_is_whole(jdir):
    _add("factory.landed", node="a")
    f = journal.plan_file(PLAN)
    line = json.dumps(journal.envelope("factory.landed", PLAN, node="b"))
    with f.open("a") as fh:
        fh.write(line[:20])                                # a write still in flight
    assert [e["node"] for e in journal.read_entries(PLAN)] == ["a"]
    with f.open("a") as fh:
        fh.write(line[20:] + "\n")
    assert [e["node"] for e in journal.read_entries(PLAN)] == ["a", "b"]


def test_a_rewritten_or_shrunk_file_is_read_from_the_start(jdir):
    _add("factory.landed", node="a")
    _add("factory.landed", node="b")
    assert len(journal.read_entries(PLAN)) == 2
    f = journal.plan_file(PLAN)
    tmp = f.with_suffix(".new")
    tmp.write_text(json.dumps(journal.envelope("factory.landed", PLAN, node="z")) + "\n")
    os.replace(tmp, f)                                     # a new file in its place
    assert [e["node"] for e in journal.read_entries(PLAN)] == ["z"]
    f.write_text("")                                       # shrunk to nothing
    assert journal.read_entries(PLAN) == []


def test_a_missing_journal_is_empty(jdir):
    assert journal.read_entries("Projects/Nope/Plan.md") == []
