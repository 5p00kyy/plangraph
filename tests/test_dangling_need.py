"""A task whose need names no task can never start.

`check` already calls it an error, but readiness dropped the bad edge, so
`next` listed it as ready, put it in wave 1, and the web page put it under
Yours to do. Readiness must hold it everywhere it is read: `analyse` (ready,
waves, effective status), the `next` surface (which says what held it and
why), the dispatch that sends work, and the web view.
"""
import pytest

from plangraph import dispatch, mcp_server as m
from plangraph import service
from plangraph.analysis import analyse
from plangraph.model import load_plan

P = "Projects/Dangling/Plan.md"

PLAN = """---
type: plan
project: Dangling
---
# Trial

## Lone task
size:: S
needs:: [[#Ghost task]]
accept:: run: true
"""

# The dangling need sits on a parent: it holds every leaf under it.
PARENT_PLAN = """---
type: plan
project: Dangling
---
# Trial

## Work
needs:: [[#Ghost task]]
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

# A real need on a dangling task: the follower waits on the held task.
FOLLOWER_PLAN = """---
type: plan
project: Dangling
---
# Trial

## Lone task
size:: S
needs:: [[#Ghost task]]
accept:: run: true

## Follower
size:: S
needs:: [[#Lone task]]
accept:: run: true
"""

CLEAN_PLAN = """---
type: plan
project: Dangling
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


def test_dangling_need_is_not_ready_and_not_in_any_wave(vault):
    an = _analysis(vault)
    assert an.ready == []
    assert an.waves == []
    assert an.eff_status["lone-task"] == "waiting"
    assert [c["code"] for c in an.checks if c["severity"] == "error"] == ["dangling-need"]
    assert an.cycles == []


def test_next_says_which_task_is_held_and_why(vault):
    _write(vault)
    out = m.plan_next(P)
    assert "Ready now (0):" in out
    assert "- nothing" in out
    assert "Lone task [lone-task]" not in out.split("Waves")[0]
    assert "Wave 1" not in out
    held = [ln for ln in out.splitlines() if "Held:" in ln]
    assert held == ["- Held: Lone task needs [[#Ghost task]], which matches no task."]


def test_dispatch_by_named_node_refuses_dangling_need(vault):
    _write(vault)
    cards = {c["node"]: c for c in dispatch.plan_cards(P, nodes=["lone-task"])["cards"]}
    assert cards["lone-task"]["skip"] and "Ghost task" in cards["lone-task"]["skip"]
    assert cards["lone-task"]["brief"] is None


def test_web_view_holds_the_task_waiting(vault):
    _write(vault)
    v = service.view(P, overlays=False)
    nodes = {n["id"]: n for n in v["nodes"]}
    assert nodes["lone-task"]["ready"] is False
    assert nodes["lone-task"]["eff"] == "waiting"
    assert v["waves"] == []
    assert any(c["code"] == "dangling-need" for c in nodes["lone-task"]["checks"])
    assert v["who_counts"]["you"]["ready"] == 0


def test_parent_dangling_need_holds_every_leaf_under_it(vault):
    an = _analysis(vault, PARENT_PLAN)
    assert an.ready == ["free"]
    assert [w["nodes"] for w in an.waves] == [["free"]]
    assert an.eff_status["design"] == "waiting"
    assert an.eff_status["build"] == "waiting"
    assert [c["code"] for c in an.checks if c["severity"] == "error"] == ["dangling-need"]


def test_task_needing_a_dangling_task_also_waits(vault):
    an = _analysis(vault, FOLLOWER_PLAN)
    assert an.ready == []
    assert an.waves == []
    assert an.blocked_by["follower"] == ["lone-task"]
    assert an.eff_status["follower"] == "waiting"


def test_fixing_the_line_makes_the_task_ready_again(vault):
    _write(vault)
    assert analyse(load_plan(vault, P)).ready == []
    _write(vault, PLAN.replace("needs:: [[#Ghost task]]\n", ""))
    an = analyse(load_plan(vault, P))
    assert an.ready == ["lone-task"]
    assert [w["nodes"] for w in an.waves] == [["lone-task"]]
    assert [c for c in an.checks if c["severity"] == "error"] == []


def test_clean_plan_with_a_real_need_is_unchanged(vault):
    an = _analysis(vault, CLEAN_PLAN)
    assert an.ready == ["design"]
    assert [w["nodes"] for w in an.waves] == [["design"], ["scaffold"]]
    assert an.blocked_by["scaffold"] == ["design"]
    assert an.eff_status["scaffold"] == "waiting"


def test_two_dangling_needs_on_one_task_hold_it_once(vault):
    body = PLAN.replace("needs:: [[#Ghost task]]", "needs:: [[#Ghost task]], [[#Other ghost]]")
    an = _analysis(vault, body)
    assert an.ready == []
    assert an.waves == []
    assert sorted(c["msg"] for c in an.checks if c["code"] == "dangling-need") == [
        "needs:: [[#Ghost task]] matches no task",
        "needs:: [[#Other ghost]] matches no task",
    ]
    _write(vault, body)
    out = m.plan_next(P)
    assert [ln for ln in out.splitlines() if "Held:" in ln] == [
        "- Held: Lone task needs [[#Ghost task]], which matches no task.",
        "- Held: Lone task needs [[#Other ghost]], which matches no task.",
    ]


def test_plain_name_that_names_no_task_is_held(vault):
    an = _analysis(vault, PLAN.replace("[[#Ghost task]]", "nope"))
    assert an.ready == []
    assert an.waves == []
    assert any(c["code"] == "dangling-need" and c["msg"] == "needs:: nope matches no task"
               for c in an.checks)


def test_three_leaves_under_a_dangling_parent_all_wait(vault):
    body = PARENT_PLAN.replace("### Build", "### Build2\nsize:: S\naccept:: run: true\n### Build")
    an = _analysis(vault, body)
    assert an.ready == ["free"]
    assert [w["nodes"] for w in an.waves] == [["free"]]
    assert {an.eff_status[x] for x in ("design", "build", "build2")} == {"waiting"}


def test_done_task_with_a_dangling_need_stays_done(vault):
    body = PLAN.replace("## Lone task\n", "## Lone task\nstatus:: done\n")
    an = _analysis(vault, body)
    assert an.eff_status["lone-task"] == "done"
    assert an.ready == []
    assert an.waves == []
    assert [c["code"] for c in an.checks if c["severity"] == "error"] == ["dangling-need"]


def test_many_free_tasks_stay_ready_beside_a_held_one(vault):
    parts = [PLAN]
    for name in ("Alpha", "Beta", "Gamma", "Delta", "Epsilon"):
        parts.append(f"\n## {name}\nsize:: S\naccept:: run: true\n")
    an = _analysis(vault, "".join(parts))
    assert an.ready == ["alpha", "beta", "gamma", "delta", "epsilon"]
    assert [w["nodes"] for w in an.waves] == [["alpha", "beta", "gamma", "delta"], ["epsilon"]]
    assert an.eff_status["lone-task"] == "waiting"
