"""Cross-plan move: {op: move, node, parent, into: <plan path>}; and rename with a new id,
which re-ids a node, re-points needs:: at it and frees the old id (for a cross-plan move)."""
import shutil
from pathlib import Path

import pytest

from plangraph.model import load_plan
from plangraph.ops import Conflict, OpError, apply_ops

FIX = Path(__file__).parent / "fixtures" / "vault"
A = "Projects/Demo/Plan.md"
B = "Projects/Demo/Other.md"

OTHER = """---
type: plan
project: Demo
---
# Other plan
Where things land.

## Inbox
status:: next

### Deep one
### Deep two
#### Deeper
##### Deepest

## Design
status:: next
"""


@pytest.fixture()
def vault(tmp_path):
    d = tmp_path / "vault"
    shutil.copytree(FIX, d)
    (d / B).write_text(OTHER)
    return d


def _mv(node, parent, into=B):
    return [{"op": "move", "node": node, "parent": parent, "into": into}]


def test_move_with_children(vault):
    res = apply_ops(vault, A, _mv("build", "inbox"))
    assert sorted(res["written"]) == sorted([A, B])
    src, dst = load_plan(vault, A), load_plan(vault, B)
    assert "build" not in src.nodes and "api" not in src.nodes
    assert dst.nodes["build"].parent == "inbox"
    assert dst.nodes["build"].children == ["api", "ui", "shared-model"]
    assert dst.nodes["api"].fl("code") == ["src/api.py"]
    assert dst.nodes["ui"].fl("needs") == ["api"]
    # untouched siblings stay put
    assert src.nodes["root"].children == ["design", "ship-decision", "launch"]
    assert dst.nodes["design"].parent == "root"


def test_ids_are_pinned_before_the_move(vault):
    apply_ops(vault, A, _mv("build", "inbox"))
    text = (vault / B).read_text()
    for nid in ("build", "api", "ui", "shared-model"):
        assert f"id:: {nid}\n" in text
    assert "id:: shared-model" in text   # slug differs from the title "Shared model"


def test_headings_are_releveled(vault):
    apply_ops(vault, A, _mv("build", "inbox"))
    dst = load_plan(vault, B)
    assert dst.nodes["inbox"].level == 2
    assert dst.nodes["build"].level == 3      # was 2, now under an H2
    assert dst.nodes["api"].level == 4        # was 3
    apply_ops(vault, A, _mv("launch", "deep-two"))
    assert load_plan(vault, B).nodes["launch"].level == 4


def test_move_under_plan_root_is_h2(vault):
    apply_ops(vault, A, _mv("launch", "root"))
    n = load_plan(vault, B).nodes["launch"]
    assert n.level == 2 and n.parent == "root"


def test_six_level_limit(vault):
    # deepest is H5; the moved Build (H2 + H3 children) would need H6 for Build and H7 for API
    with pytest.raises(OpError, match="six heading levels"):
        apply_ops(vault, A, _mv("build", "deepest"))
    assert (vault / A).read_text() == (FIX / "Projects/Demo/Plan.md").read_text()
    assert (vault / B).read_text() == OTHER


def test_id_collision_refused_and_nothing_written(vault):
    before = (vault / A).read_text(), (vault / B).read_text()
    with pytest.raises(OpError, match="already has id"):
        apply_ops(vault, A, _mv("design", "inbox"))      # B already has a 'design'
    assert ((vault / A).read_text(), (vault / B).read_text()) == before


def test_collision_on_a_descendant_is_refused(vault):
    f = vault / B
    f.write_text(OTHER + "\n## Api\nstatus:: idea\n")
    before = (vault / A).read_text(), f.read_text()
    with pytest.raises(OpError, match="api"):
        apply_ops(vault, A, _mv("build", "inbox"))
    assert ((vault / A).read_text(), f.read_text()) == before


def test_conflict_on_source_writes_nothing(vault):
    base = load_plan(vault, A).file_hashes() | load_plan(vault, B).file_hashes()
    (vault / A).write_text((vault / A).read_text() + "\nedited elsewhere\n")
    b_before, a_before = (vault / B).read_text(), (vault / A).read_text()
    with pytest.raises(Conflict):
        apply_ops(vault, A, _mv("launch", "inbox"), base=base)
    assert (vault / A).read_text() == a_before and (vault / B).read_text() == b_before


def test_conflict_on_target_writes_nothing(vault):
    base = load_plan(vault, A).file_hashes() | load_plan(vault, B).file_hashes()
    (vault / B).write_text(OTHER + "\n## Edited\n")
    a_before, b_before = (vault / A).read_text(), (vault / B).read_text()
    with pytest.raises(Conflict):
        apply_ops(vault, A, _mv("launch", "inbox"), base=base)
    assert (vault / A).read_text() == a_before and (vault / B).read_text() == b_before


