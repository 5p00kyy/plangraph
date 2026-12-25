"""Two people editing one shared plan at once: what both changed lands, or you are told what clashed."""
from __future__ import annotations

import pytest

from plangraph import shared
from plangraph.model import sha
from tests.test_shared_apply import (CLASH_END, REL, _apply, _git, _open, _park_other_commit,
                                     _seed_plan)
from tests.two_people import two_people  # noqa: F401  (fixture re-export)

BASE = """---
type: plan
board: bo-board
workspace: worktrees:dev
---
# Demo plan

## Add shout
id:: shout
status:: next
size:: S

Say it quietly.

## Other task
id:: other
status:: next
size:: M

Do the other thing.
"""


@pytest.fixture
def bench(two_people, tmp_path):  # noqa: F811
    alice, bo, origin = two_people
    _seed_plan(origin, tmp_path, BASE)
    _open(alice, origin, text=BASE)
    _open(bo, origin, text=BASE)
    return alice, bo, origin, tmp_path


def _bo_apply(bench, ops_: list[dict]) -> dict:
    _alice, bo, _origin, _tmp = bench
    res = _apply(bo, ops_=ops_)
    assert res["ok"], res
    return res


def _alice_apply(bench, ops_: list[dict], base: dict | None = None) -> dict:
    alice = bench[0]
    return _apply(alice, ops_=ops_, base=base if base is not None else {REL: sha(BASE)})


def _origin_text(origin) -> str:
    return _git(origin, "show", f"{shared.BRANCH}:{shared.FILE}") + "\n"


def _commits(origin) -> str:
    return _git(origin, "rev-list", "--count", shared.BRANCH)


# ---------------------------------------------------------------- edits that don't clash

def test_edits_to_different_tasks_both_land(bench):
    alice, _bo, origin, _tmp = bench
    _bo_apply(bench, [{"op": "status", "node": "other", "value": "active"}])
    res = _alice_apply(bench, [{"op": "status", "node": "shout", "value": "active"}])
    assert res["ok"], res
    assert res["written"] == [REL]
    final = _origin_text(origin)
    assert "id:: shout\nstatus:: active" in final
    assert "id:: other\nstatus:: active" in final
    assert _commits(origin) == "3"
    assert (alice.vault / REL).read_text(encoding="utf-8") == final


def test_different_fields_of_one_task_both_land(bench):
    alice, _bo, origin, _tmp = bench
    _bo_apply(bench, [{"op": "set", "node": "shout", "field": "size", "value": "M"}])
    res = _alice_apply(bench, [{"op": "status", "node": "shout", "value": "active"}])
    assert res["ok"], res
    final = _origin_text(origin)
    assert "id:: shout\nstatus:: active\nsize:: M" in final
    assert _commits(origin) == "3"
    assert (alice.vault / REL).read_text(encoding="utf-8") == final


def test_status_and_description_do_not_clash_either_way(bench):
    alice, _bo, origin, _tmp = bench
    _bo_apply(bench, [{"op": "desc", "node": "shout", "text": "Say it in capitals."}])
    res = _alice_apply(bench, [{"op": "status", "node": "shout", "value": "active"}])
    assert res["ok"], res
    after_alice = _origin_text(origin)
    assert "Say it in capitals." in after_alice and "status:: active" in after_alice

    # Bo changes the status while Alice, who has read the new text, rewrites the description.
    _bo_apply(bench, [{"op": "status", "node": "shout", "value": "blocked"}])
    new_base = {REL: sha(after_alice)}
    assert (alice.vault / REL).read_text(encoding="utf-8") == after_alice
    res2 = _alice_apply(bench, [{"op": "desc", "node": "shout", "text": "Say it loudly."}],
                        base=new_base)
    assert res2["ok"], res2
    final = _origin_text(origin)
    assert "Say it loudly." in final and "status:: blocked" in final
    assert "Say it in capitals." not in final
    assert _commits(origin) == "5"


def test_add_only_touches_its_parents_existence(bench):
    alice, _bo, origin, _tmp = bench
    _bo_apply(bench, [{"op": "set", "node": "other", "field": "size", "value": "L"}])
    res = _alice_apply(bench, [{"op": "add", "parent": "other", "title": "Third bit",
                                "fields": {"id": "third"}}])
    assert res["ok"], res
    final = _origin_text(origin)
    assert "## Third bit" in final and "id:: third" in final
    assert "id:: other\nstatus:: next\nsize:: L" in final
    assert _commits(origin) == "3"
    assert (alice.vault / REL).read_text(encoding="utf-8") == final


