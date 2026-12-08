"""The merge op renames clashing ids instead of refusing.

An id the target plan already has is not a refusal: the source node is re-id'd to
``<source-slug>-<id>`` (slug of the source plan's file name; ``-2`` when that too is
taken), with id:: pinned and every needs:: that pointed at the old id re-pointed in the
same revision. Source tasks whose title equals a target task's title are reported in the
result as possible duplicates -- reported only, nothing is changed.
"""
import shutil
from pathlib import Path

import pytest

from plangraph.model import load_plan, resolve_need
from plangraph.ops import OpError, apply_ops

FIX = Path(__file__).parent / "fixtures" / "vault"
A = "Projects/Demo/Plan.md"      # the fixture plan: design / build(api,ui,shared-model) / ship-decision / launch
B = "Projects/Demo/Other.md"     # the target, created by the fixture

# The target already has a "design" id (so the merge's design clashes) and an inbox to
# land under. No other id overlaps A's.
OTHER = """---
type: plan
project: Demo
---
# Other plan
Where things land.

## Inbox
status:: next

## Design
status:: next
"""


@pytest.fixture()
def vault(tmp_path):
    d = tmp_path / "vault"
    shutil.copytree(FIX, d)
    (d / B).write_text(OTHER)
    return d


def _merge(parent="inbox"):
    return [{"op": "merge", "into": B, "parent": parent}]


def test_merge_succeeds_where_the_target_has_the_same_id(vault):
    r = apply_ops(vault, A, _merge())
    assert sorted(r["written"]) == sorted([A, B])
    src, dst = load_plan(vault, A), load_plan(vault, B)
    # the source keeps only its plan root and is marked superseded
    assert [nid for nid in src.nodes if nid != "root"] == []
    assert src.meta.get("superseded_by") == B
    # the clashing design moved under its renamed id, id:: pinned in the target's file
    pd = dst.nodes["plan-design"]
    assert pd.title == "Design" and pd.parent == "inbox"
    assert pd.fl("status") == ["done"]
    assert pd.fl("accept") == ["design agreed"]
    assert "id:: plan-design" in (vault / B).read_text()
    # the target's own design is untouched
    assert dst.nodes["design"].fl("status") == ["next"]
    assert dst.nodes["design"].parent == "root"
    # every other section moved under its own id
    assert dst.nodes["build"].parent == "inbox"
    assert dst.nodes["api"].parent == "build"
    assert dst.nodes["ui"].parent == "build"
    assert dst.nodes["shared-model"].parent == "build"
    assert dst.nodes["ship-decision"].parent == "inbox"
    assert dst.nodes["launch"].parent == "inbox"
    # the need that used the old id was re-pointed at the renamed one, and resolves
    assert dst.nodes["build"].fl("needs") == ["plan-design"]
    assert resolve_need(dst, "plan-design") == "plan-design"
    # the title-form need still resolves after the move
    assert dst.nodes["launch"].fl("needs") == ["[[#Ship decision]]"]
    assert resolve_need(dst, "[[#Ship decision]]") == "ship-decision"
    # nothing dangling: a merged plan whose needs all travel with it warns nothing
    assert r["warnings"] == []
    # possible duplicates are reported (both copies titled "Design" stay in the target)
    assert r["duplicates"] == [{"title": "Design", "source": "plan-design", "target": ["design"]}]
    assert "design" in dst.nodes and "plan-design" in dst.nodes


def test_a_renamed_id_that_is_itself_taken_gets_a_numeric_suffix(vault):
    # the target also holds the renamed form (id plan-design), so the rename must step to -2
    (vault / B).write_text(OTHER + "\n## Plan design\nstatus:: idea\n")
    r = apply_ops(vault, A, _merge())
    dst = load_plan(vault, B)
    merged = dst.nodes["plan-design-2"]
    assert merged.title == "Design" and merged.parent == "inbox"
    assert merged.fl("status") == ["done"]
    assert "id:: plan-design-2" in (vault / B).read_text()
    # the target's own design and plan-design are untouched
    assert dst.nodes["design"].fl("status") == ["next"]
    assert dst.nodes["plan-design"].fl("status") == ["idea"]
    # the re-pointed need lands on the suffixed id
    assert dst.nodes["build"].fl("needs") == ["plan-design-2"]
    assert resolve_need(dst, "plan-design-2") == "plan-design-2"
    assert r["warnings"] == []
    assert r["duplicates"] == [{"title": "Design", "source": "plan-design-2", "target": ["design"]}]


