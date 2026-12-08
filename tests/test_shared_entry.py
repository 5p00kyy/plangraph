"""Shared entry files belong to no task.

A past run: the voice-screen card's `screen:` check could only pass if
`web/index.html` loaded the new module, but `index.html` was in no open task's `code::` — the card
correctly blocked itself.

The plan check warns when a `screen:` line looks at the plan's preview page and no open task owns
that page: `checks.validate_accept` given the plan's context (`checks.shared_entry_context` builds
it, `checks.shared_entry_problems` runs the check for the whole plan).

Covered (per brief): the warning fires when the entry is in no open task's code:: (exact and
directory ownership), stays quiet without context, with no preview: line, or when an open task
owns the page; done tasks' code:: doesn't count as open ownership.
"""
from plangraph.checks import (shared_entry_context, shared_entry_problems, validate_accept)
from plangraph.model import load_plan


def make_plan(tmp_path, text):
    v = tmp_path / "vault"
    v.mkdir(exist_ok=True)
    (v / "Plan.md").write_text(text)
    return load_plan(v, "Plan.md")


UNOWNED = """---
preview: index.html
preview_root: web
---
# P

## Voice
code:: web/voice.js
accept:: screen: no-page-errors ?screen=voice
"""

OWNED_DIR = """---
preview: index.html
preview_root: web
---
# P

## Page
code:: web
accept:: screen: no-bars
"""

OWNED_EXACT = """---
preview: index.html
preview_root: web
---
# P

## Page
code:: web/index.html
accept:: screen: no-bars
"""

DONE_OWNER = """---
preview: index.html
preview_root: web
---
# P

## Page
status:: done
code:: web
accept:: run: true

## Voice
accept:: screen: no-bars
"""

NO_PREVIEW = """
# P

## Voice
accept:: screen: no-bars
"""

# the page is the SECOND anchor: `code::` is a list field, so a page owned after the first
# anchor is still owned (the reviewer's false-positive repro)
SECOND_ANCHOR_COMMA = """---
preview: index.html
preview_root: web
---
# P

## Page
code:: web/a.js, web/index.html
accept:: screen: no-bars
"""

SECOND_ANCHOR_TWO_LINES = """---
preview: index.html
preview_root: web
---
# P

## Page
code:: web/a.js
code:: web/index.html
accept:: screen: no-bars
"""

DOT_ROOT = """---
preview: index.html
preview_root: .
---
# P

## Page
code:: index.html
accept:: screen: no-bars
"""

FOLDER_PREVIEW = """---
preview: web
---
# P

## Page
code:: web
accept:: screen: no-bars
"""


# ---------------------------------------------------------------- the shared-entry warning

def test_context_applies_preview_root_and_collects_open_owners(tmp_path):
    entry, owned = shared_entry_context(make_plan(tmp_path, OWNED_DIR))
    assert entry == "web/index.html"          # preview: plus preview_root: is the repo-relative page
    assert owned == ["web"]


def test_done_nodes_do_not_own(tmp_path):
    text = """---
preview: index.html
preview_root: web
---
# P

## Page
code:: web
accept:: screen: no-bars

## Shipped
status:: done
code:: web/index.html
"""
    entry, owned = shared_entry_context(make_plan(tmp_path, text))
    assert entry == "web/index.html"
    assert owned == ["web"]


def test_unowned_entry_warns(tmp_path):
    got = shared_entry_problems(make_plan(tmp_path, UNOWNED))
    assert len(got) == 1
    assert got[0]["code"] == "shared-entry"
    assert got[0]["node"] == "voice"
    assert "web/index.html" in got[0]["msg"]      # names the page
    assert "code::" in got[0]["msg"]             # says where ownership would fix it


def test_open_task_owning_the_page_keeps_it_quiet(tmp_path):
    assert shared_entry_problems(make_plan(tmp_path, OWNED_DIR)) == []      # directory anchor
    assert shared_entry_problems(make_plan(tmp_path, OWNED_EXACT)) == []    # exact file anchor


def test_done_ownership_does_not_count(tmp_path):
    # web/ is owned only by a done card: the open Voice card still looks at a page nobody may edit
    got = shared_entry_problems(make_plan(tmp_path, DONE_OWNER))
    assert [p["node"] for p in got] == ["voice"]


def test_no_preview_line_never_warns(tmp_path):
    entry, owned = shared_entry_context(make_plan(tmp_path, NO_PREVIEW))
    assert entry == ""
    assert shared_entry_problems(make_plan(tmp_path, NO_PREVIEW)) == []


def test_page_owned_as_second_anchor_comma_form(tmp_path):
    # `code:: web/a.js, web/index.html` is one list of two anchors; the page is the second
    entry, owned = shared_entry_context(make_plan(tmp_path, SECOND_ANCHOR_COMMA))
    assert entry == "web/index.html"
    assert owned == ["web/a.js", "web/index.html"]
    assert shared_entry_problems(make_plan(tmp_path, SECOND_ANCHOR_COMMA)) == []


def test_page_owned_as_second_anchor_two_lines(tmp_path):
    # repeatable field: one anchor per `code::` line
    entry, owned = shared_entry_context(make_plan(tmp_path, SECOND_ANCHOR_TWO_LINES))
    assert entry == "web/index.html"
    assert owned == ["web/a.js", "web/index.html"]
    assert shared_entry_problems(make_plan(tmp_path, SECOND_ANCHOR_TWO_LINES)) == []


def test_dot_preview_root_is_the_repo_itself(tmp_path):
    # see.serve_base: a "." root serves the repo, so entry is index.html, not ./index.html
    entry, owned = shared_entry_context(make_plan(tmp_path, DOT_ROOT))
    assert entry == "index.html"
    assert owned == ["index.html"]
    assert shared_entry_problems(make_plan(tmp_path, DOT_ROOT)) == []


def test_folder_preview_is_its_index_html(tmp_path):
    # see.preview_target: `preview: web` (a folder) is served as web/index.html
    entry, owned = shared_entry_context(make_plan(tmp_path, FOLDER_PREVIEW))
    assert entry == "web/index.html"
    assert owned == ["web"]
    assert shared_entry_problems(make_plan(tmp_path, FOLDER_PREVIEW)) == []


# ---------------------------------------------------------------- validate_accept, given context

def test_validate_accept_shared_entry_fires_without_owners():
    probs = validate_accept(["screen: no-page-errors"], entry="web/index.html", open_owned=[])
    assert [p["code"] for p in probs] == ["shared-entry"]
    assert probs[0]["line"] == "screen: no-page-errors"
    assert "web/index.html" in probs[0]["msg"]


def test_validate_accept_shared_entry_quiet_with_owner():
    assert validate_accept(["screen: no-page-errors"], entry="web/index.html", open_owned=["web"]) == []
    assert validate_accept(["screen: no-page-errors"], entry="web/index.html",
                           open_owned=["web/index.html"]) == []


def test_validate_accept_shared_entry_quiet_without_context():
    # today's dispatch preflight call passes no context: line rules only, no new warning
    assert validate_accept(["screen: no-page-errors"]) == []
    assert validate_accept(["screen: no-page-errors"], entry="web/index.html") == []
    assert validate_accept(["screen: no-page-errors"], entry="web/index.html", open_owned=None) == []
    assert validate_accept(["screen: no-page-errors"], open_owned=[]) == []      # no entry: nothing to warn about


def test_validate_accept_non_screen_lines_are_quiet_with_context():
    assert validate_accept(["run: .venv/bin/python -m pytest -q", "you: looks right"],
                           entry="web/index.html", open_owned=[]) == []
