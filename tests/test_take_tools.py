"""Taking a task, handing it back and suggesting it from the command line and from an agent.

Covers `plangraph take|hand-back|suggest <plan> <task>`, the same three as actions on the `plan` tool
(no new tools on the always-loaded surface), `plan_next` on a shared plan leading with three groups
(yours, free, what the other person has), and the adversarial lookups: a task asked for by title or by
the id it had before a rename, where two tasks match and both are named and neither is taken.
"""
from __future__ import annotations

import asyncio
import json
import os
import re
import time
from pathlib import Path

import pytest

from plangraph import cli, journal, mcp_server as m, overlays, people, service, settings, shared
from plangraph.model import sha

REL = "Shared/app.md"

SHARED_TEXT = """---
type: plan
test: pytest -q plan-test
---
# Two people

## First task
id:: first
status:: next
suggested:: bo
accept:: run: pytest -q tests/test_first.py

## Second task
id:: second
status:: next
taken:: bo
taken_at:: 2026-12-22T14:05Z
accept:: run: true

## Third task
id:: third
status:: next
taken:: alice
taken_at:: 2026-12-22T14:06Z
accept:: run: true

## Fourth task
id:: fourth
status:: next
accept:: run: true
"""

DUPLICATE_TITLE_TEXT = """---
type: plan
---
# Two doors

## Fix the door
id:: door-a
status:: next
taken:: alice
taken_at:: 2026-12-22T14:05Z
accept:: run: true

## Fix the door
id:: door-b
status:: next
taken:: alice
taken_at:: 2026-12-22T14:06Z
accept:: run: true
"""

RENAMED_BASE = """---
type: plan
---
# Two payments

## Payment page
status:: next
accept:: run: true
"""


@pytest.fixture(autouse=True)
def lab(tmp_path, monkeypatch):
    """One machine as alice: a vault, state folder, settings file, and a shared plan with faked pull/push."""
    old_tz = os.environ.get("TZ")
    os.environ["TZ"] = "Australia/Brisbane"
    time.tzset()
    vault = tmp_path / "vault"
    vault.mkdir()
    home = tmp_path / "hermes"
    home.mkdir()
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("PLANGRAPH_JOURNAL_DIR", str(tmp_path / "journal"))
    monkeypatch.setenv("PLANGRAPH_VAULT", str(vault))
    monkeypatch.setenv("PLANGRAPH_CONFIG", str(tmp_path / "settings.yaml"))
    monkeypatch.setattr(service, "VAULT", vault)
    monkeypatch.setattr(overlays, "HERMES", home)
    monkeypatch.setattr(overlays, "kanban_lookup", lambda ids: {})
    shared._STATE_CACHE.clear()
    journal._ENTRY_CACHE.clear()
    service._VIEW_CACHE.clear()
    people._LOGIN.clear()
    settings.save({"github.name": "alice"})
    lab = type("Lab", (), {})()
    lab.tmp, lab.vault = tmp_path, vault
    lab.pushes, lab.pull = [], {"text": None}

    def fake_pull(rel):
        if lab.pull["text"] is not None:
            p = vault / rel
            p.write_text(lab.pull["text"], encoding="utf-8")
            lab.pull["text"] = None
            return True
        return False

    def fake_push(rel, text, message):
        lab.pushes.append(text)
        return True

    monkeypatch.setattr(shared, "pull", fake_pull)
    monkeypatch.setattr(shared, "push", fake_push)
    monkeypatch.setattr(service, "_push_wait", lambda: None)
    monkeypatch.setattr(service, "refresh_canvas", lambda rel: None)
    monkeypatch.setattr(journal, "record", lambda *a, **k: None)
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


def _share(lab, text: str, rel: str = REL) -> None:
    """Register `rel` as shared on this machine (the clone folder exists; git is faked in `lab`)."""
    from plangraph import paths
    clone = lab.tmp / "clone"
    clone.mkdir(exist_ok=True)
    d = paths.state_dir()
    d.mkdir(parents=True, exist_ok=True)
    state = d / shared.STATE_NAME
    data = json.loads(state.read_text(encoding="utf-8")) if state.is_file() else {}
    data[rel] = {"url": "https://example.test/repo", "clone": str(clone), "seen": sha(text)}
    state.write_text(json.dumps(data), encoding="utf-8")
    shared._STATE_CACHE.clear()


