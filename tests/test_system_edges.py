"""Component edges and coverage from the code map (Phase 3, the system layer):
`system.edges(sys, graph)` derives the map's cross-component edges from a Graphify graph —
`imports`/`calls` whose endpoints fall in different components, weighted, with a few
example file pairs — and `system.coverage(sys, files)` says which of the repo's files the
map claims. Both are computed on each call, never stored; a stale or missing graph is a
`reason` in the result, never an exception. Tests run over a small fixture graph and a
scratch git repo with a faked Graphify cache — never a live cache.
"""
import json
import os
import subprocess
from pathlib import Path

from plangraph import overlays, system

# Five files across four components (the map claims plangraph/*.py individually),
# plus an unclaimed docs file. The graph mixes the interesting cases:
#   a1->m1, a1->m2  analysis -> engine (two edges, one file pair)
#   s1->a1          service  -> analysis
#   m1->s1          engine   -> service
#   m2->m1          inside model.py: must never be reported
#   s1->o1          relation `uses`: not imports/calls, skipped
#   d1->m1          docs/notes.md claims no component: skipped
GRAPH = {
    "nodes": [
        {"id": "m1", "label": "Plan", "source_file": "plangraph/model.py"},
        {"id": "m2", "label": "load_plan()", "source_file": "plangraph/model.py"},
        {"id": "a1", "label": "analyse()", "source_file": "plangraph/analysis.py"},
        {"id": "s1", "label": "view()", "source_file": "plangraph/service.py"},
        {"id": "o1", "label": "apply()", "source_file": "plangraph/ops.py"},
        {"id": "d1", "label": "note", "source_file": "docs/notes.md"},
    ],
    "edges": [
        {"source": "a1", "target": "m1", "relation": "imports"},
        {"source": "a1", "target": "m2", "relation": "imports"},
        {"source": "s1", "target": "a1", "relation": "calls"},
        {"source": "m2", "target": "m1", "relation": "calls"},
        {"source": "s1", "target": "o1", "relation": "uses"},
        {"source": "m1", "target": "s1", "relation": "imports"},
        {"source": "d1", "target": "m1", "relation": "imports"},
    ],
}

EXPECTED = [
    ("analysis", "engine", "imports", 2),
    ("service", "analysis", "calls", 1),
    ("engine", "service", "imports", 1),
]


def _sys(repo=""):
    return system.System(path="System.md", repo=repo, components=[
        system.Component(id="engine", title="Engine", code=["plangraph/model.py"]),
        system.Component(id="analysis", title="Analysis", code=["plangraph/analysis.py"]),
        system.Component(id="service", title="Service", code=["plangraph/service.py"]),
        system.Component(id="ops", title="Ops", code=["plangraph/ops.py"]),
    ])


def make_repo(tmp_path, files, name="repo"):
    """A scratch git repo with one commit of `files`; returns (str path, git helper)."""
    repo = tmp_path / name
    repo.mkdir()
    env = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t",
           "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"}

    def g(*a):
        subprocess.run(["git", "-C", str(repo), *a], check=True, capture_output=True,
                       text=True, env=env)

    g("init", "-q")
    for f in files:
        p = repo / f
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("x")
    g("add", "-A")
    g("commit", "-q", "-m", "init")
    return str(repo), g


def head_of(repo):
    r = subprocess.run(["git", "-C", repo, "rev-parse", "HEAD"], check=True,
                       capture_output=True, text=True)
    return r.stdout.strip()


def seed_cache(tmp_path, repo, graph, monkeypatch, rev=None, name="cache"):
    """A fake Graphify cache for `repo` holding `graph`; `rev` pins the rev sidecar."""
    cache = tmp_path / name
    monkeypatch.setattr(overlays, "GRAPHIFY_CACHE", cache)
    out = cache / overlays.cache_key(repo) / "graphify-out"
    out.mkdir(parents=True)
    (out / "graph.json").write_text(json.dumps(graph))
    if rev is not None:
        (out / "plangraph-rev.json").write_text(json.dumps(
            {"rev": rev, "dirty": False, "built": "2026-11-15T00:00:00+1000"}))
    return out / "graph.json"


