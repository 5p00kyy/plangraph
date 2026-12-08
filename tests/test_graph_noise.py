"""Code-map noise rules: overlays.CodeGraph drops __init__/manifest/generated noise.

`__init__.py` and manifest file nodes (package.json, lock files) are
referenced by nearly every file in a project, so their edges are map noise —
plangraph/__init__.py showed up as a neighbour of nearly every task, and a task that
anchored web/package.json would soft-clash with every web task. CodeGraph now drops
package `__init__`s, manifest/lock files and generated bundles (web_dist, *.min.js /
*.min.css) from `files`, `neighbours` and the hub fan-in, and down-weights
references / indirect_call / INFERRED edges to 0.4 in `edge_w` — the same rules
risk._Weighted applies when scoring. A noise path still resolves as an anchor (the file
is in the graph), so anchors on one are not reported unresolved; it just contributes no
neighbours, no hub fan-in and no impact layers.
"""
import json
from pathlib import Path

from plangraph.overlays import SOFT_EDGE, CodeGraph, is_noise_path

NOISE = {
    "pkg/__init__.py",
    "web/package.json",
    "plangraph/web_dist/assets/app.js",
    "plangraph/web_dist/assets/vendor.min.js",
}
REAL = {
    "a.py", "b.py", "c.py",
    "pkg/mod.py",
    "web/src/X.tsx", "web/app.js",
}
FILES = NOISE | REAL


def _edge(rel: str, s: str, t: str, **kw) -> dict:
    d = {"relation": rel, "source": s, "target": t}
    d.update(kw)
    return d


# Raw graph: the noise nodes are connected exactly the way an audit found them in the
# plangraph repo — a fan of inbound edges makes each of them look like a hub.
EDGES = [
    _edge("calls", "a.py", "b.py"),                                # real hard edge (must stay)
    _edge("imports", "a.py", "pkg/__init__.py"),                   # noise case: dropped
    _edge("imports", "pkg/mod.py", "pkg/__init__.py"),             # would make __init__ a hub
    _edge("imports", "pkg/__init__.py", "pkg/mod.py"),             # noise source side: dropped
    _edge("references", "web/src/X.tsx", "web/package.json"),      # noise case: dropped
    _edge("references", "web/app.js", "web/package.json"),         # second fan-in to package.json
    _edge("references", "web/src/X.tsx", "web/app.js"),            # real soft edge (kept, 0.4)
    _edge("imports", "plangraph/web_dist/assets/app.js", "web/src/X.tsx"),        # generated source
    _edge("references", "plangraph/web_dist/assets/vendor.min.js", "web/app.js"), # min source
    _edge("indirect_call", "a.py", "c.py"),                        # real soft edge (kept, 0.4)
    _edge("imports", "c.py", "b.py"),                              # real hard edge
    _edge("references", "b.py", "c.py", confidence="INFERRED"),    # INFERRED counts as soft
]


def make_graph(tmp_path: Path) -> CodeGraph:
    nodes = [{"id": f, "label": f.split("/")[-1], "source_file": f} for f in FILES]
    p = tmp_path / "graph.json"
    p.write_text(json.dumps({"nodes": nodes, "edges": EDGES}))
    return CodeGraph(p)


def test_noise_files_dropped_from_graph(tmp_path):
    g = make_graph(tmp_path)
    assert g.noise == NOISE
    for f in NOISE:
        assert f not in g.files
    assert REAL <= g.files


def test_init_and_manifest_edges_never_surface_as_neighbours(tmp_path):
    """The adversarial case: the raw graph carries edges a.py -> pkg/__init__.py
    and web/src/X.tsx -> web/package.json, but neither target may appear in neighbours;
    the real a.py -> b.py call still does."""
    g = make_graph(tmp_path)
    n = g.neighbours(["a.py"])
    assert "pkg/__init__.py" not in n
    assert "web/package.json" not in n
    assert "b.py" in n                      # real call still shows
    assert n == {"b.py", "c.py"}            # c.py via the soft indirect_call (down-weighted, kept)
    w = g.neighbours(["web/src/X.tsx"])
    assert "web/package.json" not in w
    assert "plangraph/web_dist/assets/app.js" not in w
    assert w == {"web/app.js"}


def test_noise_files_cannot_be_hubs(tmp_path):
    """Each noise node had two raw inbound edges (hub-shaped fan-in); the cleaned graph
    gives them zero fan-in and no edges at all, so they cannot rank as hubs."""
    g = make_graph(tmp_path)
    for f in ("pkg/__init__.py", "web/package.json"):
        assert not g.inn.get(f)
        assert not g.out.get(f)