def _section(text: str, title: str) -> str:
    """The part of a plan file from `## <title>` to the next `## ` heading."""
    marker = f"## {title}"
    i = text.index(marker) + len(marker)
    rest = text[i:]
    j = rest.find("\n## ")
    return rest if j < 0 else rest[:j]


def _run(capsys, *argv):
    code = cli.main(list(argv))
    cap = capsys.readouterr()
    assert "Traceback" not in cap.out + cap.err
    return code, cap.out.strip()


def _renamed(lab) -> None:
    """A task called 'Payment page' renamed to 'Billing page' (old id `payment-page` pinned), then a new
    'Payment page' task added (id `payment-page-2`): both answer to 'Payment page'."""
    _put(RENAMED_BASE)
    service.apply(REL, [{"op": "rename", "node": "payment-page", "title": "Billing page"}], actor="alice")
    service.apply(REL, [{"op": "add", "parent": "root", "title": "Payment page",
                         "fields": {"status": "next", "accept": ["run: true"]}}], actor="alice")
    text = (lab.vault / REL).read_text(encoding="utf-8")
    assert "id:: payment-page\n" in text and "id:: payment-page-2\n" in text, text
    _share(lab, text)


def _same_title_auto_ids(lab) -> None:
    """Two tasks titled 'Docs', the first with no id:: of its own, so the first task's id is also the other
    task's title. An add refuses a second 'Docs', so this is a plan written by hand."""
    _put("---\ntype: plan\n---\n# Same name\n\n## Docs\nstatus:: next\naccept:: run: true\n\n"
         "## Docs\nid:: docs-2\nstatus:: next\naccept:: run: true\n")
    text = (lab.vault / REL).read_text(encoding="utf-8")
    _share(lab, text)


# ---- CLI: take ------------------------------------------------------------------------------------------

def test_cli_take_takes_the_task_clears_the_suggestion_and_shows_its_commands(lab, capsys):
    _put(SHARED_TEXT)
    _share(lab, SHARED_TEXT)
    code, out = _run(capsys, "take", REL, "first")
    assert code == 0, out
    lines = out.splitlines()
    assert re.fullmatch(r"Took First task \[first\] as alice, [A-Z][a-z]+ \d\d:\d\d\.", lines[0]), lines[0]
    assert lines[1:] == ["It runs:", "- pytest -q tests/test_first.py", "- pytest -q plan-test",
                         "Building it yourself? Name the branch feat/first, so the plan knows the "
                         "pull request is for this task."]
    text = (lab.vault / REL).read_text(encoding="utf-8")
    first = _section(text, "First task")
    assert "taken:: alice" in first and "taken_at::" in first and "suggested::" not in first
    assert lab.pushes and "taken:: alice" in lab.pushes[-1] and "suggested::" not in lab.pushes[-1]


def test_cli_take_accepts_a_title_case_insensitively_and_by_the_old_id_after_a_rename(lab, capsys):
    _put(SHARED_TEXT)
    _share(lab, SHARED_TEXT)
    code, out = _run(capsys, "take", REL, "first task")
    assert code == 0 and out.startswith("Took First task [first] as alice"), out
    assert "taken:: alice" in _section((lab.vault / REL).read_text(encoding="utf-8"), "First task")

    _renamed(lab)
    code, out = _run(capsys, "take", REL, "payment-page")
    assert code == 0 and out.startswith("Took Billing page [payment-page] as alice"), out
    billing = _section((lab.vault / REL).read_text(encoding="utf-8"), "Billing page")
    assert "taken:: alice" in billing


@pytest.mark.parametrize("case,token,ids", [
    ("duplicate-title", "Fix the door", ("door-a", "door-b")),
    ("renamed", "Payment page", ("payment-page", "payment-page-2")),
])
def test_cli_take_refuses_a_token_that_matches_two_tasks_and_names_both(lab, capsys, case, token, ids):
    if case == "duplicate-title":
        _put(DUPLICATE_TITLE_TEXT)
        _share(lab, DUPLICATE_TITLE_TEXT)
        before = DUPLICATE_TITLE_TEXT
    else:
        _renamed(lab)
        before = (lab.vault / REL).read_text(encoding="utf-8")
    code, out = _run(capsys, "take", REL, token)
    assert code == 1 and out.startswith("ERROR: "), out
    assert "matches more than one task" in out
    for nid in ids:
        assert f"[{nid}]" in out
    assert "Billing page" in out if case == "renamed" else "Fix the door" in out
    assert (lab.vault / REL).read_text(encoding="utf-8") == before      # neither was taken
    assert lab.pushes == []