def test_merge_renames_every_clashing_id(vault):
    (vault / B).write_text(OTHER + "\n## Build\nstatus:: idea\n")
    r = apply_ops(vault, A, _merge())
    dst = load_plan(vault, B)
    # both clashing top-level sections moved under their renamed ids, subtrees intact
    assert dst.nodes["plan-design"].parent == "inbox"
    assert dst.nodes["plan-build"].parent == "inbox"
    assert dst.nodes["plan-build"].children == ["api", "ui", "shared-model"]
    # the target's own design and build are untouched
    assert dst.nodes["design"].fl("status") == ["next"]
    assert dst.nodes["build"].fl("status") == ["idea"]
    # needs re-pointed at the renamed ids and resolving
    assert dst.nodes["ship-decision"].fl("needs") == ["plan-build"]
    assert resolve_need(dst, "plan-build") == "plan-build"
    # the unclashing sections kept their ids
    assert dst.nodes["ship-decision"].parent == "inbox"
    assert dst.nodes["launch"].parent == "inbox"
    # both duplicate titles are reported, in title order
    assert r["duplicates"] == [
        {"title": "Build", "source": "plan-build", "target": ["build"]},
        {"title": "Design", "source": "plan-design", "target": ["design"]},
    ]
    assert r["warnings"] == []


def test_no_possible_duplicates_when_the_titles_differ(vault):
    (vault / B).write_text(OTHER.replace("## Design\nstatus:: next", "## Drafting\nstatus:: next"))
    r = apply_ops(vault, A, _merge())
    dst = load_plan(vault, B)
    # no clash: design moved under its own id
    assert dst.nodes["design"].fl("status") == ["done"]
    assert r["duplicates"] == []


def test_needs_written_by_title_still_resolve_after_the_move(vault):
    # build needs Design in title form; the merge renames A's design, so the need is
    # re-pointed at the new id and resolves in the target
    (vault / A).write_text((vault / A).read_text().replace("needs:: design", "needs:: [[#Design]]"))
    r = apply_ops(vault, A, _merge())
    dst = load_plan(vault, B)
    assert dst.nodes["build"].fl("needs") == ["plan-design"]
    assert resolve_need(dst, "plan-design") == "plan-design"
    assert r["warnings"] == []


def test_a_cross_plan_move_still_refuses_a_clashing_id(vault):
    # the refusal stays where it always lived: the cross-plan move of a single node
    before = ((vault / A).read_text(), (vault / B).read_text())
    with pytest.raises(OpError, match="already has id"):
        apply_ops(vault, A, [{"op": "move", "node": "design", "parent": "inbox", "into": B}])
    assert ((vault / A).read_text(), (vault / B).read_text()) == before


def test_dry_run_merge_reports_without_writing(vault):
    before = ((vault / A).read_text(), (vault / B).read_text())
    r = apply_ops(vault, A, _merge(), dry_run=True)
    assert r["dry_run"] is True
    assert r["duplicates"] == [{"title": "Design", "source": "plan-design", "target": ["design"]}]
    assert any("plan-design" in line for line in r["log"])
    assert ((vault / A).read_text(), (vault / B).read_text()) == before


def test_merge_still_requires_into_and_parent_and_no_self(vault):
    before = ((vault / A).read_text(), (vault / B).read_text())
    with pytest.raises(OpError, match="into"):
        apply_ops(vault, A, [{"op": "merge", "parent": "inbox"}])
    with pytest.raises(OpError, match="No node 'nope'"):
        apply_ops(vault, A, [{"op": "merge", "into": B, "parent": "nope"}])
    with pytest.raises(OpError, match="into itself"):
        apply_ops(vault, A, [{"op": "merge", "into": A, "parent": "root"}])
    assert ((vault / A).read_text(), (vault / B).read_text()) == before
