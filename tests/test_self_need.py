"""A task that needs itself (or its own branch) can never start.

`check` already calls it an error, but readiness dropped the bad edge, so
`next` listed it as ready and put it in wave 1. Readiness must hold it
everywhere it is read: `analyse` (ready, waves, effective status), the
`next` surface (which says what held it and why), the dispatch that sends
work, and the web view (which still shows the task, waiting, with its check).
"""
import pytest

from plangraph import dispatch, mcp_server as m
from plangraph import service
from plangraph.analysis import analyse
from plangraph.model import load_plan

P = "Projects/SelfNeed/Plan.md"

PLAN = """---
type: plan
project: SelfNeed
---
# Trial

## Design
size:: S
accept:: run: true

## Scaffold
size:: S
needs:: [[#Scaffold]]
accept:: run: true
"""

# A leaf needs its own parent section, and a parent needs one of its own leaves.
BRANCH_PLAN = """---
type: plan
project: SelfNeed
---
# Trial

## Work
### Design
size:: S
needs:: [[#Work]]
accept:: run: true
### Build
size:: S
needs:: [[#Design]]
accept:: run: true

## Other
size:: S
needs:: [[#Other]]
accept:: run: true
"""

# A parent that needs itself holds every leaf under it, not just one.
PARENT_PLAN = """---
type: plan
project: SelfNeed
---
# Trial

## Work
needs:: [[#Work]]
### Design
size:: S
accept:: run: true
### Build
size:: S
accept:: run: true

## Free
size:: S
accept:: run: true
"""

CLEAN_PLAN = """---
type: plan
project: SelfNeed
---
# Trial

## Design
size:: S
accept:: run: true

## Scaffold
size:: S
needs:: [[#Design]]
accept:: run: true
"""


@pytest.fixture()
def vault(tmp_path, monkeypatch):
    d = tmp_path / "vault"
    d.mkdir()
    monkeypatch.setattr(service, "VAULT", d)
    return d


def _write(vault, body=PLAN):
    p = vault / P
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(body, encoding="utf-8")
    return P


def _analysis(vault, body=PLAN):
    _write(vault, body)
    return analyse(load_plan(vault, P))


def test_self_need_is_not_ready_and_not_in_any_wave(vault):
    an = _analysis(vault)
    assert an.ready == ["design"]
    assert [w["nodes"] for w in an.waves] == [["design"]]
    assert an.blocked_by["scaffold"] == ["scaffold"]
    assert an.eff_status["scaffold"] == "waiting"
    assert an.eff_status["design"] == "ready"
    # one error, the self-need itself: no second, duplicate cycle report
    assert [c["code"] for c in an.checks if c["severity"] == "error"] == ["self-need"]
    assert an.cycles == []
    assert "scaffold" in an.deps["scaffold"]


def test_next_says_which_task_is_held_and_why(vault):
    _write(vault)
    out = m.plan_next(P)
    assert "Ready now (1):" in out
    assert "- Design [design]" in out
    assert "- Scaffold [scaffold]" not in out.split("Waves")[0]
    assert "Wave 1: Design [design]" in out
    assert "Scaffold [scaffold]" not in out.split("Waves")[1]
    held = [ln for ln in out.splitlines() if "Scaffold" in ln and "Held" in ln]
    assert len(held) == 1
    assert "points at itself" in held[0]


def test_dispatch_by_wave_never_sends_self_need(vault):
    _write(vault)
    cards = dispatch.plan_cards(P, wave=1)["cards"]
    assert [c["node"] for c in cards] == ["design"]


def test_dispatch_by_named_node_refuses_self_need(vault):
    _write(vault)
    cards = {c["node"]: c for c in dispatch.plan_cards(P, nodes=["scaffold"])["cards"]}
    assert cards["scaffold"]["skip"] and "itself" in cards["scaffold"]["skip"]
    assert cards["scaffold"]["brief"] is None


def test_web_view_still_shows_held_task_waiting(vault):
    _write(vault)
    nodes = {n["id"]: n for n in service.view(P, overlays=False)["nodes"]}
    assert nodes["scaffold"]["ready"] is False
    assert nodes["scaffold"]["eff"] == "waiting"
    assert nodes["scaffold"]["waiting_on"] == ["scaffold"]
    assert any(c["code"] == "self-need" for c in nodes["scaffold"]["checks"])
    assert nodes["design"]["ready"] is True