# -------------------------------------------------------------------- edges() -----------------

def test_cross_component_edges_with_weight_and_examples():
    r = system.edges(_sys(), GRAPH)
    assert r["reason"] is None
    assert [(e["from"], e["to"], e["kind"], e["weight"]) for e in r["edges"]] == EXPECTED
    for e in r["edges"]:
        assert set(e) == {"from", "to", "kind", "weight", "examples"}
        assert e["from"] != e["to"]
    by = {(e["from"], e["to"], e["kind"]): e for e in r["edges"]}
    # two graph edges, one file pair: weight 2, one example
    assert by[("analysis", "engine", "imports")]["weight"] == 2
    assert by[("analysis", "engine", "imports")]["examples"] == \
        [["plangraph/analysis.py", "plangraph/model.py"]]
    assert by[("service", "analysis", "calls")]["examples"] == \
        [["plangraph/service.py", "plangraph/analysis.py"]]
    assert by[("engine", "service", "imports")]["examples"] == \
        [["plangraph/model.py", "plangraph/service.py"]]
    # the inside-component and unclaimed-docs edges appear in no example
    for e in r["edges"]:
        for f, t in e["examples"]:
            assert "docs/notes.md" not in (f, t)


def test_edges_inside_one_component_are_not_reported():
    g = {"nodes": [
        {"id": "m1", "label": "Plan", "source_file": "plangraph/model.py"},
        {"id": "m2", "label": "load_plan()", "source_file": "plangraph/model.py"},
    ], "edges": [
        {"source": "m1", "target": "m2", "relation": "imports"},
        {"source": "m2", "target": "m1", "relation": "calls"},
    ]}
    assert system.edges(_sys(), g) == {"edges": [], "reason": None}


def test_endpoint_claimed_by_no_component_is_not_reported():
    g = {"nodes": [
        {"id": "d", "label": "note", "source_file": "docs/notes.md"},
        {"id": "m", "label": "Plan", "source_file": "plangraph/model.py"},
    ], "edges": [{"source": "d", "target": "m", "relation": "imports"}]}
    assert system.edges(_sys(), g) == {"edges": [], "reason": None}


def test_only_imports_and_calls_count_as_component_edges():
    g = {"nodes": [
        {"id": "a", "label": "analyse()", "source_file": "plangraph/analysis.py"},
        {"id": "m", "label": "Plan", "source_file": "plangraph/model.py"},
    ], "edges": [
        {"source": "a", "target": "m", "relation": "imports_from"},
        {"source": "a", "target": "m", "relation": "uses"},
        {"source": "a", "target": "m", "relation": "inherits"},
    ]}
    assert system.edges(_sys(), g) == {"edges": [], "reason": None}


def test_overlapping_globs_emit_each_different_component_pair():
    g = {"nodes": [
        {"id": "x", "label": "api()", "source_file": "src/api.py"},
        {"id": "y", "label": "main()", "source_file": "a.py"},
    ], "edges": [{"source": "x", "target": "y", "relation": "calls"}]}
    s = system.System(path="m.md", components=[
        system.Component(id="wide", title="Wide", code=["src/*.py"]),
        system.Component(id="api", title="Api", code=["src/api.py"]),
        system.Component(id="app", title="App", code=["a.py"])])
    r = system.edges(s, g)
    assert r["reason"] is None
    # src/api.py falls in both wide and api; each pairs with app. No wide<->api edge:
    # the only edge runs from api.py, and wide==api is the same pair of claims, not two components.
    assert [(e["from"], e["to"], e["weight"]) for e in r["edges"]] == \
        [("api", "app", 1), ("wide", "app", 1)]