BRANCH_LINE_TEXT = """---
type: plan
---
# Branch names

## Fix the landing lock
id:: landing-lock
status:: next
accept:: run: true

## Add the time picker
id:: show-time
status:: next
accept:: run: true
"""


def test_take_on_a_shared_plan_names_the_branch_to_build_by_hand(lab, capsys):
    _put(BRANCH_LINE_TEXT)
    _share(lab, BRANCH_LINE_TEXT)

    code, out = _run(capsys, "take", REL, "landing-lock")
    assert code == 0, out
    assert out.splitlines()[-1] == (
        "Building it yourself? Name the branch fix/landing-lock, so the plan knows the pull "
        "request is for this task.")

    out = m.plan("take", {"path": REL, "id": "show-time"})
    assert out.splitlines()[-1] == (
        "Building it yourself? Name the branch feat/show-time, so the plan knows the pull "
        "request is for this task.")


def test_take_on_a_plan_that_is_not_shared_names_no_branch(lab, capsys):
    _put(BRANCH_LINE_TEXT)
    code, out = _run(capsys, "take", REL, "show-time")
    assert code == 0, out
    assert out.startswith("Took Add the time picker [show-time] as alice"), out
    assert "Building it yourself?" not in out and "feat/" not in out


def test_a_bracketed_id_names_a_task_whose_id_is_another_tasks_title(lab, capsys):
    _same_title_auto_ids(lab)
    before = (lab.vault / REL).read_text(encoding="utf-8")
    for token in ("Docs", "docs", "#docs", "[[#docs]]"):
        code, out = _run(capsys, "take", REL, token)
        assert code == 1 and out.startswith("ERROR: ") and "matches more than one task" in out, (token, out)
        assert "Use the id in brackets: [docs] or [docs-2]." in out, (token, out)
    assert (lab.vault / REL).read_text(encoding="utf-8") == before and lab.pushes == []

    code, out = _run(capsys, "take", REL, "[docs]")
    assert code == 0 and out.startswith("Took Docs [docs] as alice"), out
    text = (lab.vault / REL).read_text(encoding="utf-8")
    first, second = text.split("## Docs")[1:]
    assert "taken:: alice" in first and "taken::" not in second

    code, out = _run(capsys, "hand-back", REL, "[docs]")
    assert code == 0 and out == "Handed back Docs [docs].", out
    code, out = _run(capsys, "suggest", REL, "[docs-2]", "bo")
    assert code == 0 and out == "Suggested bo for Docs [docs-2].", out

    out = m.plan("take", {"path": REL, "id": "[docs-2]"})
    assert out.startswith("Took Docs [docs-2] as alice"), out
    out = m.plan("hand_back", {"path": REL, "id": "[docs-2]"})
    assert out == "Handed back Docs [docs-2].", out

    code, out = _run(capsys, "take", REL, "[nope]")
    assert code == 1 and out.startswith("ERROR: no task '[nope]' in this plan"), out


def test_a_bracketed_id_names_the_old_id_after_a_rename(lab, capsys):
    _renamed(lab)
    code, out = _run(capsys, "take", REL, "Payment page")
    assert code == 1 and "Use the id in brackets: [payment-page] or [payment-page-2]." in out, out
    code, out = _run(capsys, "take", REL, "[payment-page]")
    assert code == 0 and out.startswith("Took Billing page [payment-page] as alice"), out


HASH_TITLES_TEXT = """---
type: plan
---
# Hash titles

## Client
id:: client
status:: next
accept:: run: true

## Port the C# client
id:: csharp
status:: next
accept:: run: true

## Fix crash #12
id:: crash12
status:: next
accept:: run: true
"""


