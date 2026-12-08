"""A broken code map says so instead of hiding or crashing.

Bare `except Exception` in analysis.py/risk.py turned a code-map read
failure into "no clashes"/"no failures", and a corrupt graph.json crashed its callers
with a raw JSONDecodeError. Now: map reads are caught narrowly (I/O and parse failures
only — a programming bug still surfaces), `analyse` records a `graph-error` info check
with the exception text, and `risk.score` records a `graph_error` note and reads the map
as unavailable. Adversarial: a truncated graph.json lets `analyse` return with a
`graph-error` check rather than raising or silently reporting zero clashes.
"""
import json
import subprocess
from pathlib import Path

import pytest

from plangraph import overlays as ov
from plangraph.analysis import analyse
from plangraph.model import load_plan


def write_plan(tmp_path):
    (tmp_path / "P").mkdir(exist_ok=True)
    (tmp_path / "P" / "a.md").write_text(
        "---\ntype: plan\n---\n# P\n\n"
        "## A\nid:: a\ncode:: src/a.py\n\n"
        "## B\nid:: b\ncode:: src/b.py\n")
    return load_plan(tmp_path, "P/a.md")


def write_graph(tmp_path) -> Path:
    """A minimal map where src/a.py depends on src/b.py — the two leaves clash if the
    map is readable."""
    g = {
        "nodes": [
            {"id": "src_a_py", "label": "a.py", "source_file": "src/a.py",
             "file_type": "code", "source_location": "L1"},
            {"id": "src_b_py", "label": "b.py", "source_file": "src/b.py",
             "file_type": "code", "source_location": "L1"},
        ],
        "edges": [{"source": "src_a_py", "target": "src_b_py", "relation": "imports",
                   "confidence": "EXTRACTED"}],
    }
    p = tmp_path / "graph.json"
    p.write_text(json.dumps(g))
    return p


def neighbours(gpath: Path):
    """What service.view wires: read the cached map and take 1-hop neighbourhoods."""
    def call(anchors):
        return ov.CodeGraph(gpath).neighbours(anchors)
    return call


# ---------------- analysis: the graph-error check ----------------------------

def test_healthy_graph_clashes_and_reports_no_error(tmp_path):
    plan, g = write_plan(tmp_path), write_graph(tmp_path)
    an = analyse(plan, code_neighbours=neighbours(g))
    soft = [c for c in an.conflicts if c["kind"] == "soft"]
    assert len(soft) == 1 and soft[0]["files"] == ["src/a.py", "src/b.py"]
    assert not any(c["code"] == "graph-error" for c in an.checks)


