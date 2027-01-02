import shutil
from pathlib import Path

import pytest

from plangraph.model import load_plan
from plangraph.ops import OpError, apply_ops

FIX = Path(__file__).parent / "fixtures" / "vault"
P = "Projects/Demo/Plan.md"


def _vault(tmp_path):
    d = tmp_path / "vault"
    shutil.copytree(FIX, d)
    return d


def _text(vault):
    return (vault / P).read_text()


OPS = [
    {"op": "add", "parent": "build", "title": "Alpha", "fields": {"id": "alpha"}},
    {"op": "add", "parent": "build", "title": "Beta", "fields": {"id": "beta"}},
    {"op": "add", "parent": "build", "title": "Gamma", "fields": {"id": "gamma"}},
]


def test_applying_same_ops_twice_adds_no_copies(tmp_path):
    vault = _vault(tmp_path)
    apply_ops(vault, P, OPS)
    before = _text(vault)
    res = apply_ops(vault, P, OPS)
    assert _text(vault) == before
    assert not any("alpha-2" in n.id or "beta-2" in n.id or "gamma-2" in n.id
                   for n in load_plan(vault, P).nodes.values())
    assert len(res["warnings"]) == 3
    assert all("already there" in w for w in res["warnings"])


def test_dry_run_of_second_apply_says_already_there(tmp_path):
    vault = _vault(tmp_path)
    apply_ops(vault, P, OPS)
    before = _text(vault)
    res = apply_ops(vault, P, OPS, dry_run=True)
    assert _text(vault) == before
    assert res["would_write"] == []
    assert len(res["warnings"]) == 3
    assert all("already there" in w for w in res["warnings"])


def test_same_title_under_same_parent_is_already_there(tmp_path):
    vault = _vault(tmp_path)
    apply_ops(vault, P, [{"op": "add", "parent": "build", "title": "Alpha",
                          "fields": {"id": "alpha"}}])
    before = _text(vault)
    res = apply_ops(vault, P, [{"op": "add", "parent": "build", "title": "Alpha",
                                "fields": {"id": "alpha-again"}}])
    assert _text(vault) == before
    assert any("already there" in w for w in res["warnings"])


def test_same_id_under_same_parent_is_already_there(tmp_path):
    vault = _vault(tmp_path)
    apply_ops(vault, P, [{"op": "add", "parent": "build", "title": "Alpha",
                          "fields": {"id": "alpha"}}])
    before = _text(vault)
    res = apply_ops(vault, P, [{"op": "add", "parent": "build", "title": "Different title",
                                "fields": {"id": "alpha"}}])
    assert _text(vault) == before
    assert any("already there" in w for w in res["warnings"])


def test_same_title_under_another_parent_still_works(tmp_path):
    vault = _vault(tmp_path)
    apply_ops(vault, P, [{"op": "add", "parent": "build", "title": "Alpha",
                          "fields": {"id": "alpha"}}])
    apply_ops(vault, P, [{"op": "add", "parent": "root", "title": "Alpha",
                          "fields": {"id": "alpha-top"}}])
    plan = load_plan(vault, P)
    assert plan.nodes["alpha-top"].title == "Alpha"
    assert plan.nodes["alpha-top"].parent == "root"


def test_duplicate_inside_one_batch_adds_once(tmp_path):
    vault = _vault(tmp_path)
    res = apply_ops(vault, P, [
        {"op": "add", "parent": "build", "title": "Alpha", "fields": {"id": "alpha"}},
        {"op": "add", "parent": "build", "title": "Alpha", "fields": {"id": "alpha"}},
    ])
    assert [n for n in load_plan(vault, P).nodes.values() if n.title == "Alpha"]
    assert len([n for n in load_plan(vault, P).nodes.values() if n.title == "Alpha"]) == 1
    assert any("already there" in w for w in res["warnings"])


def test_duplicate_with_bogus_after_raises(tmp_path):
    vault = _vault(tmp_path)
    apply_ops(vault, P, [{"op": "add", "parent": "build", "title": "Alpha",
                          "fields": {"id": "alpha"}}])
    before = _text(vault)
    with pytest.raises(OpError, match="No node 'nope'"):
        apply_ops(vault, P, [{"op": "add", "parent": "build", "title": "Alpha",
                              "fields": {"id": "alpha"}, "after": "nope"}])
    assert _text(vault) == before


def test_duplicate_with_real_after_still_warns(tmp_path):
    vault = _vault(tmp_path)
    apply_ops(vault, P, [{"op": "add", "parent": "build", "title": "Alpha",
                          "fields": {"id": "alpha"}},
                         {"op": "add", "parent": "build", "title": "Beta",
                          "fields": {"id": "beta"}}])
    before = _text(vault)
    res = apply_ops(vault, P, [{"op": "add", "parent": "build", "title": "Alpha",
                                "fields": {"id": "alpha"}, "after": "beta"}])
    assert _text(vault) == before
    assert any("already there" in w for w in res["warnings"])


def test_a_new_task_with_a_renamed_tasks_old_name_is_added(tmp_path):
    """A rename keeps the old id, so the new task's automatic id is taken. It is still a different task."""
    vault = _vault(tmp_path)
    apply_ops(vault, P, [{"op": "add", "parent": "build", "title": "Payment page"}])
    apply_ops(vault, P, [{"op": "rename", "node": "payment-page", "title": "Billing page"}])
    res = apply_ops(vault, P, [{"op": "add", "parent": "build", "title": "Payment page"}])
    assert not any("already there" in w for w in res["warnings"])
    nodes = load_plan(vault, P).nodes
    assert nodes["payment-page"].title == "Billing page"
    assert nodes["payment-page-2"].title == "Payment page"