def test_conflict_during_commit_writes_neither(vault, monkeypatch):
    """A file that changes between opening the edit and committing blocks both writes."""
    from plangraph import ops
    ed = ops.Editor(vault, A, None)
    ed.apply(_mv("launch", "inbox")[0])
    a_before = (vault / A).read_text()
    (vault / B).write_text(OTHER + "\n## Sneaky\n")
    b_sneaky = (vault / B).read_text()
    with pytest.raises(Conflict):
        ed.commit()
    assert (vault / A).read_text() == a_before and (vault / B).read_text() == b_sneaky


def test_dry_run_writes_nothing_and_shows_both_files(vault):
    before = (vault / A).read_text(), (vault / B).read_text()
    r = apply_ops(vault, A, _mv("launch", "inbox"), dry_run=True)
    assert r["dry_run"] and f"--- {A}" in r["diff"] and f"--- {B}" in r["diff"]
    assert ((vault / A).read_text(), (vault / B).read_text()) == before


def test_needs_pointing_at_moved_nodes_are_reported(vault):
    # ship-decision needs build (moves); launch needs [[#Ship decision]] (stays, fine)
    r = apply_ops(vault, A, _mv("build", "inbox"))
    msgs = r["warnings"]
    assert any("ship-decision needs build" in m for m in msgs)
    assert not any(m.startswith("launch ") for m in msgs)
    # the dangling need is still in the file: reported, not silently removed
    assert load_plan(vault, A).nodes["ship-decision"].fl("needs") == ["build"]


def test_needs_in_moved_nodes_pointing_behind_are_reported(vault):
    # B has no 'ship-decision', so launch's need on it dangles in B
    r = apply_ops(vault, A, _mv("launch", "inbox"))
    assert any("launch needs" in m and "ship-decision" in m and "dangles" in m for m in r["warnings"])


def test_needs_that_move_together_are_kept_silently(vault):
    r = apply_ops(vault, A, _mv("build", "inbox"))
    assert not any(m.startswith("ui ") for m in r["warnings"])      # ui needs api: both moved
    assert load_plan(vault, B).nodes["ui"].fl("needs") == ["api"]


def _assert_ship_and_build_merged(vault, r):
    # ship-decision needs build: both ends moved to B in the same batch, so the need
    # resolves there and must not warn -- in either move order
    assert not any("ship-decision needs build" in m for m in r["warnings"])
    dst, src = load_plan(vault, B), load_plan(vault, A)
    assert "ship-decision" not in src.nodes
    assert dst.nodes["ship-decision"].fl("needs") == ["build"]     # intact, and it resolves in B
    # the real danglers are still warned: launch stayed in A, and build meant A's design
    assert any("launch needs ship-decision" in m and "dangles" in m for m in r["warnings"])
    assert any("build needs 'design'" in m for m in r["warnings"])
    assert len(r["warnings"]) == 2


def test_needs_that_both_moved_in_the_same_batch_are_silently_kept(vault):
    # a whole-plan merge: sections move into Plan.md one op per section in a single apply
    _assert_ship_and_build_merged(vault, apply_ops(vault, A, _mv("build", "inbox") + _mv("ship-decision", "inbox")))


def test_needs_that_both_moved_in_the_same_batch_are_silently_kept_needer_first(vault):
    _assert_ship_and_build_merged(vault, apply_ops(vault, A, _mv("ship-decision", "inbox") + _mv("build", "inbox")))


def test_needs_that_would_resolve_to_another_node_are_flagged(vault):
    # B has its own 'design' node, so build's `needs:: design` silently re-points there
    r = apply_ops(vault, A, _mv("build", "inbox"))
    assert any("build needs 'design'" in m for m in r["warnings"])


def test_no_warnings_for_a_clean_move(vault):
    r = apply_ops(vault, A, _mv("ui", "inbox"))
    # ui needs api, which stays behind
    assert len(r["warnings"]) == 1 and "ui needs 'api'" in r["warnings"][0]
    r = apply_ops(vault, A, _mv("shared-model", "inbox"))       # no needs:: anywhere near it
    assert r["warnings"] == []


def test_unknown_target_plan_or_parent(vault):
    with pytest.raises(OpError, match="No plan at"):
        apply_ops(vault, A, _mv("launch", "inbox", into="Projects/Demo/Nope.md"))
    with pytest.raises(OpError, match="No node 'nope'"):
        apply_ops(vault, A, _mv("launch", "nope"))
    with pytest.raises(OpError, match="inside the vault"):
        apply_ops(vault, A, _mv("launch", "inbox", into="../../etc/passwd"))


def test_into_without_md_and_into_same_plan(vault):
    apply_ops(vault, A, _mv("launch", "inbox", into=B[:-3]))
    assert load_plan(vault, B).nodes["launch"].parent == "inbox"
    # `into` naming the source plan is an ordinary move
    apply_ops(vault, A, [{"op": "move", "node": "ui", "parent": "root", "into": A}])
    assert load_plan(vault, A).nodes["ui"].parent == "root"


