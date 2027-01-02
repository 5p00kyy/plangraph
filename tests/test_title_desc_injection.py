import shutil
from pathlib import Path

import pytest

from plangraph.model import load_plan
from plangraph.ops import OpError, apply_ops

FIX = Path(__file__).parent / "fixtures" / "vault"
P = "Projects/Demo/Plan.md"


@pytest.fixture()
def vault(tmp_path):
    d = tmp_path / "vault"
    shutil.copytree(FIX, d)
    return d


def _unchanged(vault):
    return (vault / P).read_text()


def test_rename_with_newline_refused_and_file_unchanged(vault):
    before = _unchanged(vault)
    with pytest.raises(OpError, match="newline"):
        apply_ops(vault, P, [{"op": "rename", "node": "api",
                              "title": "New\n\n## Injected\nid:: api\nstatus:: done"}])
    assert _unchanged(vault) == before
    assert load_plan(vault, P).nodes["api"].title != "Injected"


def test_rename_with_carriage_return_refused(vault):
    before = _unchanged(vault)
    with pytest.raises(OpError):
        apply_ops(vault, P, [{"op": "rename", "node": "api", "title": "New\rstatus:: done"}])
    assert _unchanged(vault) == before


def test_rename_with_new_id_and_newline_refused(vault):
    before = _unchanged(vault)
    with pytest.raises(OpError):
        apply_ops(vault, P, [{"op": "rename", "node": "api", "title": "New\n## Injected", "id": "api2"}])
    assert _unchanged(vault) == before


def test_add_with_newline_title_refused(vault):
    before = _unchanged(vault)
    with pytest.raises(OpError, match="newline"):
        apply_ops(vault, P, [{"op": "add", "parent": "build", "title": "New\n\n## Injected"}])
    assert _unchanged(vault) == before
    assert "injected" not in load_plan(vault, P).nodes


def test_split_child_with_newline_title_refused(vault):
    before = _unchanged(vault)
    with pytest.raises(OpError):
        apply_ops(vault, P, [{"op": "split", "node": "ui",
                              "children": [{"title": "Shell\n## Injected"}]}])
    assert _unchanged(vault) == before


def test_desc_with_field_line_refused_and_file_unchanged(vault):
    before = _unchanged(vault)
    with pytest.raises(OpError, match="fenced"):
        apply_ops(vault, P, [{"op": "desc", "node": "api", "text": "hello\nstatus:: done"}])
    assert _unchanged(vault) == before
    assert load_plan(vault, P).nodes["api"].status != "done"


def test_desc_with_heading_refused(vault):
    before = _unchanged(vault)
    with pytest.raises(OpError, match="fenced"):
        apply_ops(vault, P, [{"op": "desc", "node": "api", "text": "hello\n\n## Injected"}])
    assert _unchanged(vault) == before
    assert "injected" not in load_plan(vault, P).nodes


def test_add_with_field_or_heading_desc_refused(vault):
    before = _unchanged(vault)
    with pytest.raises(OpError, match="fenced"):
        apply_ops(vault, P, [{"op": "add", "parent": "build", "title": "Docs",
                              "desc": "write them\nstatus:: done\n## Extra"}])
    assert _unchanged(vault) == before
    assert "docs" not in load_plan(vault, P).nodes


def test_desc_field_after_fence_closes_refused(vault):
    before = _unchanged(vault)
    with pytest.raises(OpError, match="fenced"):
        apply_ops(vault, P, [{"op": "desc", "node": "api",
                              "text": "```\nstatus:: done\n```\nstatus:: dropped"}])
    assert _unchanged(vault) == before


def test_fenced_desc_with_field_and_heading_accepted(vault):
    apply_ops(vault, P, [{"op": "desc", "node": "api",
                          "text": "example:\n```\nstatus:: done\n## Not a task\n```\ndone."}])
    p = load_plan(vault, P)
    assert p.nodes["api"].status != "done"
    assert "not-a-task" not in p.nodes
    assert "status:: done" in p.nodes["api"].desc


def test_tilde_fenced_add_desc_accepted(vault):
    apply_ops(vault, P, [{"op": "add", "parent": "build", "title": "Docs",
                          "desc": "~~~\nstatus:: done\n## Example\n~~~"}])
    p = load_plan(vault, P)
    assert "docs" in p.nodes
    assert p.nodes["docs"].status != "done"


def test_plain_prose_desc_accepted(vault):
    apply_ops(vault, P, [{"op": "desc", "node": "api",
                          "text": "Ship it.\n  ## indented, not a heading\n  status:: not a field\n#nospace\nStatus:: capital"}])
    p = load_plan(vault, P)
    assert "indented" in p.nodes["api"].desc
    assert p.nodes["api"].status != "done"


