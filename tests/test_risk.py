"""risk.score: golden ordering on a synthetic Graphify graph, noise rules, floors, no-graph path."""
import json
import subprocess

import pytest

PLAN = """---
type: plan
repo: {repo}
protected: src/locked.py, db/*.sql
---
# App
Goal.

## Hub change
id:: hubby
code:: src/core.py
size:: M
accept:: run: pytest tests/test_core.py

## Leaf change
id:: leafy
code:: src/leaf.py
size:: M
accept:: run: pytest tests/test_leaf.py

## Init only
id:: initonly
code:: src/__init__.py
size:: M
accept:: run: pytest -q

## Locked change
id:: locked
code:: src/locked.py
size:: S
accept:: run: pytest -q

## Prose only
id:: prose
code:: src/leaf.py
size:: S
accept:: it feels snappy

## Screen only
id:: screenonly
code:: src/leaf.py
size:: S
accept:: screen: no-bars @phone
accept:: screen: fills-viewport

## Pick
id:: pick
kind:: decision

## Brand new
id:: fresh
code:: src/brand_new.py
size:: S
accept:: run: pytest -q

## Lonely
id:: lonely
size:: S
accept:: run: pytest -q
"""


def git(repo, *a):
    return subprocess.run(["git", "-C", str(repo), *a], capture_output=True, text=True, check=True).stdout.strip()


def _graph():
    files = ["src/core.py", "src/leaf.py", "src/__init__.py", "src/locked.py", "src/a.py", "src/b.py", "src/c.py",
             "src/d.py", "src/e.py", "tests/test_leaf.py", "tests/test_core.py"]
    nodes = [{"id": f.replace("/", "_").replace(".", "_"), "label": f.split("/")[-1], "source_file": f,
              "file_type": "code", "source_location": "L1"} for f in files]
    nid = lambda f: f.replace("/", "_").replace(".", "_")  # noqa: E731
    edges = []

    def edge(s, t, rel="imports", conf="EXTRACTED"):
        edges.append({"source": nid(s), "target": nid(t), "relation": rel, "confidence": conf})

    for dep in ("a", "b", "c", "d", "e"):
        edge(f"src/{dep}.py", "src/core.py")                 # core.py is a hub: five dependents
    edge("src/a.py", "src/locked.py")
    edge("tests/test_leaf.py", "src/leaf.py")                # leaf is directly tested, nobody depends on it
    edge("tests/test_core.py", "src/core.py")
    for f in files:                                          # package import noise: __init__ is a hub artefact
        if f != "src/__init__.py":
            edge(f, "src/__init__.py")
    edges.append({"source": "src_a_py", "target": "numpy", "relation": "imports"})  # dangling stdlib edge
    return {"nodes": nodes, "edges": edges}


@pytest.fixture()
def env(tmp_path, monkeypatch):
    repo = tmp_path / "app"
    (repo / "src").mkdir(parents=True)
    (repo / "src" / "core.py").write_text("x = 1\n")
    git(repo, "init", "-q", "-b", "main")
    git(repo, "-c", "user.email=t@t", "-c", "user.name=t", "add", "-A")
    git(repo, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "init")
    vault = tmp_path / "vault"
    (vault / "P").mkdir(parents=True)
    (vault / "P" / "App.md").write_text(PLAN.format(repo=repo))
    from plangraph import overlays, service
    monkeypatch.setattr(service, "VAULT", vault)
    cache = tmp_path / "gcache"
    monkeypatch.setattr(overlays, "GRAPHIFY_CACHE", cache)

    def install_graph(graph=None, rev=None):
        out = cache / overlays.cache_key(str(repo)) / "graphify-out"
        out.mkdir(parents=True, exist_ok=True)
        (out / "graph.json").write_text(json.dumps(graph or _graph()))
        rev = rev or git(repo, "rev-parse", "HEAD")     # default: a fresh graph pinned to HEAD
        if rev != "none":
            (out / "plangraph-rev.json").write_text(json.dumps({"rev": rev, "dirty": False, "built": "x"}))
        overlays._load_graph.cache_clear()
        from plangraph import risk
        risk._weighted.cache_clear()
        return out

    return type("E", (), {"repo": repo, "install": staticmethod(install_graph), "svc": service})


def score(nid):
    from plangraph import risk
    return risk.score("P/App.md", nid)


def test_hub_scores_higher_than_leaf(env):
    env.install()
    hub, leaf = score("hubby"), score("leafy")
    assert hub["score"] > leaf["score"]
    assert hub["components"]["blast"] > leaf["components"]["blast"] == 0
    assert hub["components"]["hub"] > leaf["components"]["hub"]
    assert any("hub" in r for r in hub["reasons"])
    assert hub["calibrated"] is False and 0 <= hub["score"] <= 100


def test_shape_is_journal_friendly(env):
    env.install()
    r = score("hubby")
    json.dumps(r)
    assert set(r["components"]) == {"blast", "hub", "file_class", "test_gap", "novelty", "size", "upstream"}
    assert r["floors"] == [] and all(0 <= v <= 1 for v in r["components"].values())


def test_init_py_is_excluded_from_fan_in(env):
    env.install()
    from plangraph import risk
    wg = risk._weighted(str(next(env_graph(env))), 0)
    assert "src/__init__.py" not in wg.fanin
    # without the exclusion every file would carry an inbound edge from __init__-importing modules; leaf stays 0
    assert wg.fanin["src/leaf.py"] == 0
    r = score("initonly")
    assert r["components"]["blast"] == 0 and r["components"]["hub"] == 0