def test_need_on_own_branch_holds_only_the_branch_leaves(vault):
    an = _analysis(vault, BRANCH_PLAN)
    assert an.ready == []
    assert an.waves == []
    # Design waits on its parent (which contains itself, and its sibling);
    # Build waits on Design, which can never finish; Other waits on itself.
    assert "design" in an.blocked_by["design"]
    assert an.blocked_by["build"] == ["design"]
    assert an.eff_status["build"] == "waiting"
    # Only the two self-needs: the parent expansion is not a Design/Build cycle.
    assert sorted(c["code"] for c in an.checks if c["severity"] == "error") == [
        "self-need", "self-need"]
    assert an.cycles == []


REAL_CYCLE_PLAN = """---
type: plan
project: SelfNeed
---
# Trial

## Work
### Design
size:: S
needs:: [[#Build]]
accept:: run: true
### Build
size:: S
needs:: [[#Design]]
accept:: run: true

## Free
size:: S
accept:: run: true
"""

CYCLE_BESIDE_SELF_NEED_PLAN = REAL_CYCLE_PLAN.replace(
    "## Free\nsize:: S\n", "## Free\nsize:: S\nneeds:: [[#Free]]\n")

DONE_SELF_NEED_PLAN = """---
type: plan
project: SelfNeed
---
# Trial

## Done
size:: S
status:: done
needs:: [[#Done]]
accept:: run: true

## Carded
size:: S
card:: t_1234abcd
needs:: [[#Carded]]
accept:: run: true
"""


def test_real_cycle_between_tasks_is_still_reported(vault):
    an = _analysis(vault, REAL_CYCLE_PLAN)
    assert an.ready == ["free"]
    assert [c for c in an.checks if c["code"] == "cycle"]
    assert an.cycles


def test_real_cycle_beside_a_self_need_is_still_reported(vault):
    an = _analysis(vault, CYCLE_BESIDE_SELF_NEED_PLAN)
    codes = sorted(c["code"] for c in an.checks if c["severity"] == "error")
    assert codes == ["cycle", "self-need"]
    assert an.ready == []


def test_parent_self_need_reports_no_cycle(vault):
    an = _analysis(vault, PARENT_PLAN)
    assert [c["code"] for c in an.checks if c["severity"] == "error"] == ["self-need"]
    assert an.cycles == []
    assert an.ready == ["free"]


def test_section_needing_its_own_task_reports_no_cycle(vault):
    body = REAL_CYCLE_PLAN.replace("needs:: [[#Build]]\n", "").replace(
        "needs:: [[#Design]]\n", "").replace(
        "## Work\n", "## Work\nneeds:: [[#Design]]\n")
    an = _analysis(vault, body)
    assert [c["code"] for c in an.checks if c["severity"] == "error"] == ["self-need"]
    assert an.cycles == []
    assert an.ready == ["free"]
    assert an.blocked_by["design"] == ["design"]
    assert an.blocked_by["build"] == ["design"]


def test_genuine_cycle_inside_a_self_needing_section_is_reported(vault):
    body = REAL_CYCLE_PLAN.replace("## Work\n", "## Work\nneeds:: [[#Work]]\n")
    an = _analysis(vault, body)
    assert sorted(c["code"] for c in an.checks if c["severity"] == "error") == [
        "cycle", "self-need"]
    assert an.cycles
    assert an.ready == ["free"]


def test_dispatch_old_reasons_win_over_self_need(vault):
    _write(vault, DONE_SELF_NEED_PLAN)
    cards = {c["node"]: c for c in dispatch.plan_cards(P, nodes=["done", "carded"])["cards"]}
    assert cards["done"]["skip"] == "is done"
    assert cards["carded"]["skip"] == "already has card t_1234abcd"
    assert cards["done"]["brief"] is None
    assert cards["carded"]["brief"] is None


def test_parent_self_need_holds_every_leaf_under_it(vault):
    an = _analysis(vault, PARENT_PLAN)
    assert an.ready == ["free"]
    assert [w["nodes"] for w in an.waves] == [["free"]]
    # The parent's need lifts to both leaves, and expands to both leaves.
    assert set(an.blocked_by["design"]) == {"design", "build"}
    assert set(an.blocked_by["build"]) == {"design", "build"}