# ---------------------------------------------------------------- edits that clash

def test_the_same_description_changed_is_a_clash(bench):
    alice, _bo, origin, _tmp = bench
    bo_text = BASE.replace("Say it quietly.", "Say it in capitals.")
    _bo_apply(bench, [{"op": "desc", "node": "shout", "text": "Say it in capitals."}])
    assert _origin_text(origin) == bo_text

    res = _alice_apply(bench, [{"op": "desc", "node": "shout", "text": "Say it in lowercase."}])
    assert not res["ok"] and res["type"] == "Conflict"
    assert res["error"] == ('Add shout changed since you read it: its description is now '
                            '"Say it in capitals.". ' + CLASH_END)
    assert not any(w in res["error"] for w in ("disk", "base", "ref", "hash"))
    final = _origin_text(origin)
    assert final == bo_text
    assert (alice.vault / REL).read_text(encoding="utf-8") == bo_text
    assert _commits(origin) == "2"


def test_the_same_field_changed_is_a_clash(bench):
    alice, _bo, origin, _tmp = bench
    _bo_apply(bench, [{"op": "set", "node": "shout", "field": "size", "value": "M"}])
    bo_text = _origin_text(origin)

    res = _alice_apply(bench, [{"op": "set", "node": "shout", "field": "size", "value": "L"}])
    assert not res["ok"] and res["type"] == "Conflict"
    assert res["error"] == 'Add shout changed since you read it: its size is now "M". ' + CLASH_END
    final = _origin_text(origin)
    assert final == bo_text
    assert (alice.vault / REL).read_text(encoding="utf-8") == bo_text
    assert _commits(origin) == "2"


def test_a_long_new_value_is_cut_to_120_characters(bench):
    long_text = "Start with " + "very " * 40 + "long."
    _bo_apply(bench, [{"op": "desc", "node": "shout", "text": long_text}])

    res = _alice_apply(bench, [{"op": "desc", "node": "shout", "text": "Short."}])
    assert not res["ok"] and res["type"] == "Conflict"
    prefix = 'Add shout changed since you read it: its description is now "'
    suffix = '". ' + CLASH_END
    assert res["error"].startswith(prefix) and res["error"].endswith(suffix)
    shown = res["error"][len(prefix):-len(suffix)]
    assert shown.startswith("Start with very")
    assert shown.endswith("…") and len(shown) <= 120
    assert long_text not in res["error"]


def test_an_add_under_a_removed_parent_is_a_clash(bench):
    alice, _bo, origin, _tmp = bench
    _bo_apply(bench, [{"op": "remove", "node": "other"}])
    bo_text = _origin_text(origin)

    res = _alice_apply(bench, [{"op": "add", "parent": "other", "title": "Third bit"}])
    assert not res["ok"] and res["type"] == "Conflict"
    assert res["error"] == ('Other task changed since you read it: it is no longer in the plan. '
                            + CLASH_END)
    final = _origin_text(origin)
    assert final == bo_text and "Third bit" not in final
    assert _commits(origin) == "2"


@pytest.mark.parametrize("ops_", [
    [{"op": "rename", "node": "shout", "title": "Add shout!"}],
    [{"op": "meta", "field": "workspace", "value": "worktrees:other"}],
    [{"op": "link", "from": "shout", "to": "other"}],
])
def test_an_unclassified_op_is_refused_the_way_it_was(bench, ops_):
    alice, _bo, origin, _tmp = bench
    _bo_apply(bench, [{"op": "status", "node": "other", "value": "active"}])
    bo_text = _origin_text(origin)

    res = _alice_apply(bench, ops_)
    assert not res["ok"] and res["type"] == "Conflict", res
    assert res["error"] == f"Changed on disk since you read it: {REL}. Re-read and retry."
    final = _origin_text(origin)
    assert final == bo_text
    assert _commits(origin) == "2"