def test_good_op_then_bad_rename_writes_nothing(vault):
    before = _unchanged(vault)
    with pytest.raises(OpError):
        apply_ops(vault, P, [{"op": "status", "node": "api", "value": "done"},
                             {"op": "rename", "node": "api", "title": "New\n## Injected"}])
    assert _unchanged(vault) == before


def test_desc_indented_first_line_field_refused(vault):
    # _set_desc writes text.strip(), so leading spaces would land at column 0
    before = _unchanged(vault)
    with pytest.raises(OpError, match="fenced"):
        apply_ops(vault, P, [{"op": "desc", "node": "api", "text": "  status:: done"}])
    assert _unchanged(vault) == before
    assert load_plan(vault, P).nodes["api"].status != "done"


def test_desc_indented_first_line_heading_refused(vault):
    before = _unchanged(vault)
    with pytest.raises(OpError, match="fenced"):
        apply_ops(vault, P, [{"op": "desc", "node": "api", "text": "  ## Injected"}])
    assert _unchanged(vault) == before
    assert "injected" not in load_plan(vault, P).nodes


def test_desc_blank_then_indented_field_refused(vault):
    before = _unchanged(vault)
    with pytest.raises(OpError, match="fenced"):
        apply_ops(vault, P, [{"op": "desc", "node": "api", "text": "\n  status:: done"}])
    assert _unchanged(vault) == before


def test_add_tab_indented_desc_field_refused(vault):
    before = _unchanged(vault)
    with pytest.raises(OpError, match="fenced"):
        apply_ops(vault, P, [{"op": "add", "parent": "build", "title": "Docs",
                              "desc": "\tstatus:: done"}])
    assert _unchanged(vault) == before
    assert "docs" not in load_plan(vault, P).nodes


def test_split_child_indented_desc_field_refused(vault):
    before = _unchanged(vault)
    with pytest.raises(OpError, match="fenced"):
        apply_ops(vault, P, [{"op": "split", "node": "ui",
                              "children": [{"title": "Child", "desc": "  status:: done"}]}])
    assert _unchanged(vault) == before


def test_desc_bare_cr_field_refused(vault):
    # load_plan reads with universal newlines, so a bare CR becomes a line break
    before = _unchanged(vault)
    with pytest.raises(OpError, match="fenced"):
        apply_ops(vault, P, [{"op": "desc", "node": "api", "text": "hi\rstatus:: done"}])
    assert _unchanged(vault) == before
    assert load_plan(vault, P).nodes["api"].status != "done"


def test_desc_bare_cr_heading_refused(vault):
    before = _unchanged(vault)
    with pytest.raises(OpError, match="fenced"):
        apply_ops(vault, P, [{"op": "desc", "node": "api", "text": "hi\r## Injected"}])
    assert _unchanged(vault) == before
    assert "injected" not in load_plan(vault, P).nodes


def test_fenced_desc_with_cr_and_indented_fence_accepted(vault):
    apply_ops(vault, P, [{"op": "desc", "node": "api",
                          "text": "  ```\rstatus:: done\r## Not a task\r```"}])
    p = load_plan(vault, P)
    assert p.nodes["api"].status != "done"
    assert "not-a-task" not in p.nodes


def test_desc_open_backtick_fence_refused_and_children_stay(vault):
    before = _unchanged(vault)
    with pytest.raises(OpError, match="close the fence"):
        apply_ops(vault, P, [{"op": "desc", "node": "build", "text": "```"}])
    assert _unchanged(vault) == before
    assert {"api", "ui", "shared-model", "launch", "ship-decision"} <= set(load_plan(vault, P).nodes)


def test_desc_open_tilde_fence_refused_and_children_stay(vault):
    before = _unchanged(vault)
    with pytest.raises(OpError, match="close the fence"):
        apply_ops(vault, P, [{"op": "desc", "node": "build", "text": "~~~\nstatus:: done"}])
    assert _unchanged(vault) == before
    assert {"api", "ui", "shared-model", "launch", "ship-decision"} <= set(load_plan(vault, P).nodes)


def test_desc_open_fence_on_api_refused_and_children_stay(vault):
    before = _unchanged(vault)
    with pytest.raises(OpError, match="close the fence"):
        apply_ops(vault, P, [{"op": "desc", "node": "api", "text": "```"}])
    assert _unchanged(vault) == before
    assert {"ui", "shared-model", "launch", "ship-decision"} <= set(load_plan(vault, P).nodes)