def test_cannot_move_root(vault):
    with pytest.raises(OpError, match="plan root"):
        apply_ops(vault, A, _mv("root", "inbox"))


def test_moves_back_and_forth_round_trip(vault):
    apply_ops(vault, A, _mv("build", "inbox"))
    apply_ops(vault, B, _mv("build", "root", into=A))
    src = load_plan(vault, A)
    assert src.nodes["build"].parent == "root" and src.nodes["api"].level == 3


def test_service_apply_journals_both_plans(vault, tmp_path, monkeypatch):
    from plangraph import journal, service
    monkeypatch.setenv("PLANGRAPH_JOURNAL_DIR", str(tmp_path / "journal"))
    monkeypatch.setattr(service, "VAULT", vault)
    v = service.view(A)
    base = v["base"] | service.view(B)["base"]
    r = service.apply(A, _mv("launch", "inbox"), base=base, actor="test")
    assert sorted(r["written"]) == sorted([A, B])
    for p in (A, B):
        es = journal.read_entries(p, kinds=["plan.apply"])
        assert len(es) == 1 and es[0]["actor"] == "test" and es[0]["ops"][0]["into"] == B


# -- rename with a new id: re-ids a node, re-points needs::, frees the old id ---------------

def test_rename_with_new_id_repoints_needs(vault):
    r = apply_ops(vault, A, [{"op": "rename", "node": "build", "title": "Construct", "id": "construct"}])
    assert r["written"] == [A]
    p = load_plan(vault, A)
    assert "construct" in p.nodes and "build" not in p.nodes
    assert p.nodes["construct"].title == "Construct"
    # the need that pointed at the old id is re-pointed at the new one
    assert p.nodes["ship-decision"].fl("needs") == ["construct"]
    # needs that pointed elsewhere are untouched
    assert p.nodes["construct"].fl("needs") == ["design"]
    assert p.nodes["launch"].fl("needs") == ["[[#Ship decision]]"]
    # the new id is pinned so links keep resolving
    assert "id:: construct" in (vault / A).read_text()


def test_rename_with_new_id_repoints_title_form_needs(vault):
    # launch needs [[#Ship decision]] (title form); the rename re-points it at the new id
    apply_ops(vault, A, [{"op": "rename", "node": "ship-decision", "title": "Go or no-go", "id": "go-no-go"}])
    p = load_plan(vault, A)
    assert p.nodes["go-no-go"].title == "Go or no-go"
    assert p.nodes["launch"].fl("needs") == ["go-no-go"]
    assert p.nodes["go-no-go"].fl("needs") == ["build"]     # build was not renamed


def test_rename_with_its_own_id_is_a_plain_title_rename(vault):
    apply_ops(vault, A, [{"op": "rename", "node": "api", "title": "API surface", "id": "api"}])
    p = load_plan(vault, A)
    assert p.nodes["api"].title == "API surface"
    assert p.nodes["ui"].fl("needs") == ["api"]


def test_rename_with_new_id_is_normalized_like_other_ids(vault):
    apply_ops(vault, A, [{"op": "rename", "node": "launch", "title": "Ship it", "id": "Ship It"}])
    p = load_plan(vault, A)
    assert "ship-it" in p.nodes and "launch" not in p.nodes
    assert "id:: ship-it" in (vault / A).read_text()


def test_rename_to_a_taken_id_is_refused_and_writes_nothing(vault):
    before = (vault / A).read_text()
    with pytest.raises(OpError, match="Plan already has an item with id 'build'"):
        apply_ops(vault, A, [{"op": "rename", "node": "design", "title": "Design work", "id": "build"}])
    assert (vault / A).read_text() == before


def test_rename_cannot_take_the_plan_root_id(vault):
    before = (vault / A).read_text()
    with pytest.raises(OpError, match="'root'"):
        apply_ops(vault, A, [{"op": "rename", "node": "design", "title": "X", "id": "root"}])
    assert (vault / A).read_text() == before


def test_rename_with_new_id_repoints_needs_in_subplan_files(vault):
    # a needs:: that lives in the plan:: sub-plan file is rewritten too (same plan, other file)
    (vault / "Projects" / "Demo" / "More.md").write_text("# More\n\n## Detail\nneeds:: build\n")
    (vault / A).write_text((vault / A).read_text().replace("## Build\nneeds:: design",
                                                          "## Build\nneeds:: design\nplan:: [[More]]"))
    r = apply_ops(vault, A, [{"op": "rename", "node": "build", "title": "Construct", "id": "construct"}])
    assert sorted(r["written"]) == sorted([A, "Projects/Demo/More.md"])
    p = load_plan(vault, A)
    assert p.nodes["detail"].parent == "construct"
    assert p.nodes["detail"].fl("needs") == ["construct"]
    assert "needs:: construct" in (vault / "Projects" / "Demo" / "More.md").read_text()


