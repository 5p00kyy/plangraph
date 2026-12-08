"""The fixed MCP budget (Projects/Demo Plan/Efficiency and Recall Rules, token rules 2 and 3).

The always-loaded surface — every tool's name + description + JSON schema — must stay under
2,500 chars, and every tool result must be a short summary carrying item ids; full detail is
fetched on request, never inlined. The budget check must count all three components: a bloat
that only inflates a description is still bloat.
"""
import asyncio
import json
import re
import shutil
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest


def _purge_foreign_site_packages() -> None:
    # The gate's accept line can run under a PYTHONPATH that leaks another
    # Python version's site-packages (shared terminal env between agent and
    # worker). Foreign-version packages (e.g. a 3.14-native pydantic_core)
    # then shadow the venv's on sys.path and `from plangraph import mcp_server`
    # dies with an ABI ImportError — a false regression on every such gate run.
    # Purge entries whose site-packages belong to a different interpreter.
    own = f"python{sys.version_info[0]}.{sys.version_info[1]}"
    for entry in list(sys.path):
        if "site-packages" not in entry:
            continue
        m = re.search(r"python\d+\.\d+", entry)
        if m and m.group(0) != own:
            sys.path.remove(entry)


_purge_foreign_site_packages()

FIX = Path(__file__).parent / "fixtures" / "vault"
P = "Projects/Demo/Plan.md"

from plangraph import mcp_server as m
from plangraph import service as svc


def live_tools():
    return asyncio.run(m.mcp.list_tools())


def bloat_tool():
    """A tool whose only sin is a 600-character description: its name and schema are tiny."""
    from mcp.server.mcpserver import MCPServer
    s = MCPServer("bloat-surface", instructions="")

    @s.tool(description="b" * 600)
    def bloated(a: str = "") -> str:
        return "bloat"

    return asyncio.run(s.list_tools())[0]


# --- the budget ---------------------------------------------------------------

def test_footprint_counts_names_descriptions_and_schemas():
    t = SimpleNamespace(name="n" * 10, description="d" * 20,
                        input_schema={"properties": {"x": {"type": "string"}}})
    expected = 10 + 20 + len(json.dumps({"properties": {"x": {"type": "string"}}}, separators=(",", ":")))
    assert m.tool_footprint(t) == expected
    assert m.surface_total([t]) == expected


def test_the_registered_surface_is_under_budget():
    total = m.check_budget()  # raises BudgetError when over
    assert total <= m.BUDGET
    names = {t.name for t in live_tools()}
    assert {"plan", "plan_show", "plan_next", "plan_apply", "plan_brief", "plan_check",
            "plan_add", "plan_retro"} <= names


def test_a_600_char_description_pushes_the_surface_over_budget():
    """Adversarial case 1: registering a tool with a 600-character description must make the
    budget check fail."""
    surface = live_tools()
    assert m.check_budget(surface) == m.surface_total(surface)  # the clean surface passes
    with pytest.raises(m.BudgetError):
        m.check_budget(surface + [bloat_tool()])
    assert m.surface_total(surface + [bloat_tool()]) > m.BUDGET


def test_a_description_only_bloat_is_caught_because_descriptions_count():
    """Adversarial case 2: a total that counted names and schemas but omitted descriptions would
    leave a description-only bloat under budget and let it slip through — so all three count."""
    surface = live_tools() + [bloat_tool()]
    stripped = [SimpleNamespace(name=t.name, description="", input_schema=t.input_schema)
                for t in surface]
    assert m.surface_total(stripped) <= m.BUDGET          # names + schemas alone: under budget, bloat slips
    with pytest.raises(m.BudgetError):
        m.check_budget(surface)                           # counting all three parts: the bloat is caught


def test_main_runs_the_budget_check_before_serving(monkeypatch):
    ran = []
    monkeypatch.setattr(m, "check_budget", lambda: ran.append("check"))
    monkeypatch.setattr(m.mcp, "run", lambda: ran.append("run"))
    m.main()
    assert ran == ["check", "run"]
    monkeypatch.setattr(m, "check_budget",
                        lambda: (_ for _ in ()).throw(m.BudgetError("over budget")))
    with pytest.raises(m.BudgetError):
        m.main()
    assert ran == ["check", "run"]  # refused: the server never started


# --- the result contract ------------------------------------------------------

def test_inline_full_object_fails_the_result_contract():
    """Adversarial case 3: a tool whose response body inlines the full object instead of a short
    summary with an ID fails the result contract even while its description stays short."""
    node = {"id": "api", "title": "API", "eff": "active", "desc": "d" * 500,
            "accept": ["endpoints return 200"], "code": ["src/api.py"],
            "live": {"kanban": {"status": "running", "card": "t_123"}}}
    inline = json.dumps(node)
    assert any("JSON" in v for v in m.result_violations(inline))
    # a short summary carrying the item ID is compliant
    assert m.result_violations("Ready now:\n- API [api] M (critical)") == []
    # an error line is the whole answer, and so is an empty result
    assert m.result_violations("ERROR: no such node: x") == []
    assert m.result_violations("") == []
    # over-length answers violate even when not JSON
    assert m.result_violations("x" * (m.RESULT_BUDGET + 1))