def env_graph(env):
    from plangraph import overlays
    yield overlays.graph_path(str(env.repo))


def test_soft_edges_weigh_less(env):
    g = _graph()
    g["edges"] = [e for e in g["edges"] if e["target"] != "src_core_py"]
    for dep, rel, conf in (("a", "calls", "EXTRACTED"), ("b", "references", "EXTRACTED"), ("c", "calls", "INFERRED")):
        g["edges"].append({"source": f"src_{dep}_py", "target": "src_core_py", "relation": rel, "confidence": conf})
    env.install(g)
    from plangraph import overlays, risk
    wg = risk._weighted(str(overlays.graph_path(str(env.repo))), 0)
    assert wg.fanin["src/core.py"] == pytest.approx(1.0 + 0.4 + 0.4)


def test_tests_are_not_dependents_but_prove_coverage(env):
    env.install()
    leaf = score("leafy")
    assert leaf["components"]["test_gap"] == 0                    # tests/test_leaf.py imports it
    assert "graph reachability, not coverage" in leaf["notes"]["test_gap"]
    g = _graph()
    g["edges"] = [e for e in g["edges"] if not e["source"].startswith("tests_")]
    env.install(g)
    assert score("leafy")["components"]["test_gap"] == 1.0         # no test edge at all


def test_protected_glob_is_a_t3_floor_and_wins(env):
    env.install()
    r = score("locked")
    assert {"tier": "T3"}.items() <= r["floors"][0].items() and "protected" in r["floors"][0]["why"]
    assert r["components"]["file_class"] == 1.0
    from plangraph import risk
    assert risk.floor_tier(r) == "T3"
    assert r["score"] < 55          # floors are independent of the number


def test_no_runnable_accept_is_t2_floor(env):
    env.install()
    r = score("prose")
    assert [f["tier"] for f in r["floors"]] == ["T2"] and "runnable accept" in r["floors"][0]["why"]


def test_screen_only_accept_is_a_machine_check_not_a_floor(env):
    """A card whose accepts are all `screen:` lines has a machine check (verify runs them): no owner floor."""
    env.install()
    r = score("screenonly")
    assert not any("runnable accept" in f["why"] for f in r["floors"]), r["floors"]


def test_decision_kind_is_t3_floor_and_not_double_counted(env):
    env.install()
    r = score("pick")
    assert [f["tier"] for f in r["floors"]] == ["T3"] and "decision" in r["floors"][0]["why"]


def test_new_file_raises_novelty(env):
    env.install()
    assert score("fresh")["components"]["novelty"] > score("leafy")["components"]["novelty"]
    assert score("fresh")["graph"]["new_files"] == ["src/brand_new.py"]


def test_no_anchor_node_says_so(env):
    env.install()
    r = score("lonely")
    assert any("no code::" in x for x in r["reasons"])
    assert r["components"]["novelty"] >= 0.5


def test_stale_graph_on_hub_floors_to_t2(env):
    env.install(rev="0" * 40)       # graph pinned to a rev that is not HEAD
    r = score("hubby")
    assert any(f["tier"] == "T2" and "stale" in f["why"] for f in r["floors"])
    assert r["graph"]["stale"] is True
    leaf = score("leafy")            # stale, but the leaf is not a hub
    assert not any("stale" in f["why"] for f in leaf["floors"])
    env.install(rev=git(env.repo, "rev-parse", "HEAD"))
    assert not any("stale" in f["why"] for f in score("hubby")["floors"])


def test_no_graph_path(env):
    r = score("hubby")               # nothing installed
    assert r["graph"]["available"] is False
    c, n = r["components"], r["notes"]
    assert c["blast"] == c["hub"] == c["test_gap"] == 0
    assert n["blast"] == n["hub"] == n["test_gap"] == "no code map"
    assert any("no code map" in x for x in r["reasons"])
    assert r["calibrated"] is False and isinstance(r["score"], int)
    # floors are graph independent
    assert score("locked")["floors"][0]["tier"] == "T3"


def test_group_node_takes_riskiest_leaf(env):
    env.install()
    from plangraph import risk
    assert risk.score("P/App.md", "locked")["score"] >= 0
    root = env.svc.load_plan(env.svc.VAULT, "P/App.md").root
    g = risk.score("P/App.md", root)
    assert g["leaf"] in {"hubby", "leafy", "initonly", "locked", "prose", "pick", "fresh", "lonely"}
    assert {f["tier"] for f in g["floors"]} >= {"T2", "T3"}


def test_unknown_node_and_journal_roundtrip(env):
    env.install()
    from plangraph import journal, risk
    with pytest.raises(KeyError):
        risk.score("P/App.md", "nope")
    r = score("hubby")
    e = journal.risk_scored("P/App.md", "hubby", r)
    assert e["kind"] == "risk.scored" and e["score"] == r["score"] and e["calibrated"] is False


def test_protected_globs_matching():
    from plangraph.risk import protected_hits
    assert protected_hits(["plangraph/ops.py"], ["plangraph/ops.py", "plangraph/api.py"]) == ["plangraph/ops.py"]
    assert protected_hits(["plangraph/ops.py"], ["plangraph"]) == ["plangraph"]          # directory anchor containing it
    assert protected_hits(["db/*.sql"], ["db/001.sql", "src/x.py"]) == ["db/001.sql"]
    assert protected_hits(["*.lock"], ["a/b/uv.lock"]) == ["a/b/uv.lock"]                # bare glob matches basename
    assert protected_hits(["web/**"], ["web/src/App.tsx"]) == ["web/src/App.tsx"]
    assert protected_hits([], ["x"]) == []