def test_examples_are_capped_but_weight_is_full():
    nodes, edges = [], []
    for i in range(6):
        nodes += [{"id": f"a{i}", "label": f"fa{i}()", "source_file": f"src/a{i}.py"},
                  {"id": f"m{i}", "label": f"fm{i}()", "source_file": f"lib/m{i}.py"}]
        edges.append({"source": f"a{i}", "target": f"m{i}", "relation": "imports"})
    s = system.System(path="m.md", components=[
        system.Component(id="app", title="App", code=["src/"]),
        system.Component(id="lib", title="Lib", code=["lib/"])])
    r = system.edges(s, {"nodes": nodes, "edges": edges})
    assert r["reason"] is None and len(r["edges"]) == 1
    e = r["edges"][0]
    assert (e["from"], e["to"], e["kind"], e["weight"]) == ("app", "lib", "imports", 6)
    assert e["examples"] == [["src/a0.py", "lib/m0.py"], ["src/a1.py", "lib/m1.py"],
                             ["src/a2.py", "lib/m2.py"]]


def test_graph_may_be_a_path_to_graph_json(tmp_path):
    p = tmp_path / "graph.json"
    p.write_text(json.dumps(GRAPH))
    r = system.edges(_sys(), p)
    assert r["reason"] is None
    assert r["edges"] == system.edges(_sys(), GRAPH)["edges"]


def test_missing_graph_returns_empty_with_reason():
    assert system.edges(_sys(), None) == {"edges": [], "reason": "no graph"}


def test_missing_graph_path_returns_empty_with_reason(tmp_path):
    r = system.edges(_sys(), tmp_path / "no" / "graph.json")
    assert r == {"edges": [], "reason": "no graph"}


def test_unreadable_graph_returns_empty_with_reason(tmp_path):
    p = tmp_path / "graph.json"
    p.write_text("not json {")
    assert system.edges(_sys(), p) == {"edges": [], "reason": "graph unreadable"}


def test_graph_that_is_not_a_dict_returns_empty_with_reason():
    assert system.edges(_sys(), ["nodes"]) == {"edges": [], "reason": "graph unreadable"}
    # a dict that is not a graph is still not an exception
    assert system.edges(_sys(), {"nodes": "x", "edges": None}) == {"edges": [], "reason": None}


def test_malformed_graph_entries_are_skipped_not_raised():
    # Graphify does not produce these, but edges() promises never an exception:
    # a non-string node id (unhashable in the node map), a non-string edge endpoint
    # (unhashable in a lookup), and a non-string source_file (claims no component)
    g = {"nodes": [
        {"id": ["a"], "label": "x", "source_file": "plangraph/analysis.py"},
        {"id": "m1", "label": "Plan", "source_file": "plangraph/model.py"},
    ], "edges": [
        {"source": ["a1"], "target": "m1", "relation": "imports"},
        {"source": "a1", "target": "m1", "relation": "imports"},  # a1 is not a node
    ]}
    assert system.edges(_sys(), g) == {"edges": [], "reason": None}
    g2 = {"nodes": [
        {"id": "m1", "label": "Plan", "source_file": "plangraph/model.py"},
        {"id": "a1", "label": "x", "source_file": ["plangraph/analysis.py"]},
    ], "edges": [{"source": "a1", "target": "m1", "relation": "imports"}]}
    assert system.edges(_sys(), g2) == {"edges": [], "reason": None}
    # malformed entries mixed with a valid pair: the valid pair still reports,
    # the rest is quietly dropped
    g3 = {"nodes": [
        {"id": "m1", "label": "Plan", "source_file": "plangraph/model.py"},
        {"id": "a1", "label": "analyse()", "source_file": "plangraph/analysis.py"},
        {"id": ["junk"], "label": "x", "source_file": ["plangraph/ops.py"]},
    ], "edges": [
        {"source": "a1", "target": "m1", "relation": "imports"},
        {"source": ["junk"], "target": "m1", "relation": "calls"},
    ]}
    r = system.edges(_sys(), g3)
    assert r["reason"] is None
    assert [(e["from"], e["to"], e["kind"], e["weight"]) for e in r["edges"]] == \
        [("analysis", "engine", "imports", 1)]