def test_a_title_containing_a_hash_matches_whole_before_any_anchor_is_cut(lab, capsys):
    _put(HASH_TITLES_TEXT)
    _share(lab, HASH_TITLES_TEXT)

    out = m.plan("take", {"path": REL, "id": "Port the C# client"})
    assert out.startswith("Took Port the C# client [csharp] as alice"), out
    text = (lab.vault / REL).read_text(encoding="utf-8")
    assert "taken:: alice" in _section(text, "Port the C# client")
    assert "taken::" not in _section(text, "Client")            # Client is not what the title reached

    code, out = _run(capsys, "hand-back", REL, "Port the C# client")
    assert code == 0 and out == "Handed back Port the C# client [csharp].", out

    code, out = _run(capsys, "take", REL, "Fix crash #12")
    assert code == 0 and out.startswith("Took Fix crash #12 [crash12] as alice"), out
    text = (lab.vault / REL).read_text(encoding="utf-8")
    assert "taken:: alice" in _section(text, "Fix crash #12")
    assert "taken::" not in _section(text, "Client")

    # the reference forms still cut at '#' and name the task by its id
    code, out = _run(capsys, "hand-back", REL, "#crash12")
    assert code == 0 and out == "Handed back Fix crash #12 [crash12].", out
    out = m.plan("suggest", {"path": REL, "id": "[[#crash12]]", "person": "bo"})
    assert out == "Suggested bo for Fix crash #12 [crash12].", out
    assert "suggested:: bo" in _section((lab.vault / REL).read_text(encoding="utf-8"), "Fix crash #12")

    code, out = _run(capsys, "take", REL, "Client")
    assert code == 0 and out.startswith("Took Client [client] as alice"), out


def test_cli_take_refuses_a_task_the_other_person_holds_and_an_unknown_one(lab, capsys):
    _put(SHARED_TEXT)
    _share(lab, SHARED_TEXT)
    code, out = _run(capsys, "take", REL, "second")
    assert code == 1 and out.startswith("ERROR: bo has had this since "), out
    assert lab.pushes == []
    assert (lab.vault / REL).read_text(encoding="utf-8") == SHARED_TEXT

    code, out = _run(capsys, "take", REL, "no-such-task")
    assert code == 1 and out.startswith("ERROR: no task 'no-such-task' in this plan"), out


# ---- CLI: hand-back -------------------------------------------------------------------------------------

def test_cli_hand_back_hands_your_task_back_and_refuses_the_others(lab, capsys):
    _put(SHARED_TEXT)
    _share(lab, SHARED_TEXT)
    code, out = _run(capsys, "hand-back", REL, "Third task")
    assert code == 0 and out == "Handed back Third task [third].", out
    text = (lab.vault / REL).read_text(encoding="utf-8")
    third = _section(text, "Third task")
    assert "taken::" not in third and "taken_at::" not in third
    assert "taken:: bo" in _section(text, "Second task")           # the other person's hold stays

    code, out = _run(capsys, "hand-back", REL, "second")
    assert code == 1 and out.startswith("ERROR: bo has had this since "), out
    code, out = _run(capsys, "hand-back", REL, "fourth")
    assert code == 1 and "nothing to hand back" in out, out


# ---- CLI: suggest ---------------------------------------------------------------------------------------

def test_cli_suggest_names_a_person_for_a_free_task_and_holds_nothing(lab, capsys):
    _put(SHARED_TEXT)
    _share(lab, SHARED_TEXT)
    code, out = _run(capsys, "suggest", REL, "fourth", "bo")
    assert code == 0 and out == "Suggested bo for Fourth task [fourth].", out
    assert "suggested:: bo" in _section((lab.vault / REL).read_text(encoding="utf-8"), "Fourth task")
    assert "taken::" not in _section((lab.vault / REL).read_text(encoding="utf-8"), "Fourth task")

    code, out = _run(capsys, "suggest", REL, "fourth", "not a name")
    assert code == 1 and out.startswith("ERROR: ") and "not a GitHub name" in out, out
    code, out = _run(capsys, "suggest", REL, "second", "bo")
    assert code == 1 and out.startswith("ERROR: bo has had this since "), out


def test_cli_suggest_with_two_arguments_still_asks_the_planner_for_a_split(lab, capsys, monkeypatch):
    from plangraph import suggest
    _put(SHARED_TEXT)
    _share(lab, SHARED_TEXT)
    seen = []
    monkeypatch.setattr(suggest, "suggest_split",
                        lambda path, id, hint="": seen.append((path, id, hint))
                        or {"ok": False, "error": "no planner here", "raw": ""})
    before = (lab.vault / REL).read_text(encoding="utf-8")
    code, out = _run(capsys, "suggest", REL, "fourth")
    assert code == 1 and out.startswith("ERROR: no planner here"), out
    assert len(seen) == 1 and seen[0][1] == "fourth" and seen[0][2] == ""
    assert (lab.vault / REL).read_text(encoding="utf-8") == before     # the split path wrote nothing