def test_generated_and_minified_bundles_excluded(tmp_path):
    g = make_graph(tmp_path)
    # Directory anchor pointing at a generated tree resolves — the bundles are in the
    # graph, so it must not be reported "not in the code graph" — but the bundles rank nowhere.
    assert g.expand(["plangraph/web_dist"]) == {
        "plangraph/web_dist/assets/app.js", "plangraph/web_dist/assets/vendor.min.js"}
    assert g.neighbours(["plangraph/web_dist"]) == set()
    # The min bundle's edge to web/app.js is dropped too.
    assert "plangraph/web_dist/assets/vendor.min.js" not in g.neighbours(["web/app.js"])
    assert g.neighbours(["web/app.js"]) == {"web/src/X.tsx"}
    # An anchor on a manifest file itself resolves, with no neighbours.
    assert g.expand(["web/package.json"]) == {"web/package.json"}
    assert g.neighbours(["web/package.json"]) == set()


def test_real_edges_between_real_files_untouched(tmp_path):
    g = make_graph(tmp_path)
    # pkg/mod.py's only edges were to its __init__ — both dropped, so it stands alone.
    assert g.neighbours(["pkg/mod.py"]) == set()
    # b.py: inn = {a.py (call), c.py (import)}, out = {c.py (INFERRED ref)} — all kept.
    assert g.neighbours(["b.py"]) == {"a.py", "c.py"}
    # expand() over a real package dir keeps the real file and resolves the init as noise.
    assert g.expand(["pkg"]) == {"pkg/mod.py", "pkg/__init__.py"}


def test_soft_edges_down_weighted_as_risk_does(tmp_path):
    g = make_graph(tmp_path)
    assert g.edge_weight("a.py", "b.py") == 1.0          # calls
    assert g.edge_weight("c.py", "b.py") == 1.0          # imports
    assert g.edge_weight("a.py", "c.py") == SOFT_EDGE    # indirect_call
    assert g.edge_weight("b.py", "c.py") == SOFT_EDGE    # INFERRED confidence
    assert g.edge_weight("web/src/X.tsx", "web/app.js") == SOFT_EDGE  # references
    # A dropped noise edge is absent, not merely soft.
    assert g.edge_weight("a.py", "pkg/__init__.py") == 0.0
    assert g.edge_weight("web/src/X.tsx", "web/package.json") == 0.0
    # No edge at all.
    assert g.edge_weight("a.py", "a.py") == 0.0


def test_impact_never_walks_noise(tmp_path):
    g = make_graph(tmp_path)
    r = g.impact(["b.py"], depth=2)
    for layer in r["dependents"]:
        for f in layer:
            assert f in REAL
    assert set(r["uses"]) <= REAL


def test_noise_anchors_resolve_and_never_flag_unresolved(tmp_path):
    """Round 1 review: an anchor on a noise path is in the graph, so it must not be
    reported unresolved (service brief notes and the Gaps report read this) — while
    still contributing nothing to neighbours, impact files or layers."""
    g = make_graph(tmp_path)
    r = g.impact(["web/app.js", "plangraph/web_dist"])
    assert r["unresolved"] == []
    assert set(r["files"]) <= REAL
    for layer in r["dependents"]:
        assert set(layer) <= REAL
    assert set(r["uses"]) <= REAL
    r2 = g.impact(["pkg/__init__.py"])
    assert r2["unresolved"] == []
    assert r2["files"] == []
    assert r2["dependents"] == []
    assert r2["uses"] == []
    assert r2["symbols"] == {}
    assert "pkg/__init__.py" not in g.neighbours(["a.py"])
    assert "web/package.json" not in g.neighbours(["web/src/X.tsx"])
    # A genuinely absent anchor is still unresolved — the fix is not a blanket resolve.
    assert g.impact(["no/such/file.py"])["unresolved"] == ["no/such/file.py"]


def test_predicates_match_the_audited_shapes():
    # Typical examples, plus the shapes risk.py / gaps.py already treat as noise.
    assert is_noise_path("plangraph/__init__.py")
    assert is_noise_path("web/package.json")
    assert is_noise_path("plangraph/web_dist/assets/app.js")
    assert is_noise_path("dist/bundle.min.js")
    assert not is_noise_path("package-info.json")        # not a manifest name
    assert not is_noise_path("src/web_dist.py")          # a real file that only looks generated
    assert not is_noise_path("web/app.js")
    assert not is_noise_path("plangraph/ops.py")
    # Windows-style and ./-prefixed forms hit the same rules (risk._norm parity).
    assert is_noise_path("./pkg\\__init__.py")
    assert is_noise_path("web\\package.json")
