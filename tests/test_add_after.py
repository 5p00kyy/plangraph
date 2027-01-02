"""`add` with `after`: the after node must live in the file the new task lands in.

A parent with a `plan::` link lands its children in the sub-plan file, so an
`after` that only exists in the parent plan used to be looked up there and its
line number applied to the sub-plan file: the task landed at a line number
taken from the other file, with no error. That is refused now; a same-file `after` still positions the new task.
"""
import pytest

from plangraph.model import load_plan
from plangraph.ops import OpError, apply_ops

A = "a.md"
B = "b.md"

A_TEXT = ("---\ntype: plan\n---\n# A\n\n## Group\nid:: group\nplan:: [[b]]\n\n"
          "## Only in A\nid:: only-in-a\n")
B_TEXT = ("# B sub-plan\n\n## First\nid:: first\n\n## Second\nid:: second\n")


@pytest.fixture()
def vault(tmp_path):
    (tmp_path / A).write_text(A_TEXT)
    (tmp_path / B).write_text(B_TEXT)
    return tmp_path


def test_add_after_node_from_another_file_is_refused(vault):
    before = ((vault / A).read_text(), (vault / B).read_text())
    with pytest.raises(OpError) as exc:
        apply_ops(vault, A, [{"op": "add", "parent": "group", "title": "New child",
                              "after": "only-in-a"}])
    msg = str(exc.value)
    assert "only-in-a" in msg and A in msg and B in msg
    assert ((vault / A).read_text(), (vault / B).read_text()) == before
    assert "new-child" not in load_plan(vault, A).nodes


def test_add_after_node_named_by_title_from_another_file_is_refused(vault):
    before = ((vault / A).read_text(), (vault / B).read_text())
    with pytest.raises(OpError) as exc:
        apply_ops(vault, A, [{"op": "add", "parent": "group", "title": "New child",
                              "after": "Only in A"}])
    assert "Only in A" in str(exc.value)
    assert ((vault / A).read_text(), (vault / B).read_text()) == before


def test_add_after_node_from_the_main_file_into_the_main_file_is_refused(vault):
    # the other door: parent lands in a.md, but `after` lives in b.md
    before = ((vault / A).read_text(), (vault / B).read_text())
    with pytest.raises(OpError) as exc:
        apply_ops(vault, A, [{"op": "add", "parent": "root", "title": "Top level",
                              "after": "first"}])
    assert "first" in str(exc.value) and A in str(exc.value) and B in str(exc.value)
    assert ((vault / A).read_text(), (vault / B).read_text()) == before


def test_add_after_same_file_node_in_sub_plan_lands_after_it(vault):
    apply_ops(vault, A, [{"op": "add", "parent": "group", "title": "Middle",
                          "after": "first"}])
    text = (vault / B).read_text()
    assert text.index("## First") < text.index("## Middle") < text.index("## Second")
    assert "middle" in load_plan(vault, A).nodes


def test_add_after_same_file_node_in_main_plan_lands_after_it(vault):
    apply_ops(vault, A, [{"op": "add", "parent": "root", "title": "After A",
                          "after": "group"}])
    text = (vault / A).read_text()
    assert text.index("## Group") < text.index("## After A") < text.index("## Only in A")


def test_add_after_unknown_node_still_refused(vault):
    before = ((vault / A).read_text(), (vault / B).read_text())
    with pytest.raises(OpError, match="No node 'ghost'"):
        apply_ops(vault, A, [{"op": "add", "parent": "group", "title": "New child",
                              "after": "ghost"}])
    assert ((vault / A).read_text(), (vault / B).read_text()) == before


def test_add_after_the_parent_itself_is_refused(vault):
    # parent is in a.md but the add lands in b.md, so `after` on the parent
    # is a cross-file after too, not a same-file one
    before = ((vault / A).read_text(), (vault / B).read_text())
    with pytest.raises(OpError):
        apply_ops(vault, A, [{"op": "add", "parent": "group", "title": "New child",
                              "after": "group"}])
    assert ((vault / A).read_text(), (vault / B).read_text()) == before


def test_good_op_then_cross_file_after_writes_nothing(vault):
    before = ((vault / A).read_text(), (vault / B).read_text())
    with pytest.raises(OpError):
        apply_ops(vault, A, [{"op": "status", "node": "only-in-a", "value": "done"},
                             {"op": "add", "parent": "group", "title": "New child",
                              "after": "only-in-a"}])
    assert ((vault / A).read_text(), (vault / B).read_text()) == before


def test_add_after_middle_of_three_in_sub_plan_lands_there(vault):
    (vault / B).write_text("# B sub-plan\n\n## First\nid:: first\n\n## Second\nid:: second\n\n## Third\nid:: third\n")
    apply_ops(vault, A, [{"op": "add", "parent": "group", "title": "Inserted",
                          "after": "second"}])
    text = (vault / B).read_text()
    assert text.index("## First") < text.index("## Second") < text.index("## Inserted") < text.index("## Third")


def test_add_without_after_into_sub_plan_still_appends(vault):
    apply_ops(vault, A, [{"op": "add", "parent": "group", "title": "Tail"}])
    text = (vault / B).read_text()
    assert text.index("## Second") < text.index("## Tail")