def test_an_itemized_answer_without_item_ids_fails_the_result_contract():
    """The 'carrying the item id' half of the contract: an itemized default answer that names no
    fetchable id (no [node id], no plan path, no slug) is prose, not a summary."""
    prose = "Did the work:\n- fixed the login flow\n- updated the docs page\n- shipped the build"
    assert any("item id" in v for v in m.result_violations(prose))
    with_ids = ("Did the work:\n- fixed the login flow [login-fix]\n- updated the docs page [docs]\n"
                "- shipped the build [ship]")
    assert m.result_violations(with_ids) == []
    plans = ("Plans:\n- Demo (Projects/Demo/Plan.md): 1/2\n- Big (Projects/Big/Plan.md): 0/5\n"
             "- Small (Projects/Small/Plan.md): 3/3")
    assert m.result_violations(plans) == []  # the plan's .md path carries the id
    assert m.result_violations("Clean.") == []
    assert m.result_violations("Ready now:\n- API [api] M (critical)") == []  # one item is not a list


def test_the_detail_on_request_answers_are_exempt_from_the_length_cap():
    """The only answers exempt from the RESULT_BUDGET cap are the detail-on-request ones, named in code."""
    assert m.DETAIL_ON_REQUEST == {"plan_brief", "node", "export:spec"}
    long = "Detail " + "x" * 9000
    assert any("over the" in v for v in m.result_violations(long))   # a default answer that long fails
    assert not m.result_violations(long, detail=True)                # fetched detail may be long


@pytest.fixture()
def env(tmp_path, monkeypatch):
    d = tmp_path / "vault"
    shutil.copytree(FIX, d)
    monkeypatch.setenv("PLANGRAPH_JOURNAL_DIR", str(tmp_path / "journal"))
    monkeypatch.setattr(svc, "VAULT", d)
    from plangraph import journal
    journal.last_error = None
    return d


@pytest.fixture()
def large_env(env):
    """The env vault plus a generated plan with a few hundred leaves — the contract must hold at
    realistic size, not just on the tiny fixture (a dump that fits nowhere shows up here)."""
    P2 = "Projects/Large/Plan.md"
    svc.create_plan(P2, "Large", goal="generated in the test", project="Large")
    base = svc.view(P2, overlays=False)["base"]
    r = svc.apply(P2, [{"op": "add", "parent": "root", "title": f"Group {g}", "fields": {"size": "L"}}
                       for g in range(8)], base=base, dry_run=False)
    groups = r["effects"]["added"]
    ops = [{"op": "add", "parent": gid, "title": f"Leaf {i}-{j}",
            "fields": {"size": "M", "accept": ["works"], "code": [f"src/f{i}.py"]}}
           for i, gid in enumerate(groups) for j in range(40)]
    svc.apply(P2, ops, base=svc.view(P2, overlays=False)["base"], dry_run=False)
    return P2


def test_the_default_answers_are_bounded_on_a_large_plan(env, large_env):
    """On a plan with hundreds of leaves, every summary tool answers with counts plus the top
    items with ids and a fetch pointer — not the whole plan, check list or retro report."""
    P2 = large_env
    v = svc.view(P2)
    assert v["summary"]["leaves"] >= 300
    for tool, pointer in ((m.plan_show_tool, "plan_show(focus="),
                          (m.plan_next_tool, "plan(node)"),
                          (m.plan_check_tool, "plan(node)"),
                          (m.plan_retro_tool, "plangraph retro")):
        out = tool(P2)
        assert len(out) < m.RESULT_BUDGET, f"{tool.__name__} is {len(out)} chars"
        assert pointer in out and " more " in out, f"{tool.__name__} cut but shows no fetch pointer"
    # the counts lead: the tool says how much is left to fetch
    assert re.search(r"Ready now \(\d+\):", m.plan_next_tool(P2))