def test_fixing_the_line_makes_the_task_ready_again(vault):
    _write(vault)
    assert analyse(load_plan(vault, P)).ready == ["design"]
    _write(vault, PLAN.replace("needs:: [[#Scaffold]]\n", ""))
    an = analyse(load_plan(vault, P))
    assert an.ready == ["design", "scaffold"]
    assert [w["nodes"] for w in an.waves] == [["design", "scaffold"]]
    assert [c for c in an.checks if c["severity"] == "error"] == []


def _cycle_in_section_plan(order, names=("A", "B", "C"), self_need_on="section"):
    """A genuine cycle through the section's leaves: each leaf needs the next
    (A -> C -> B -> A for the default names), listed in `order`. The self-need
    sits on the section (needs:: [[#Work]]) or on the first leaf (needs its
    own section)."""
    nxt = {names[i]: names[(i + 1) % len(names)] for i in range(len(names))}
    # default cycle direction above is A->C, C->B, B->A: reverse the mapping
    nxt = {v: k for k, v in nxt.items()}
    parts = ["---\ntype: plan\nproject: SelfNeed\n---\n# Trial\n\n## Work\n"]
    if self_need_on == "section":
        parts.append("needs:: [[#Work]]\n")
    for name in order:
        parts.append(f"### {name}\nsize:: S\n")
        if self_need_on == "leaf" and name == order[0]:
            parts.append("needs:: [[#Work]], [[#" + nxt[name] + "]]\n")
        else:
            parts.append(f"needs:: [[#{nxt[name]}]]\n")
        parts.append("accept:: run: true\n")
    parts.append("## Free\nsize:: S\naccept:: run: true\n")
    return "".join(parts)


@pytest.mark.parametrize("order", [("A", "B", "C"), ("C", "B", "A"), ("B", "C", "A"),
                                   ("C", "A", "B"), ("B", "A", "C"), ("A", "C", "B")])
def test_genuine_three_cycle_inside_self_needing_section_any_order(vault, order):
    an = _analysis(vault, _cycle_in_section_plan(order))
    assert sorted(c["code"] for c in an.checks if c["severity"] == "error") == [
        "cycle", "self-need"]
    assert len(an.cycles) == 1
    assert set(an.cycles[0]) == {"a", "b", "c", "a"}
    assert an.ready == ["free"]
    assert [w["nodes"] for w in an.waves] == [["free"]]


def test_genuine_three_cycle_inside_self_needing_section_renamed(vault):
    an = _analysis(vault, _cycle_in_section_plan(("Xray", "Yew", "Zed"),
                                                 names=("Xray", "Yew", "Zed")))
    assert sorted(c["code"] for c in an.checks if c["severity"] == "error") == [
        "cycle", "self-need"]
    assert len(an.cycles) == 1
    assert {c["node"] for c in an.checks if c["code"] == "cycle"} <= {"xray", "yew", "zed"}
    assert an.ready == ["free"]


def test_genuine_three_cycle_with_leaf_needing_its_section(vault):
    an = _analysis(vault, _cycle_in_section_plan(("A", "B", "C"), self_need_on="leaf"))
    assert sorted(c["code"] for c in an.checks if c["severity"] == "error") == [
        "cycle", "self-need"]
    assert len(an.cycles) == 1
    assert an.ready == ["free"]


def test_genuine_four_cycle_inside_self_needing_section(vault):
    an = _analysis(vault, _cycle_in_section_plan(
        ("One", "Two", "Three", "Four"), names=("One", "Two", "Three", "Four")))
    assert sorted(c["code"] for c in an.checks if c["severity"] == "error") == [
        "cycle", "self-need"]
    assert len(an.cycles) == 1
    assert set(an.cycles[0]) == {"one", "two", "three", "four", "one"}
    assert an.ready == ["free"]


def test_clean_plan_keeps_its_ready_state_and_order(vault):
    an = _analysis(vault, CLEAN_PLAN)
    assert an.ready == ["design"]
    assert [w["nodes"] for w in an.waves] == [["design"], ["scaffold"]]
    assert an.blocked_by["scaffold"] == ["design"]
    assert an.eff_status["scaffold"] == "waiting"
