"""export_canvas must place top-level phases the way the web map does: one column per analysis wave
(web/src/layout.ts orders columns by wave index), a phase with no open leaves (all done/blocked) in
column 0 before wave 1 left of its dependents, columns ranked so wave-index gaps leave no empty
columns, and a top-level phase with no needs-edge to or from any other top-level phase sits in the
'Not linked to other work' lane under the graph, not in a wave column."""
import json
from pathlib import Path

import pytest

from plangraph import service

PLAN = "Projects/Layout/Plan.md"

# Seven top-level phases. A..F form one needs-chain star (B..F each need A); U links to nothing.
# The analysis puts a, u in wave 1; b, c, d, e in wave 2 (f is deferred by the 4-wide parallel cap);
# f in wave 3. Dependency depth (the old canvas layout) says A and U sit in column 0 and B..F all
# sit in column 1 -- so under the old layout, F (wave 3) and B (wave 2) share one column.
PLAN_TEXT = """---
type: plan
project: Layout
---
# Layout
Fixture plan for the canvas layout.

## A

## B
needs:: a

## C
needs:: a

## D
needs:: a

## E
needs:: a

## F
needs:: a

## U
"""

# Foundation is finished, Build needs it, Ship needs Build; Loose links to nothing. Foundation has
# no open leaves, so it appears in no analysis wave at all: the old last-wave fallback put it in the
# far-right column, to the right of the work that depends on it.
DONE_PLAN = "Projects/Done/Plan.md"
DONE_PLAN_TEXT = """---
type: plan
project: Done
---
# Done layout
Fixture plan for finished phases.

## Foundation
status:: done

## Build
needs:: foundation

## Ship
needs:: build

## Loose
"""

# Wave 1 holds a, wave 2 b1, wave 3 b2 (inside B, after b1), wave 4 c. B's earliest leaf is wave 2
# and C's is wave 4, so wave 3 holds no phase's first leaf: the raw wave indices leave an empty
# column between B and C until the columns are ranked.
GAPS_PLAN = "Projects/Gaps/Plan.md"
GAPS_PLAN_TEXT = """---
type: plan
project: Gaps
---
# Gaps
Fixture plan with a missing wave key.

## A

## B
needs:: a

### b1

### b2
needs:: b1

## C
needs:: b
"""


@pytest.fixture()
def svc(tmp_path, monkeypatch):
    d = tmp_path / "vault"
    for plan, text in ((PLAN, PLAN_TEXT), (DONE_PLAN, DONE_PLAN_TEXT), (GAPS_PLAN, GAPS_PLAN_TEXT)):
        (d / plan).parent.mkdir(parents=True, exist_ok=True)
        (d / plan).write_text(text)
    monkeypatch.setattr(service, "VAULT", d)
    return service


def _canvas(svc, plan=PLAN):
    svc.export_canvas(plan)
    c = json.loads((svc.VAULT / (plan[:-3] + ".canvas")).read_text())
    return c, {n["id"]: n for n in c["nodes"]}


def _waves(v):
    return {x: w["index"] for w in v["waves"] for x in w["nodes"]}


def test_fixture_waves_differ_from_depth(svc):
    wave = _waves(svc.view(PLAN))
    assert wave == {"a": 1, "u": 1, "b": 2, "c": 2, "d": 2, "e": 2, "f": 3}


def test_canvas_columns_follow_waves_not_depth(svc):
    wave = _waves(svc.view(PLAN))
    _, by = _canvas(svc)
    tops = sorted(wave, key=lambda t: (wave[t], t))
    # x must be strictly monotone in wave index: every phase sits left of any phase in a later wave
    for p in tops:
        for q in tops:
            if wave[p] < wave[q]:
                assert by[p]["x"] < by[q]["x"], (p, q, by[p]["x"], by[q]["x"])
    # one column per wave index: wave 1, wave 2 and wave 3 each get their own x
    assert by["a"]["x"] < by["b"]["x"] < by["f"]["x"]
    assert by["b"]["x"] == by["c"]["x"] == by["d"]["x"] == by["e"]["x"]


def test_unlinked_phase_sits_in_the_lane(svc):
    v = svc.view(PLAN)
    wave = _waves(v)
    # U has no needs-edge to or from any other top-level phase, yet nothing depends on it either:
    # the analysis still puts it in wave 1. The naive 'column = wave index' fix would seat it in the
    # first wave column; the web moves it to the lane instead.
    assert wave["u"] == 1
    _, by = _canvas(svc)
    graph_bottom = max(by[t]["y"] + by[t]["height"] for t in "abcdef")
    assert by["u"]["y"] >= graph_bottom  # below the whole graph: the lane row
    assert by["u"]["x"] == by["a"]["x"]  # on the graph's first column, like the UI lane
    assert any("Not linked to other work" in (n.get("text") or "") for n in by.values())
    # A is also wave 1 but has a needs-edge (B..F build on it): it stays in a wave column
    assert by["a"]["y"] < graph_bottom


def test_legend_source_and_edges_kept(svc):
    c, by = _canvas(svc)
    assert by["pg-legend"]["text"].startswith("**Layout**")
    assert by["pg-source"]["file"] == PLAN
    assert c["edges"] and {"fromNode", "toNode"} <= set(c["edges"][0])
    assert {e["fromNode"] for e in c["edges"]} == {"a"}
    assert {e["toNode"] for e in c["edges"]} == {"b", "c", "d", "e", "f"}


def test_done_phase_sits_left_of_its_dependents(svc):
    wave = _waves(svc.view(DONE_PLAN))
    # Foundation is finished: it has no open leaves, so it appears in no wave at all
    assert wave == {"build": 1, "loose": 1, "ship": 2}
    assert "foundation" not in wave
    _, by = _canvas(svc, DONE_PLAN)
    # left of the phase that needs it, and of everything else in the graph
    assert by["foundation"]["x"] < by["build"]["x"] < by["ship"]["x"]
    # and not in the last column: that one belongs to Ship
    last_x = max(n["x"] for n in by.values() if not n["id"].startswith("pg-"))
    assert by["foundation"]["x"] != last_x
    # the grid is compact: foundation, build and ship occupy three adjacent columns
    step = by["build"]["x"] - by["foundation"]["x"]
    assert step > 0
    assert by["ship"]["x"] - by["build"]["x"] == step
    # Loose is unlinked: it sits in the lane row below the graph, on the first column
    graph_bottom = max(by[t]["y"] + by[t]["height"] for t in ("foundation", "build", "ship"))
    assert by["loose"]["y"] >= graph_bottom
    assert by["loose"]["x"] == by["foundation"]["x"]


def test_columns_are_compact_across_missing_waves(svc):
    wave = _waves(svc.view(GAPS_PLAN))
    assert wave == {"a": 1, "b1": 2, "b2": 3, "c": 4}
    # B's earliest leaf is wave 2, C's is wave 4: wave 3 holds no phase's first leaf
    _, by = _canvas(svc, GAPS_PLAN)
    step = by["b1"]["x"] - by["a"]["x"]
    assert step > 0
    # C sits in the column right next to B's (wave 2), not two columns over with an empty
    # wave-3 column between them; A (wave 1) is one column to the left of B
    assert by["b1"]["x"] == by["a"]["x"] + step
    assert by["c"]["x"] - by["b1"]["x"] == step