def test_a_clash_that_only_appears_on_a_push_retry(bench, tmp_path):
    alice, bo, origin, _tmp = bench
    bo_text = BASE.replace("id:: shout\nstatus:: next", "id:: shout\nstatus:: blocked")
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
        res = _alice_apply(bench, [{"op": "status", "node": "shout", "value": "active"}])
    finally:
        hook.unlink(missing_ok=True)

    assert not res["ok"] and res["type"] == "Conflict", res
    assert res["error"] == ('Add shout changed since you read it: its status is now "blocked". '
                            + CLASH_END)
    assert counter.read_text(encoding="utf-8").strip() == "called"
    final = _origin_text(origin)
    assert final == bo_text and "status:: active" not in final
    assert (alice.vault / REL).read_text(encoding="utf-8") == bo_text
    assert _commits(origin) == "2"


# ---------------------------------------------------------------- the task you edit is gone or renamed

@pytest.mark.parametrize("ops_", [
    [{"op": "status", "node": "shout", "value": "active"}],
    [{"op": "desc", "node": "shout", "text": "New text."}],
    [{"op": "set", "node": "shout", "field": "size", "value": "L"}],
])
def test_a_removed_task_is_a_clash_and_never_a_key_error(bench, ops_):
    alice, _bo, origin, _tmp = bench
    _bo_apply(bench, [{"op": "remove", "node": "shout"}])
    bo_text = _origin_text(origin)

    res = _alice_apply(bench, ops_)
    assert not res["ok"] and res["type"] == "Conflict", res
    assert res["error"] == ('Add shout changed since you read it: it is no longer in the plan. '
                            + CLASH_END)
    final = _origin_text(origin)
    assert final == bo_text
    assert "## Add shout" not in final and "id:: shout" not in final
    assert "status:: active" not in final and "New text." not in final
    assert (alice.vault / REL).read_text(encoding="utf-8") == bo_text
    assert _commits(origin) == "2"


@pytest.mark.parametrize(("bo_ops", "expected"), [
    ([{"op": "rename", "node": "shout", "title": "Add scream", "id": "scream"}],
     'Add shout changed since you read it: it is no longer in the plan. ' + CLASH_END),
    ([{"op": "rename", "node": "shout", "title": "Add shout", "id": "scream"}],
     'Add shout changed since you read it: its id is now "scream". ' + CLASH_END),
])
def test_a_renamed_task_is_a_clash_and_the_edit_lands_nowhere(bench, bo_ops, expected):
    alice, _bo, origin, _tmp = bench
    _bo_apply(bench, bo_ops)
    bo_text = _origin_text(origin)

    res = _alice_apply(bench, [{"op": "status", "node": "shout", "value": "active"}])
    assert not res["ok"] and res["type"] == "Conflict", res
    assert res["error"] == expected
    final = _origin_text(origin)
    assert final == bo_text
    assert "status:: active" not in final
    assert "id:: shout" not in final and "id:: scream" in final
    assert (alice.vault / REL).read_text(encoding="utf-8") == bo_text
    assert _commits(origin) == "2"


def test_a_removed_task_replaced_by_another_with_its_title_is_a_clash(bench):
    alice, _bo, origin, _tmp = bench
    _bo_apply(bench, [{"op": "remove", "node": "shout"},
                      {"op": "add", "parent": "other", "title": "Add shout"}])
    bo_text = _origin_text(origin)

    res = _alice_apply(bench, [{"op": "status", "node": "Add shout", "value": "active"}])
    assert not res["ok"] and res["type"] == "Conflict", res
    assert res["error"] == ('Add shout changed since you read it: its id is now "add-shout". '
                            + CLASH_END)
    final = _origin_text(origin)
    assert final == bo_text and "status:: active" not in final
    assert _commits(origin) == "2"


def test_a_retitled_task_keeps_its_id_so_the_edit_lands_on_it(bench):
    alice, _bo, origin, _tmp = bench
    _bo_apply(bench, [{"op": "rename", "node": "shout", "title": "Add scream"}])

    res = _alice_apply(bench, [{"op": "status", "node": "shout", "value": "active"}])
    assert res["ok"], res
    final = _origin_text(origin)
    assert "## Add scream" in final
    assert "id:: shout\nstatus:: active" in final
    assert "## Add shout" not in final
    assert (alice.vault / REL).read_text(encoding="utf-8") == final


# ---------------------------------------------------------------- the text the reader saw was not kept