# ---- the agent surface: actions on the one `plan` tool --------------------------------------------------

def test_plan_tool_takes_hands_back_and_suggests(lab):
    _put(SHARED_TEXT)
    _share(lab, SHARED_TEXT)
    out = m.plan("take", {"path": REL, "id": "first"})
    assert out.startswith("Took First task [first] as alice"), out
    assert m.result_violations(out) == []
    assert "taken:: alice" in _section((lab.vault / REL).read_text(encoding="utf-8"), "First task")

    out = m.plan("suggest", {"path": REL, "id": "fourth", "person": "bo"})
    assert out == "Suggested bo for Fourth task [fourth].", out
    assert "suggested:: bo" in _section((lab.vault / REL).read_text(encoding="utf-8"), "Fourth task")

    out = m.plan("hand_back", {"path": REL, "id": "first"})
    assert out == "Handed back First task [first].", out
    assert "taken::" not in _section((lab.vault / REL).read_text(encoding="utf-8"), "First task")


def test_leading_hash_title_with_an_explicit_id(lab, capsys):
    text = "---\ntype: plan\n---\n# Issues\n\n## #9 Pinned\nid:: pinned\nstatus:: next\naccept:: run: true\n"
    _put(text)
    _share(lab, text)
    out = m.plan("take", {"path": REL, "id": "#9 pinned"})
    assert out.startswith("Took #9 Pinned [pinned] as alice"), out
    assert "taken:: alice" in lab.pushes[-1]
    assert _run(capsys, "hand-back", REL, "#9 Pinned") == (0, "Handed back #9 Pinned [pinned].")


def test_leading_hash_title_and_anchor_collision_takes_neither(lab, capsys):
    text = ("---\ntype: plan\n---\n# Issues\n\n"
            "## #12 Fix crash\nid:: crash\nstatus:: next\naccept:: run: true\n\n"
            "## 12 Fix crash\nid:: other\nstatus:: next\naccept:: run: true\n")
    path = _put(text)
    _share(lab, text)
    code, out = _run(capsys, "take", REL, "#12 Fix crash")
    assert code == 1 and "matches more than one task" in out, out
    assert "'#12 Fix crash' [crash]" in out and "'12 Fix crash' [other]" in out
    assert path.read_text(encoding="utf-8") == text and lab.pushes == []


def test_plan_tool_takes_a_title_or_old_id_and_refuses_two_matches(lab):
    _renamed(lab)
    out = m.plan("take", {"path": REL, "id": "payment-page"})
    assert out.startswith("Took Billing page [payment-page] as alice"), out

    before = (lab.vault / REL).read_text(encoding="utf-8")
    out = m.plan("take", {"path": REL, "id": "Payment page"})
    assert out.startswith("ERROR: ") and "matches more than one task" in out, out
    assert "[payment-page]" in out and "[payment-page-2]" in out
    assert (lab.vault / REL).read_text(encoding="utf-8") == before


def test_plan_tool_names_both_tasks_and_changes_nothing_on_an_ambiguous_title(lab):
    _put(DUPLICATE_TITLE_TEXT)
    _share(lab, DUPLICATE_TITLE_TEXT)
    calls = [
        m.plan("take", {"path": REL, "id": "Fix the door"}),
        m.plan("hand_back", {"path": REL, "id": "Fix the door"}),
        m.plan("suggest", {"path": REL, "id": "Fix the door", "person": "bo"}),
    ]
    for out in calls:
        assert out.startswith("ERROR: ") and "matches more than one task" in out, out
        assert "[door-a]" in out and "[door-b]" in out
    assert (lab.vault / REL).read_text(encoding="utf-8") == DUPLICATE_TITLE_TEXT
    assert lab.pushes == []


def test_plan_tool_answers_plain_errors_and_adds_no_new_tool(lab):
    _put(SHARED_TEXT)
    _share(lab, SHARED_TEXT)
    assert m.plan("take", {"path": REL, "id": "second"}).startswith("ERROR: bo has had this since ")
    assert m.plan("hand_back", {"path": REL, "id": "second"}).startswith("ERROR: bo has had this since ")
    assert m.plan("take", {"path": REL}) == "ERROR: plan(take) needs args: id"
    assert m.plan("suggest", {"path": REL, "id": "fourth"}) == "ERROR: plan(suggest) needs args: person"
    unknown = m.plan("explode")
    assert unknown.startswith("ERROR: unknown action") and "take, hand_back, suggest" in unknown

    names = {t.name for t in asyncio.run(m.mcp.list_tools())}
    assert not ({"take", "hand_back", "suggest", "plan_take", "plan_hand_back", "plan_suggest"} & names)
    assert "plan" in names
    m.check_budget()          # the surface stays under the budget with the three new actions