def test_rename_with_new_id_frees_an_id_for_a_cross_plan_move(vault):
    # the stuck consolidation: B already has a 'design', so A's design couldn't move there.
    # rename B's design to a new id first, then the move goes through.
    r = apply_ops(vault, B, [{"op": "rename", "node": "design", "title": "Design (other)", "id": "other-design"}])
    assert r["written"] == [B]
    res = apply_ops(vault, A, _mv("design", "inbox"))
    src, dst = load_plan(vault, A), load_plan(vault, B)
    assert "design" not in src.nodes
    assert dst.nodes["design"].parent == "inbox"
    assert "other-design" in dst.nodes
    # build stayed in A and its need on the moved design now dangles: reported, not blocked
    assert any("build needs design" in m for m in res["warnings"])


# -- a rename in the same batch: the re-id must not hide real dangling needs --------------

def test_rename_then_move_still_warns_for_the_needed_node(vault):
    # ship-decision -> sd2 frees the id and re-points launch's need; the move then cuts the
    # batch: launch stays in A (its need on sd2 dangles) and sd2 needs build, which stayed in A
    r = apply_ops(vault, A, [
        {"op": "rename", "node": "ship-decision", "title": "Ship decision", "id": "sd2"},
    ] + _mv("sd2", "inbox"))
    assert sorted(r["warnings"]) == sorted([
        "launch needs sd2, which moved to Projects/Demo/Other.md: its needs:: now "
        "dangles (cross-plan needs aren't supported; unlink or restructure)",
        "sd2 needs 'build' (build in Projects/Demo/Plan.md), which stayed behind: its needs:: "
        "now dangles (cross-plan needs aren't supported)",
    ])
    # the needs are still in the files: reported, not silently removed
    assert load_plan(vault, B).nodes["sd2"].fl("needs") == ["build"]
    assert load_plan(vault, A).nodes["launch"].fl("needs") == ["sd2"]


def test_rename_then_move_still_warns_for_the_needer(vault):
    # launch -> l2, then l2 moves to B: its need on ship-decision stays behind in A
    r = apply_ops(vault, A, [
        {"op": "rename", "node": "launch", "title": "Launch", "id": "l2"},
    ] + _mv("l2", "inbox"))
    assert r["warnings"] == [
        "l2 needs '[[#Ship decision]]' (ship-decision in Projects/Demo/Plan.md), which stayed "
        "behind: its needs:: now dangles (cross-plan needs aren't supported)",
    ]
    assert load_plan(vault, B).nodes["l2"].fl("needs") == ["[[#Ship decision]]"]


def test_rename_in_batch_does_not_warn_a_repointed_need(vault):
    # a rename re-points the plan's needs at the new id; a sibling move in the same batch must
    # not turn the re-pointed need into a new false positive
    r = apply_ops(vault, A, [
        {"op": "rename", "node": "build", "title": "Build work", "id": "bx"},
    ] + _mv("launch", "inbox"))
    assert load_plan(vault, A).nodes["ship-decision"].fl("needs") == ["bx"]
    # the only dangler is launch's need on the ship decision, which stayed behind
    assert r["warnings"] == [
        "launch needs '[[#Ship decision]]' (ship-decision in Projects/Demo/Plan.md), which "
        "stayed behind: its needs:: now dangles (cross-plan needs aren't supported)",
    ]


def test_rename_then_move_still_warns_when_the_needer_has_several_needs(vault):
    # the needer has two needs: the rename re-points the title-form one at the new id and the
    # move cuts it. The re-pointed need must still warn -- it must not be mistaken for a
    # need that already dangled before the batch just because the needer lists more than one
    (vault / A).write_text((vault / A).read_text()
                           .replace("needs:: [[#Ship decision]]",
                                    "needs:: [[#Ship decision]], design"))
    r = apply_ops(vault, A, [
        {"op": "rename", "node": "ship-decision", "title": "Ship decision", "id": "sd2"},
    ] + _mv("sd2", "inbox"))
    assert sorted(r["warnings"]) == sorted([
        "launch needs sd2, which moved to Projects/Demo/Other.md: its needs:: now "
        "dangles (cross-plan needs aren't supported; unlink or restructure)",
        "sd2 needs 'build' (build in Projects/Demo/Plan.md), which stayed behind: its needs:: "
        "now dangles (cross-plan needs aren't supported)",
    ])
    # the needs are still in the files: reported, not silently removed
    assert load_plan(vault, A).nodes["launch"].fl("needs") == ["sd2", "design"]
    assert load_plan(vault, B).nodes["sd2"].fl("needs") == ["build"]