def test_when_the_kept_text_is_not_available_it_refuses_as_before(bench):
    alice, _bo, origin, _tmp = bench
    _bo_apply(bench, [{"op": "status", "node": "other", "value": "active"}])
    bo_text = _origin_text(origin)
    (alice.vault / REL).write_text(BASE + "\nA hand edit Alice made.\n", encoding="utf-8")

    res = _alice_apply(bench, [{"op": "status", "node": "shout", "value": "active"}])
    assert not res["ok"] and res["type"] == "Conflict"
    assert res["error"] == f"Changed on disk since you read it: {REL}. Re-read and retry."
    final = _origin_text(origin)
    assert final == bo_text and "id:: shout\nstatus:: next" in final
    assert _commits(origin) == "2"


def test_a_set_without_a_node_is_that_frontmatter_field(bench):
    alice, _bo, origin, _tmp = bench
    _bo_apply(bench, [{"op": "meta", "field": "workspace", "value": "worktrees:other"}])
    bo_text = _origin_text(origin)

    res = _alice_apply(bench, [{"op": "set", "field": "workspace", "value": "worktrees:mine"}])
    assert not res["ok"] and res["type"] == "Conflict", res
    assert res["error"] == ('Demo plan changed since you read it: its workspace is now '
                            '"worktrees:other". ' + CLASH_END)
    final = _origin_text(origin)
    assert final == bo_text and "worktrees:mine" not in final
    assert _commits(origin) == "2"


# ---------------------------------------------------------------- a task added in the same batch as its edit

def test_add_then_edit_does_not_overwrite_a_task_the_other_person_added(bench):
    alice, _bo, origin, _tmp = bench
    _bo_apply(bench, [{"op": "add", "parent": "other", "title": "Third bit", "desc": "Bo's own."}])
    bo_text = _origin_text(origin)

    res = _alice_apply(bench, [{"op": "add", "parent": "other", "title": "Third bit"},
                               {"op": "desc", "node": "third-bit", "text": "Alice rewrote."}])
    assert not res["ok"] and res["type"] == "Conflict", res
    assert res["error"] == ('Third bit changed since you read it: it is now in the plan. '
                            + CLASH_END)
    final = _origin_text(origin)
    assert final == bo_text
    assert "Bo's own." in final and "Alice rewrote." not in final
    assert "third-bit-2" not in final
    assert (alice.vault / REL).read_text(encoding="utf-8") == bo_text
    assert _commits(origin) == "2"


def test_add_then_edit_lands_when_the_other_person_changed_something_else(bench):
    alice, _bo, origin, _tmp = bench
    _bo_apply(bench, [{"op": "status", "node": "other", "value": "active"}])
    res = _alice_apply(bench, [{"op": "add", "parent": "shout", "title": "Third bit"},
                               {"op": "desc", "node": "third-bit", "text": "Alice wrote."}])
    assert res["ok"], res
    final = _origin_text(origin)
    assert "## Third bit" in final and final.count("## Third bit") == 1
    assert "Alice wrote." in final
    assert "id:: other\nstatus:: active" in final
    assert _commits(origin) == "3"
    assert (alice.vault / REL).read_text(encoding="utf-8") == final


# ---------------------------------------------------------------- fields that share a name

def test_a_taken_change_says_who_has_it(bench):
    alice, _bo, origin, _tmp = bench
    _bo_apply(bench, [{"op": "set", "node": "shout", "field": "taken", "value": "bo"}])
    bo_text = _origin_text(origin)

    res = _alice_apply(bench, [{"op": "set", "node": "shout", "field": "taken", "value": "alice"}])
    assert not res["ok"] and res["type"] == "Conflict", res
    assert res["error"] == ('Add shout changed since you read it: who has it is now "bo". '
                            + CLASH_END)
    final = _origin_text(origin)
    assert final == bo_text and "taken:: alice" not in final
    assert (alice.vault / REL).read_text(encoding="utf-8") == bo_text
    assert _commits(origin) == "2"


def test_setting_a_field_named_description_is_the_same_field(bench):
    alice, _bo, origin, _tmp = bench
    _bo_apply(bench, [{"op": "set", "node": "shout", "field": "description", "value": "Bo's field."}])
    bo_text = _origin_text(origin)

    res = _alice_apply(bench, [{"op": "set", "node": "shout", "field": "description",
                                "value": "Alice's field."}])
    assert not res["ok"] and res["type"] == "Conflict", res
    assert res["error"] == ('Add shout changed since you read it: its description is now '
                            '"Bo\'s field.". ' + CLASH_END)
    final = _origin_text(origin)
    assert final == bo_text and "Alice's field." not in final
    assert (alice.vault / REL).read_text(encoding="utf-8") == bo_text
    assert _commits(origin) == "2"