# ---- plan_next on a shared plan -------------------------------------------------------------------------

def test_plan_next_on_a_shared_plan_leads_with_yours_free_and_the_others(lab):
    _put(SHARED_TEXT)
    _share(lab, SHARED_TEXT)
    out = m.plan_next(REL)
    lines = out.splitlines()
    assert lines[0] == "Yours (1):" and lines[1] == "- Third task [third]", lines[:4]
    assert "Free (2):" in lines and "- First task [first]" in lines and "- Fourth task [fourth]" in lines
    assert "bo has (1):" in lines and "- Second task [second]" in lines
    assert out.index("Yours (") < out.index("Free (") < out.index("bo has (")
    assert "Ready now" not in out
    assert f"Waves ({len(m.svc.view(REL)['waves'])})" in out

    capped = m.plan_next_tool(REL)
    assert capped.startswith("Yours (1):\n- Third task [third]\nFree (2):"), capped[:80]
    assert m.result_violations(capped) == []


BLOCKED_AHEAD_TEXT = (
    "---\ntype: plan\n---\n# Blocked ahead\n\n"
    + "".join(f"## Blocked {i}\nid:: b{i}\nstatus:: next\nneeds:: real\naccept:: run: true\n\n"
              for i in range(1, 7))
    + "## Pick the route\nid:: pick\nkind:: decision\nstatus:: next\n\n"
    + "## Real\nid:: real\nstatus:: next\naccept:: run: true\n"
)


def test_plan_next_free_lists_only_takeable_tasks_and_a_ready_decision_stays_visible(lab):
    _put(BLOCKED_AHEAD_TEXT)
    _share(lab, BLOCKED_AHEAD_TEXT)
    out = m.plan_next(REL)
    lines = out.splitlines()
    assert "Free (1):" in lines, lines[:12]
    i = lines.index("Free (1):")
    assert lines[i + 1] == "- Real [real]", lines[i:i + 4]
    assert lines[i + 2] == "Decisions (1):" and lines[i + 3] == "- Pick the route [pick]", lines[i:i + 5]
    assert not any(line.startswith("- Blocked") for line in lines)   # nothing blocked is offered as free

    # what Free offers can be taken; what it left out is refused
    assert m.plan("take", {"path": REL, "id": "b1"}).startswith("ERROR: 'Blocked 1' waits on Real first")
    assert "is a decision" in m.plan("take", {"path": REL, "id": "pick"})
    assert m.plan_next_tool(REL).startswith(
        "Yours (0):\n- nothing\nFree (1):\n- Real [real]\nDecisions (1):\n- Pick the route [pick]")
    assert m.plan("take", {"path": REL, "id": "real"}).startswith("Took Real [real] as alice")


def test_plan_next_on_a_plan_that_is_not_shared_has_no_groups(lab):
    _put(SHARED_TEXT)
    out = m.plan_next(REL)
    assert out.startswith("Ready now ("), out[:60]
    assert "Yours (" not in out and "bo has" not in out


def test_plan_next_keeps_the_three_groups_short_on_a_big_shared_plan(lab):
    parts = ["---", "type: plan", "---", "# Big shared plan", ""]
    for i in range(1, 13):
        parts += [f"## Task {i}", f"id:: t{i}", "status:: next", "accept:: run: true", ""]
    parts += ["## Held by bo", "id:: held", "status:: next", "taken:: bo",
              "taken_at:: 2026-12-22T14:05Z", "accept:: run: true", ""]
    text = "\n".join(parts)
    _put(text)
    _share(lab, text)
    out = m.plan_next_tool(REL)
    assert "Free (12):" in out and "- ... 7 more; plan_show for the tree" in out, out[:400]
    assert "bo has (1):" in out and "- Held by bo [held]" in out
    assert "Ready now" not in out
    assert len(out) < m.RESULT_BUDGET and m.result_violations(out) == []