# ---------------------------------------------------- the cached-graph path (stale/missing) ----

def test_repo_without_cache_returns_empty_with_reason(tmp_path, monkeypatch):
    repo, _ = make_repo(tmp_path, ["plangraph/model.py"])
    monkeypatch.setattr(overlays, "GRAPHIFY_CACHE", tmp_path / "no-cache")
    r = system.edges(_sys(repo), None)
    assert r["edges"] == []
    assert r["reason"].startswith("no graph")


def test_stale_graph_returns_empty_with_reason(tmp_path, monkeypatch):
    repo, g = make_repo(tmp_path, ["plangraph/model.py"])
    seed_cache(tmp_path, repo, GRAPH, monkeypatch, rev=head_of(repo))
    (Path(repo) / "plangraph/analysis.py").write_text("x")
    g("add", "plangraph/analysis.py")
    g("commit", "-q", "-m", "move on")
    r = system.edges(_sys(repo), None)
    assert r == {"edges": [], "reason": "graph stale"}
    # even an explicitly passed graph is refused: the map describes the repo's cache,
    # and that cache no longer matches HEAD
    assert system.edges(_sys(repo), GRAPH)["reason"] == "graph stale"


def test_graph_none_loads_the_fresh_cached_graph(tmp_path, monkeypatch):
    repo, _ = make_repo(tmp_path, ["plangraph/model.py"])
    # the rev sidecar pins the graph to HEAD (what refresh_graph does): fresh
    seed_cache(tmp_path, repo, GRAPH, monkeypatch, rev=head_of(repo))
    r = system.edges(_sys(repo), None)
    assert r["reason"] is None
    assert [(e["from"], e["to"], e["kind"], e["weight"]) for e in r["edges"]] == EXPECTED


def test_corrupt_cached_graph_returns_empty_with_reason(tmp_path, monkeypatch):
    # a truncated or corrupt graph.json in the repo's cache is the broken-map case:
    # a reason in the result, never an exception
    repo, _ = make_repo(tmp_path, ["plangraph/model.py"])
    cache = tmp_path / "corrupt-cache"
    monkeypatch.setattr(overlays, "GRAPHIFY_CACHE", cache)
    out = cache / overlays.cache_key(repo) / "graphify-out"
    out.mkdir(parents=True)
    (out / "graph.json").write_text("not json {")
    # graph=None: the auto-load path reads the corrupt file
    assert system.edges(_sys(repo), None) == {"edges": [], "reason": "graph unreadable"}
    # and an explicitly passed graph is refused too: the map describes the repo's
    # cache, and that cache is unreadable (same rule as the stale case)
    assert system.edges(_sys(repo), GRAPH) == {"edges": [], "reason": "graph unreadable"}


# --------------------------------------------------------------- coverage() -------------------

def test_coverage_lists_claimed_and_unclaimed():
    r = system.coverage(_sys(), ["plangraph/model.py", "plangraph/ops.py",
                                 "docs/notes.md", "README.md"])
    assert r == {"claimed": ["plangraph/model.py", "plangraph/ops.py"],
                 "unclaimed": ["docs/notes.md", "README.md"]}


def test_coverage_empty_and_overlapping_claims():
    assert system.coverage(_sys(), []) == {"claimed": [], "unclaimed": []}
    s = system.System(path="m.md", components=[
        system.Component(id="wide", title="W", code=["src/*.py"]),
        system.Component(id="api", title="A", code=["src/api.py"])])
    # src/api.py is claimed by two components: once, in claimed
    assert system.coverage(s, ["src/api.py", "docs/n.md"]) == \
        {"claimed": ["src/api.py"], "unclaimed": ["docs/n.md"]}