def test_a_description_op_and_a_set_of_the_description_field_both_land(bench):
    alice, _bo, origin, _tmp = bench
    _bo_apply(bench, [{"op": "set", "node": "shout", "field": "description",
                       "value": "A field line."}])
    res = _alice_apply(bench, [{"op": "desc", "node": "shout", "text": "A note in the body."}])
    assert res["ok"], res
    final = _origin_text(origin)
    assert "description:: A field line." in final
    assert "A note in the body." in final
    assert "Say it quietly." not in final
    assert _commits(origin) == "3"
    assert (alice.vault / REL).read_text(encoding="utf-8") == final


# ---------------------------------------------------------------- an id from a title can pass to another task

def test_link_pinning_the_existing_id_allows_a_status_edit(two_people, tmp_path):  # noqa: F811
    alice, bo, origin = two_people
    text = BASE.replace("id:: shout\n", "")
    _seed_plan(origin, tmp_path, text)
    _open(alice, origin, text=text)
    _open(bo, origin, text=text)
    linked = _apply(bo, ops_=[{"op": "link", "from": "other", "to": "add-shout"}])
    assert linked["ok"], linked
    linked_text = _origin_text(origin)
    assert "id:: add-shout" in linked_text

    res = _apply(alice, ops_=[{"op": "status", "node": "add-shout", "value": "active"}],
                 base={REL: sha(text)})
    assert res["ok"], res
    assert _origin_text(origin) == linked_text.replace("status:: next", "status:: active", 1)


DUP_TITLES = """---
type: plan
board: bo-board
workspace: worktrees:dev
---
# Demo plan

## Alpha
id:: alpha
status:: next

### Write tests
status:: next

## Beta
id:: beta
status:: next

### Write tests
status:: next
"""


@pytest.fixture
def dup_bench(two_people, tmp_path):  # noqa: F811
    alice, bo, origin = two_people
    _seed_plan(origin, tmp_path, DUP_TITLES)
    _open(alice, origin, text=DUP_TITLES)
    _open(bo, origin, text=DUP_TITLES)
    return alice, bo, origin, tmp_path


def test_an_edit_does_not_land_on_a_same_titled_task_that_took_the_id(dup_bench):
    alice, bo, origin, _tmp = dup_bench
    res_bo = _apply(bo, ops_=[{"op": "remove", "node": "write-tests"}])
    assert res_bo["ok"], res_bo
    bo_text = _origin_text(origin)
    assert "### Write tests" in bo_text

    res = _apply(alice, ops_=[{"op": "status", "node": "write-tests", "value": "done"}],
                 base={REL: sha(DUP_TITLES)})
    assert not res["ok"] and res["type"] == "Conflict", res
    assert res["error"] == ('Write tests changed since you read it: '
                            'it is no longer the task that name points to. ' + CLASH_END)
    final = _origin_text(origin)
    assert final == bo_text and "status:: done" not in final
    assert (alice.vault / REL).read_text(encoding="utf-8") == bo_text
    assert _commits(origin) == "2"


DUP_SIBLINGS = """---
type: plan
board: bo-board
workspace: worktrees:dev
---
# Demo plan

## Alpha
id:: alpha
status:: next

### Write tests
status:: next

### Write tests
status:: next
"""


def test_a_surviving_same_titled_sibling_does_not_take_the_id(two_people, tmp_path):  # noqa: F811
    alice, bo, origin = two_people
    _seed_plan(origin, tmp_path, DUP_SIBLINGS)
    _open(alice, origin, text=DUP_SIBLINGS)
    _open(bo, origin, text=DUP_SIBLINGS)
    res_bo = _apply(bo, ops_=[{"op": "remove", "node": "write-tests"}])
    assert res_bo["ok"], res_bo
    bo_text = _origin_text(origin)

    res = _apply(alice, ops_=[{"op": "status", "node": "write-tests", "value": "active"}],
                 base={REL: sha(DUP_SIBLINGS)})
    assert not res["ok"] and res["type"] == "Conflict", res
    assert res["error"] == ('Write tests changed since you read it: '
                            'it is no longer the task that name points to. ' + CLASH_END)
    final = _origin_text(origin)
    assert final == bo_text and "status:: active" not in final
    assert (alice.vault / REL).read_text(encoding="utf-8") == bo_text
    assert _commits(origin) == "2"


