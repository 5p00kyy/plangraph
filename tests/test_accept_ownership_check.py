"""The accept-foreign-file check: an accept:: line naming a repo file no open task owns.

Three cards stopped as scope violations because their hand-written
accept lines ran `pytest tests/test_x.py` with that test file in no node's code::. The
plan check must flag it at plan-write time (warn), and escalate to error when the card
is already in flight (active/review). Repo-backed plans only (like no-anchors): a plan
without `repo:` has no builder workspace to enforce ownership against.
"""
from plangraph.analysis import analyse, open_owned_files
from plangraph.model import load_plan


def plan_with(tmp_path, body, meta="repo: /repo\n"):
    (tmp_path / "P").mkdir(exist_ok=True)
    (tmp_path / "P" / "a.md").write_text(f"---\ntype: plan\n{meta}---\n# A\n\n{body}")
    return load_plan(tmp_path, "P/a.md")


def foreign(plan):
    return [c for c in analyse(plan).checks if c["code"] == "accept-foreign-file"]


def test_accept_naming_file_no_open_task_owns_is_flagged(tmp_path):
    p = plan_with(tmp_path, """## Fix the engine
id:: fix
code:: src/engine.py
accept:: run: pytest -q tests/test_engine.py
""")
    got = foreign(p)
    assert len(got) == 1
    assert got[0]["node"] == "fix"
    assert got[0]["severity"] == "warn"
    assert "tests/test_engine.py" in got[0]["msg"]


def test_accept_naming_own_file_is_not_flagged(tmp_path):
    p = plan_with(tmp_path, """## Fix the engine
id:: fix
code:: src/engine.py
code:: tests/test_engine.py
accept:: run: pytest -q tests/test_engine.py
""")
    assert foreign(p) == []


def test_directory_anchor_covers_files_inside_it(tmp_path):
    p = plan_with(tmp_path, """## Ship the page
id:: ship
code:: web/src
accept:: file: web/src/index.html
""")
    assert foreign(p) == []


def test_file_named_by_another_open_task_is_not_foreign(tmp_path):
    p = plan_with(tmp_path, """## Write the test
id:: wtest
code:: tests/test_engine.py
accept:: run: true

## Fix the engine
id:: fix
needs:: wtest
code:: src/engine.py
accept:: run: pytest -q tests/test_engine.py
""")
    assert foreign(p) == []


def test_file_only_owned_by_finished_work_is_foreign(tmp_path):
    p = plan_with(tmp_path, """## Old test (settled)
id:: old
status:: done
code:: tests/test_old.py
accept:: run: true

## New work
id:: new
code:: src/new.py
accept:: run: pytest -q tests/test_old.py
""")
    got = foreign(p)
    assert len(got) == 1 and got[0]["node"] == "new"
    assert "tests/test_old.py" in got[0]["msg"]


def test_test_and_file_kinds_count_too(tmp_path):
    p = plan_with(tmp_path, """## One
id:: one
code:: src/a.py
accept:: test: tests/test_a.py::test_go
accept:: file: docs/guide.md
""")
    got = foreign(p)
    assert len(got) == 1
    assert "tests/test_a.py" in got[0]["msg"]
    assert "docs/guide.md" in got[0]["msg"]


def test_non_file_tokens_are_not_flagged(tmp_path):
    p = plan_with(tmp_path, """## Run things
id:: run
code:: src/a.py
accept:: run: pytest -q
accept:: run: npm run build
accept:: run: python -m tests.test_a
""")
    assert foreign(p) == []


def test_in_flight_card_escalates_to_error(tmp_path):
    p = plan_with(tmp_path, """## Active card
id:: act
status:: active
code:: src/a.py
accept:: run: pytest -q tests/test_b.py
""")
    got = foreign(p)
    assert len(got) == 1 and got[0]["severity"] == "error"

    p = plan_with(tmp_path, """## In review
id:: rev
status:: review
code:: src/a.py
accept:: run: pytest -q tests/test_b.py
""")
    got = foreign(p)
    assert len(got) == 1 and got[0]["severity"] == "error"


def test_no_accept_line_no_check(tmp_path):
    p = plan_with(tmp_path, """## Bare
id:: bare
code:: src/a.py
""")
    assert foreign(p) == []


def test_plan_without_repo_meta_is_not_flagged(tmp_path):
    p = plan_with(tmp_path, """## Fix the engine
id:: fix
code:: src/engine.py
accept:: run: pytest -q tests/test_engine.py
""", meta="")
    assert foreign(p) == []


def test_open_owned_files_lists_only_open_leaves(tmp_path):
    p = plan_with(tmp_path, """## Settled
id:: done_node
status:: done
code:: src/done.py

## Open
id:: open_node
code:: src/open.py
code:: src/keep/
""")
    assert open_owned_files(p) == ["src/keep", "src/open.py"]