def test_registered_tools_answer_the_result_contract(env, monkeypatch):
    """Every answer the server actually returns is a short summary carrying item ids — detail
    (plan node, the spec, the brief) is fetched on request, not inlined, and is the only answer
    exempt from the length cap (DETAIL_ON_REQUEST)."""
    from plangraph import suggest
    monkeypatch.setattr(suggest, "suggest_split",
                        lambda *a, **k: {"ok": False, "error": "no planner profile on this machine", "raw": ""})
    d = {k: True for k in m.DETAIL_ON_REQUEST}
    calls = {
        "plan_list": (lambda: m.plan("list"), False),
        "plan_show": (lambda: m.plan_show_tool(P), False),
        "plan_next": (lambda: m.plan_next_tool(P), False),
        "plan_check": (lambda: m.plan_check_tool(P), False),
        "plan_node": (lambda: m.plan("node", {"path": P, "id": "api"}), d["node"]),
        "plan_brief": (lambda: m.plan_brief(P, "api"), d["plan_brief"]),
        "plan_apply": (lambda: m.plan_apply(P, [{"op": "status", "node": "api", "value": "done"}]), False),
        "plan_add": (lambda: m.plan_add(P, "build", "Quick thing", accept=["it works"], size="s"), False),
        "plan_retro": (lambda: m.plan_retro_tool(P), False),
        "plan_dispatch": (lambda: m.plan_dispatch(P, "plans", "builder", nodes=["api"]), False),
        "plan_export_spec": (lambda: m.plan("export", {"path": P, "what": "spec"}), d["export:spec"]),
        "plan_export_canvas": (lambda: m.plan_export(P), False),
        "plan_create": (lambda: m.plan_create("Projects/Demo/Second.md", "Second"), False),
        "plan_refresh_code_graph": (lambda: m.plan_refresh_code_graph(P), False),
        "plan_suggest_split": (lambda: m.plan_suggest_split(P, "ui"), False),
    }
    for name, (call, is_detail) in calls.items():
        out = call()
        assert not m.result_violations(out, detail=is_detail), \
            f"{name}: {m.result_violations(out, detail=is_detail)}\n{out[:400]}"


def test_every_answer_on_a_large_plan_satisfies_the_result_contract(env, large_env, monkeypatch):
    """Live contract at realistic size: default answers under budget with ids, the only long
    answers the DETAIL_ON_REQUEST ones (checked with detail=True). Fails on code that dumps the
    whole plan — it passed before only because the fixture vault is tiny."""
    from plangraph import suggest
    monkeypatch.setattr(suggest, "suggest_split",
                        lambda *a, **k: {"ok": False, "error": "no planner profile on this machine", "raw": ""})
    P2 = large_env
    d = {k: True for k in m.DETAIL_ON_REQUEST}
    v = svc.view(P2)
    leaf = [n for n in v["nodes"] if not n["children"] and n["id"] != v["root"]][0]["id"]
    calls = {
        "plan_list": (lambda: m.plan("list"), False),
        "plan_show": (lambda: m.plan_show_tool(P2), False),
        "plan_next": (lambda: m.plan_next_tool(P2), False),
        "plan_check": (lambda: m.plan_check_tool(P2), False),
        "plan_node": (lambda: m.plan("node", {"path": P2, "id": leaf}), d["node"]),
        "plan_brief": (lambda: m.plan_brief(P2, leaf), d["plan_brief"]),
        "plan_apply": (lambda: m.plan_apply(P2, [{"op": "status", "node": leaf, "value": "done"}]), False),
        "plan_add": (lambda: m.plan_add(P2, v["root"], "Quick thing", accept=["it works"], size="s"), False),
        "plan_retro": (lambda: m.plan_retro_tool(P2), False),
        "plan_dispatch": (lambda: m.plan_dispatch(P2, "plans", "builder", nodes=[leaf]), False),
        "plan_export_spec": (lambda: m.plan("export", {"path": P2, "what": "spec"}), d["export:spec"]),
        "plan_export_canvas": (lambda: m.plan_export(P2), False),
        "plan_create": (lambda: m.plan_create("Projects/Large/Second.md", "Second"), False),
        "plan_refresh_code_graph": (lambda: m.plan_refresh_code_graph(P2), False),
        "plan_suggest_split": (lambda: m.plan_suggest_split(P2, leaf), False),
    }
    for name, (call, is_detail) in calls.items():
        out = call()
        assert not m.result_violations(out, detail=is_detail), \
            f"{name}: {m.result_violations(out, detail=is_detail)}\n{out[:400]}"


def test_the_router_reaches_the_demoted_actions(env, monkeypatch):
    """The actions moved off the always-loaded surface still work through the plan tool."""
    from plangraph import suggest
    monkeypatch.setattr(suggest, "suggest_split",
                        lambda *a, **k: {"ok": False, "error": "no planner profile on this machine", "raw": ""})
    assert m.plan("list") == m.plan_list()
    assert m.plan("node", {"path": P, "id": "api"}) == m.plan_node(P, "api")
    assert m.plan("export", {"path": P, "what": "spec"}) == m.plan_export(P, "spec")
    assert m.plan("refresh_code_graph", {"path": P}) == m.plan_refresh_code_graph(P)
    assert m.plan("suggest_split", {"path": P, "id": "ui"}) == m.plan_suggest_split(P, "ui")
    dispatch = m.plan("dispatch", {"path": P, "board": "plans", "assignee": "builder", "nodes": ["api"]})
    assert dispatch == m.plan_dispatch(P, "plans", "builder", nodes=["api"])
    # unknown action and missing args are ERROR lines, not tracebacks
    assert m.plan("explode").startswith("ERROR: unknown action")
    assert m.plan("node", {"path": P}).startswith("ERROR: plan(node) needs args")
