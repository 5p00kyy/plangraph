import shutil
from pathlib import Path

import pytest

from plangraph.analysis import analyse
from plangraph.model import load_plan
from plangraph.ops import Conflict, OpError, apply_ops

FIX = Path(__file__).parent / "fixtures" / "vault"
P = "Projects/Demo/Plan.md"


@pytest.fixture()
def vault(tmp_path):
    d = tmp_path / "vault"
    shutil.copytree(FIX, d)
    return d


def test_parse_tree_and_fields(vault):
    p = load_plan(vault, P)
    assert p.nodes["root"].children == ["design", "build", "ship-decision", "launch"]
    assert p.nodes["build"].children == ["api", "ui", "shared-model"]
    assert p.nodes["ui"].fl("code") == ["src/ui/"]
    assert p.nodes["ship-decision"].kind == "decision"
    assert p.nodes["root"].desc == "Ship the demo."


def test_fenced_code_is_not_a_heading(vault):
    f = vault / P
    f.write_text(f.read_text() + "\n## Notes\n```\n# not a heading\nstatus:: done\n```\n")
    p = load_plan(vault, P)
    assert "not-a-heading" not in p.nodes
    assert p.nodes["notes"].status == "idea"


def test_needs_lift_to_leaves_and_waves_respect_clashes(vault):
    a = analyse(load_plan(vault, P))
    # build needs design (done) so api + shared-model are ready; they share src/api.py
    assert a.ready == ["api", "shared-model"]
    assert {"a": "api", "b": "shared-model", "kind": "hard", "files": ["src/api.py"]} in a.conflicts
    w1 = a.waves[0]["nodes"]
    assert not ({"api", "shared-model"} <= set(w1)), "hard clash must not share a wave"
    # launch waits on the decision which waits on every build leaf
    assert a.deps["ship-decision"] == {"api", "ui", "shared-model"}
    assert a.deps["launch"] == {"ship-decision"}
    assert a.critical[0] == "api" and a.critical[-1] == "launch"


def test_checks(vault):
    codes = {(c["code"], c["node"]) for c in analyse(load_plan(vault, P)).checks}
    assert ("oversized", "ui") in codes
    assert ("no-acceptance", "ui") in codes
    assert ("decision-unowned", "ship-decision") in codes


def test_cycle_detected(vault):
    apply_ops(vault, P, [{"op": "link", "from": "design", "to": "launch"}])
    a = analyse(load_plan(vault, P))
    assert any(c["code"] == "cycle" for c in a.checks)


def test_dangling_need(vault):
    apply_ops(vault, P, [{"op": "set", "node": "launch", "field": "needs", "value": ["nope"]}])
    a = analyse(load_plan(vault, P))
    assert any(c["code"] == "dangling-need" and c["node"] == "launch" for c in a.checks)


def test_split_then_reparse_keeps_ids(vault):
    apply_ops(vault, P, [{"op": "split", "node": "ui", "children": [
        {"title": "UI shell", "fields": {"size": "S", "accept": ["renders"]}},
        {"title": "UI forms", "fields": {"needs": ["ui-shell"], "accept": ["submits"]}}]}])
    p = load_plan(vault, P)
    assert p.nodes["ui"].children == ["ui-shell", "ui-forms"]
    assert p.nodes["ui-shell"].level == 4
    a = analyse(p)
    assert a.deps["ui-forms"] >= {"ui-shell", "api"}  # inherited from ui's needs:: api


def test_link_pins_target_id_and_unlink(vault):
    apply_ops(vault, P, [{"op": "link", "from": "launch", "to": "shared-model"}])
    text = (vault / P).read_text()
    assert "id:: shared-model" in text
    p = load_plan(vault, P)
    assert "shared-model" in p.nodes["launch"].fl("needs")
    apply_ops(vault, P, [{"op": "unlink", "from": "launch", "to": "shared-model"}])
    assert "shared-model" not in load_plan(vault, P).nodes["launch"].fl("needs")


def test_rename_keeps_links(vault):
    apply_ops(vault, P, [{"op": "rename", "node": "api", "title": "HTTP API"}])
    p = load_plan(vault, P)
    assert "api" in p.nodes and p.nodes["api"].title == "HTTP API"
    assert analyse(p).deps["ui"] >= {"api"}


def test_stale_base_refused(vault):
    p = load_plan(vault, P)
    base = p.file_hashes()
    (vault / P).write_text((vault / P).read_text() + "\nedited in obsidian\n")
    with pytest.raises(Conflict):
        apply_ops(vault, P, [{"op": "status", "node": "api", "value": "done"}], base=base)


def test_dry_run_writes_nothing(vault):
    before = (vault / P).read_text()
    r = apply_ops(vault, P, [{"op": "status", "node": "api", "value": "done"}], dry_run=True)
    assert "+status:: done" in r["diff"]
    assert (vault / P).read_text() == before


def test_move_reindents(vault):
    apply_ops(vault, P, [{"op": "move", "node": "launch", "parent": "build"}])
    p = load_plan(vault, P)
    assert p.nodes["launch"].parent == "build" and p.nodes["launch"].level == 3


def test_move_under_descendant_refused(vault):
    with pytest.raises(OpError):
        apply_ops(vault, P, [{"op": "move", "node": "build", "parent": "api"}])


def test_self_branch_link_refused(vault):
    with pytest.raises(OpError):
        apply_ops(vault, P, [{"op": "link", "from": "api", "to": "build"}])


def test_subplan_file(vault):
    sub = vault / "Projects/Demo/UI Plan.md"
    sub.write_text("# UI detail\n\n## Shell\naccept:: renders\n\n## Forms\nneeds:: shell\naccept:: submits\n")
    apply_ops(vault, P, [{"op": "set", "node": "ui", "field": "plan", "value": "[[UI Plan]]"}])
    p = load_plan(vault, P)
    assert p.nodes["ui"].children == ["shell", "forms"]
    assert p.nodes["shell"].file == "Projects/Demo/UI Plan.md"
    apply_ops(vault, P, [{"op": "add", "parent": "ui", "title": "Styles", "fields": {"accept": ["themed"]}}])
    assert "## Styles" in sub.read_text()


def test_done_parent_finishes_children(vault):
    apply_ops(vault, P, [{"op": "status", "node": "build", "value": "done"}])
    a = analyse(load_plan(vault, P))
    assert {"api", "ui", "shared-model"} <= a.finished
    assert a.ready == ["ship-decision"]


def test_no_anchor_check_only_with_repo(vault):
    codes = {(c["code"], c["node"]) for c in analyse(load_plan(vault, P)).checks}
    assert not any(c == "no-anchors" for c, _ in codes)
    f = vault / P
    f.write_text(f.read_text().replace("project: Demo", "project: Demo\nrepo: /tmp/none"))
    codes = {(c["code"], c["node"]) for c in analyse(load_plan(vault, P)).checks}
    assert ("no-anchors", "launch") in codes


def test_human_nodes_do_not_use_worker_slots(vault):
    f = vault / P
    extra = "".join(f"\n## Task {i}\naccept:: t{i}\n" for i in range(4)) + "\n## Pick vendor\nkind:: decision\nowner:: you\n"
    f.write_text(f.read_text() + extra)
    w1 = analyse(load_plan(vault, P), max_parallel=4).waves[0]["nodes"]
    assert "pick-vendor" in w1
    assert sum(1 for x in w1 if x != "pick-vendor") == 4