def test_truncated_graph_returns_a_graph_error_check(tmp_path):
    plan, g = write_plan(tmp_path), write_graph(tmp_path)
    g.write_text(g.read_text()[: len(g.read_text()) // 2])   # truncated: JSONDecodeError
    an = analyse(plan, code_neighbours=neighbours(g))        # must not raise
    errs = [c for c in an.checks if c["code"] == "graph-error"]
    assert len(errs) == 1
    assert errs[0]["severity"] == "info" and errs[0]["node"] is None
    assert "JSONDecodeError" in errs[0]["msg"]
    # the graph is unavailable: no soft clash is claimed, and the check says why
    assert not any(c["kind"] == "soft" for c in an.conflicts)


def test_analysis_catches_only_map_read_failures(tmp_path):
    plan, g = write_plan(tmp_path), write_graph(tmp_path)
    def broken(anchors):          # a programming bug, not a broken map: it must surface
        return anchors + 1
    with pytest.raises(TypeError):
        analyse(plan, code_neighbours=broken)
    # and the same plan with a working map is still clean
    an = analyse(plan, code_neighbours=neighbours(g))
    assert not any(c["code"] == "graph-error" for c in an.checks)


def test_co_change_io_failure_is_tolerated(tmp_path):
    plan = write_plan(tmp_path)
    def io_fail(fa, fb):         # e.g. the history scan could not read git
        raise OSError("git history unreadable")
    an = analyse(plan, co_change=io_fail)                      # must not raise
    assert not any(c.get("signal") == "co-change" for c in an.conflicts)


# ---------------- risk: graph_error note -------------------------------

def _risk_env(tmp_path, monkeypatch):
    """Minimal repo + plan + scratch overlays/journal state (never the live ones)."""
    repo = tmp_path / "app"
    (repo / "src").mkdir(parents=True)
    (repo / "src" / "core.py").write_text("x = 1\n")
    subprocess.run(["git", "-C", str(repo), "init", "-q", "-b", "main"], check=True)
    subprocess.run(["git", "-C", str(repo), "-c", "user.email=t@t", "-c", "user.name=t",
                    "add", "-A"], check=True)
    subprocess.run(["git", "-C", str(repo), "-c", "user.email=t@t", "-c", "user.name=t",
                    "commit", "-qm", "init"], check=True)
    vault = tmp_path / "vault"
    (vault / "P").mkdir(parents=True)
    (vault / "P" / "App.md").write_text(
        f"---\ntype: plan\nrepo: {repo}\n---\n# App\n\n"
        "## Leaf\nid:: leafy\ncode:: src/core.py\nsize:: M\naccept:: run: pytest -q\n")
    from plangraph import service
    monkeypatch.setattr(service, "VAULT", vault)
    cache = tmp_path / "gcache"
    monkeypatch.setattr(ov, "GRAPHIFY_CACHE", cache)
    monkeypatch.setenv("PLANGRAPH_JOURNAL_DIR", str(tmp_path / "journal"))

    def install(content: str) -> Path:
        from plangraph import risk
        out = cache / ov.cache_key(str(repo)) / "graphify-out"
        out.mkdir(parents=True, exist_ok=True)
        g = out / "graph.json"
        g.write_text(content)
        ov._load_graph.cache_clear()
        risk._weighted.cache_clear()
        return g

    return type("E", (), {"repo": repo, "install": staticmethod(install)})


def test_risk_corrupt_graph_reads_unavailable_with_error(tmp_path, monkeypatch):
    from plangraph import risk
    env = _risk_env(tmp_path, monkeypatch)
    g = env.install(json.dumps({
        "nodes": [{"id": "src_core_py", "label": "core.py", "source_file": "src/core.py",
                   "file_type": "code", "source_location": "L1"}],
        "edges": []}))
    g.write_text(g.read_text()[: len(g.read_text()) // 2])   # truncated: JSONDecodeError
    r = risk.score("P/App.md", "leafy")                      # must not raise
    assert r["graph"]["available"] is False
    assert "JSONDecodeError" in r["graph"]["graph_error"]
    assert "JSONDecodeError" in r["notes"]["graph_error"]
    assert r["notes"]["blast"] == r["notes"]["hub"] == r["notes"]["test_gap"] == "no code map"
    assert any("corrupt code map" in x for x in r["reasons"])
    json.dumps(r)                                           # still journal-friendly


def test_risk_tolerates_journal_io_errors(tmp_path, monkeypatch):
    import plangraph.risk as risk_mod
    env = _risk_env(tmp_path, monkeypatch)                   # no graph installed at all

    class BrokenJournal:
        @staticmethod
        def read_entries(*a, **k):
            raise OSError("journal unreadable")
    monkeypatch.setattr(risk_mod, "journal", BrokenJournal)
    r = risk_mod.score("P/App.md", "leafy")                  # must not raise
    assert "shaky" not in r["notes"]["upstream"]             # a broken journal fabricates no shaky upstream
    assert r["notes"]["blast"] == "no code map"

    class BogusJournal:
        @staticmethod
        def read_entries(*a, **k):
            raise TypeError("journal schema bug")            # a bug, not an I/O failure
    monkeypatch.setattr(risk_mod, "journal", BogusJournal)
    with pytest.raises(TypeError):
        risk_mod.score("P/App.md", "leafy")
