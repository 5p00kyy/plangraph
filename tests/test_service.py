import asyncio
import shutil
from pathlib import Path

import pytest

FIX = Path(__file__).parent / "fixtures" / "vault"
P = "Projects/Demo/Plan.md"


@pytest.fixture()
def svc(tmp_path, monkeypatch):
    d = tmp_path / "vault"
    shutil.copytree(FIX, d)
    from plangraph import service
    monkeypatch.setattr(service, "VAULT", d)
    return service


def test_list_and_view(svc):
    rows = svc.list_plans()
    assert rows[0]["path"] == P and rows[0]["leaves"] == 6
    v = svc.view(P)
    assert v["summary"]["ready"] == 2
    assert {n["id"] for n in v["nodes"]} >= {"root", "api", "launch"}


def test_path_escape_refused(svc):
    with pytest.raises(ValueError):
        svc.view("../../etc/passwd.md")
    with pytest.raises(ValueError):
        svc.view("Projects/Demo/Plan.txt")


def test_effects_report_what_changed(svc):
    v = svc.view(P)
    r = svc.apply(P, [{"op": "status", "node": "api", "value": "done"}], base=v["base"], dry_run=True)
    e = r["effects"]
    assert "ui" in e["newly_ready"]
    assert e["critical_before"][0] == "api" and "api" not in e["critical_after"]
    r = svc.apply(P, [{"op": "status", "node": "api", "value": "done"}], base=v["base"])
    assert r["written"] == [P]
    assert r["base"] != v["base"]


def test_brief_names_fences(svc):
    b = svc.brief(P, "api")
    assert "## Done when" in b and "endpoints return 200" in b
    assert "Shared model" in b  # shares src/api.py


def test_spec_and_canvas(svc):
    s = svc.export_spec(P)
    assert "## Wave 1" in s and "- [ ] endpoints return 200" in s
    r = svc.export_canvas(P)
    assert (svc.VAULT / r["written"]).is_file()


def test_mcp_tools_registered():
    from plangraph.mcp_server import mcp
    names = {t.name for t in asyncio.run(mcp.list_tools())}
    assert {"plan_show", "plan_next", "plan_apply", "plan_brief", "plan_check"} <= names


def test_mcp_apply_defaults_to_dry_run(svc):
    from plangraph import mcp_server
    before = (svc.VAULT / P).read_text()
    out = mcp_server.plan_apply(P, [{"op": "status", "node": "api", "value": "done"}])
    assert out.startswith("DRY RUN") and "Newly ready: ui" in out
    assert (svc.VAULT / P).read_text() == before


def test_suggest_validator():
    from plangraph.suggest import _validate
    good = {"verdict": "split", "children": [
        {"id": "a", "title": "A", "size": "S", "accept": ["x"], "code": ["src/api.py"], "needs": []},
        {"id": "b", "title": "B", "size": "M", "accept": ["y"], "code": [], "needs": ["a"]}]}
    assert _validate(good, {"src/api.py"}, ["src/api.py"]) == []
    bad = {"verdict": "split", "children": [
        {"id": "a", "title": "A", "size": "L", "accept": [], "code": ["elsewhere.py"], "needs": ["zz"]}]}
    probs = _validate(bad, {"src/api.py"}, ["src/api.py"])
    assert len(probs) == 5


def test_dispatch_dry_run_skips_and_orders(svc):
    from plangraph.dispatch import plan_cards
    r = plan_cards(P, nodes=["build", "ship-decision"])
    by = {c["node"]: c for c in r["cards"]}
    assert by["ship-decision"]["skip"].startswith("is a decision")
    assert "no accept" in by["ui"]["skip"]
    assert by["api"]["skip"] is None and "## Done when" in by["api"]["brief"]
    assert by["ui"]["upstream"] == ["api", "design"]  # design inherited from Build


def test_write_keeps_file_mode(svc, tmp_path):
    import stat
    from plangraph.ops import _write_atomic
    f = tmp_path / "n.md"
    f.write_text("a")
    f.chmod(0o644)
    _write_atomic(f, "b")
    assert stat.S_IMODE(f.stat().st_mode) == 0o644 and f.read_text() == "b"
    g = tmp_path / "new.md"
    _write_atomic(g, "c")
    assert stat.S_IMODE(g.stat().st_mode) == 0o644
    assert not list(tmp_path.glob(".pg-*"))