@pytest.mark.parametrize("heading", ["section", "plan"])
def test_renaming_a_heading_above_the_task_keeps_the_edit(two_people, tmp_path, heading):  # noqa: F811
    alice, bo, origin = two_people
    text = DUP_TITLES.split("## Beta")[0].replace("id:: alpha\n", "").rstrip() + "\n"
    _seed_plan(origin, tmp_path, text)
    _open(alice, origin, text=text)
    _open(bo, origin, text=text)
    if heading == "section":
        result = _apply(bo, ops_=[{"op": "rename", "node": "alpha", "title": "Alpha phase"}])
        assert result["ok"], result
        section = _origin_text(origin).split("### Write tests")[0]
        assert "## Alpha phase" in section and "id:: alpha" in section
    else:
        renamed = text.replace("# Demo plan", "# Demo plan two")
        (bo.vault / REL).write_text(renamed, encoding="utf-8")
        bo.run(f"from plangraph import shared\nshared.pull({REL!r})\n")
        assert _origin_text(origin) == renamed
    bo_text = _origin_text(origin)

    res = _apply(alice, ops_=[{"op": "status", "node": "write-tests", "value": "active"}],
                 base={REL: sha(text)})
    assert res["ok"], res
    assert _origin_text(origin) == bo_text.replace("### Write tests\nstatus:: next",
                                                   "### Write tests\nstatus:: active")


@pytest.mark.parametrize(("text", "bo_ops"), [
    pytest.param(DUP_TITLES.replace("Alpha\nid:: alpha", "Phase").replace("Beta\nid:: beta", "Phase"),
                 [{"op": "remove", "node": "phase"}], id="same-titled-parents"),
    pytest.param(DUP_TITLES.replace("Alpha\nid:: alpha", "Phase").replace("Beta\nid:: beta", "Phase"),
                 [{"op": "remove", "node": "phase"},
                  {"op": "rename", "node": "phase", "title": "Second phase"}], id="renamed-survivor"),
    pytest.param(DUP_TITLES.replace("Alpha\nid:: alpha", "Phase").replace("Beta\nid:: beta", "Phase!"),
                 [{"op": "remove", "node": "phase"},
                  {"op": "rename", "node": "phase", "title": "Second stage"}], id="same-slug-renamed-survivor"),
    pytest.param(DUP_SIBLINGS.replace("### Write tests\nstatus:: next",
                                      "### Write tests\nstatus:: next\n\nFirst task.", 1),
                 [{"op": "remove", "node": "write-tests"},
                  {"op": "add", "parent": "alpha", "title": "Write tests"}], id="different-description"),
    pytest.param(DUP_SIBLINGS.replace("### Write tests", "### Write tests\nsize:: S", 1),
                 [{"op": "remove", "node": "write-tests"},
                  {"op": "add", "parent": "alpha", "title": "Write tests"}], id="different-field"),
])
def test_reused_heading_does_not_redirect_a_status_edit(two_people, tmp_path, text, bo_ops):  # noqa: F811
    alice, bo, origin = two_people
    _seed_plan(origin, tmp_path, text)
    _open(alice, origin, text=text)
    _open(bo, origin, text=text)
    result = _apply(bo, ops_=bo_ops)
    assert result["ok"], result
    bo_text = _origin_text(origin)

    res = _apply(alice, ops_=[{"op": "status", "node": "write-tests", "value": "active"}],
                 base={REL: sha(text)})
    assert not res["ok"] and res["type"] == "Conflict", res
    assert res["error"].startswith("Write tests changed since you read it:")
    assert (alice.vault / REL).read_text(encoding="utf-8") == bo_text
    assert _origin_text(origin) == bo_text
    assert _commits(origin) == "2"


def test_removing_a_same_titled_task_elsewhere_still_lets_the_edit_land(dup_bench):
    alice, bo, origin, _tmp = dup_bench
    res_bo = _apply(bo, ops_=[{"op": "remove", "node": "write-tests-2"}])
    assert res_bo["ok"], res_bo

    res = _apply(alice, ops_=[{"op": "status", "node": "write-tests", "value": "done"}],
                 base={REL: sha(DUP_TITLES)})
    assert res["ok"], res
    final = _origin_text(origin)
    assert final.count("### Write tests") == 1
    assert "status:: done" in final.split("## Beta")[0]
    assert "## Beta" in final
    assert _commits(origin) == "3"
