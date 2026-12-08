"""A plan's Plan.canvas is a view: after a successful write it is redrawn if one already sits next to the plan,
never created where there was none, and a canvas failure never fails the write."""
import json

import pytest

from plangraph import service

PLAN = "Projects/Canv/Plan.md"
TEXT = "---\ntype: plan\nproject: Canv\n---\n# Canv\nGoal.\n\n## Alpha\n\n## Beta\nneeds:: alpha\n"


@pytest.fixture()
def svc(tmp_path, monkeypatch):
    d = tmp_path / "vault"
    (d / PLAN).parent.mkdir(parents=True)
    (d / PLAN).write_text(TEXT)
    monkeypatch.setattr(service, "VAULT", d)
    return service


def _ids(svc):
    c = json.loads((svc.VAULT / "Projects/Canv/Plan.canvas").read_text())
    return {n["id"] for n in c["nodes"]}


ADD = [{"op": "add", "parent": "root", "title": "Gamma", "kind": "task"}]


def test_an_existing_canvas_is_redrawn_after_apply(svc):
    svc.export_canvas(PLAN)
    assert "gamma" not in _ids(svc)
    svc.apply(PLAN, ADD)
    assert "gamma" in _ids(svc)


def test_no_canvas_is_created_where_there_was_none(svc):
    svc.apply(PLAN, ADD)
    assert not (svc.VAULT / "Projects/Canv/Plan.canvas").exists()


def test_a_dry_run_leaves_the_canvas_alone(svc):
    svc.export_canvas(PLAN)
    before = (svc.VAULT / "Projects/Canv/Plan.canvas").read_text()
    svc.apply(PLAN, ADD, dry_run=True)
    assert (svc.VAULT / "Projects/Canv/Plan.canvas").read_text() == before


def test_a_canvas_failure_never_fails_the_write(svc, monkeypatch):
    svc.export_canvas(PLAN)

    def boom(*a, **k):
        raise RuntimeError("canvas exploded")
    monkeypatch.setattr(svc, "export_canvas", boom)
    res = svc.apply(PLAN, ADD)
    assert "Gamma" in (svc.VAULT / PLAN).read_text()
    assert res["effects"]["added"] == ["gamma"]
    assert svc.refresh_canvas(PLAN) is False
