"""The gap report: what a plan's code map shows the plan does not cover (gaps.py).

An audit measured this by hand — 60 of 84 Demo Plan production files owned
by no open task, 7 never anchored — and found nothing in the engine comparing a plan
with its map. These tests pin the report against a fixture where every file's fate
(open-owned, done-owned, untouched) is known in advance.
"""
import json
from pathlib import Path

from plangraph import gaps
from plangraph.model import Plan, load_plan
from plangraph.overlays import CodeGraph


PLAN = """---
type: plan
repo: /no/repo
generated: dist
---
# Fixture plan

## Open engine work
id:: open
code:: src/engine.py
accept:: run: true

## Settled legacy work
id:: old
status:: done
code:: src/legacy.py
accept:: run: true

## Create a fresh module
id:: fresh
code:: src/fresh.py
new:: src/fresh.py
accept:: run: true

## Ghost anchor
id:: ghost
code:: src/ghost.py
accept:: run: true
"""

SYSTEM = """---
type: system
---
# Fixture system

## Engine
id:: engine
kind:: component
code:: src

## Web
id:: web
kind:: component
code:: web
"""

LINES = {"src/engine.py": 100, "src/legacy.py": 50, "src/untouched.py": 10,
         "src/fresh.py": 5, "web/app.js": 20}


def make_plan(tmp_path: Path) -> Plan:
    vault = tmp_path / "vault"
    (vault / "Projects").mkdir(parents=True)
    (vault / "Projects" / "Fixture Plan.md").write_text(PLAN)
    return load_plan(vault, "Projects/Fixture Plan.md")


def make_graph(tmp_path: Path) -> CodeGraph:
    files = ["src/engine.py", "src/legacy.py", "src/untouched.py", "src/fresh.py",
             "tests/test_engine.py", "tests/test_legacy.py",
             "src/__init__.py", "package.json", "plangraph/web_dist/bundle.js",
             "dist/build.js", "web/app.js"]
    nodes = [{"id": f.replace("/", "_"), "label": f.split("/")[-1], "source_file": f}
             for f in files]
    edges = [
        {"relation": "imports", "source": "tests_test_engine.py", "target": "src_engine.py"},
        {"relation": "imports", "source": "tests_test_legacy.py", "target": "src_legacy.py"},
    ]
    p = tmp_path / "graph.json"
    p.write_text(json.dumps({"nodes": nodes, "edges": edges}))
    return CodeGraph(p)


def make_system(tmp_path: Path, plan) -> Plan:
    (tmp_path / "vault" / "Projects" / "System.md").write_text(SYSTEM)
    s = gaps.system_map_for(tmp_path / "vault", plan)
    assert s is not None
    return s


def test_adversarial_three_files(tmp_path):
    """open-owned is covered and anchored; done-owned is uncovered but not never
    anchored; untouched is both."""
    r = gaps.gaps(make_plan(tmp_path), make_graph(tmp_path))
    assert "src/engine.py" not in r["uncovered_files"]
    assert "src/engine.py" not in r["never_anchored"]
    assert "src/legacy.py" in r["uncovered_files"]
    assert "src/legacy.py" not in r["never_anchored"]
    assert "src/untouched.py" in r["uncovered_files"]
    assert "src/untouched.py" in r["never_anchored"]
    assert r["uncovered_files"] == ["src/legacy.py", "src/untouched.py", "web/app.js"]
    assert r["never_anchored"] == ["src/untouched.py", "web/app.js"]


def test_untested_means_no_edge_from_any_test_file(tmp_path):
    r = gaps.gaps(make_plan(tmp_path), make_graph(tmp_path))
    # engine and legacy have test edges; fresh, untouched and app do not
    assert r["untested_files"] == ["src/fresh.py", "src/untouched.py", "web/app.js"]


def test_unresolved_anchors_skip_new_marked_files(tmp_path):
    r = gaps.gaps(make_plan(tmp_path), make_graph(tmp_path))
    # fresh.py is anchored but new:: — a file to create, not a broken anchor
    assert r["unresolved_anchors"] == ["src/ghost.py"]


def test_uncovered_dirs_are_top_level_dirs_no_open_task_covers(tmp_path):
    r = gaps.gaps(make_plan(tmp_path), make_graph(tmp_path))
    # src is covered by the open anchors; web/app.js is not
    assert r["uncovered_dirs"] == ["web"]


def test_generated_webdist_init_and_manifests_never_appear(tmp_path):
    r = gaps.gaps(make_plan(tmp_path), make_graph(tmp_path))
    noisy = ["plangraph/web_dist/bundle.js", "src/__init__.py", "package.json", "dist/build.js"]
    for f in noisy:
        for key in ("uncovered_files", "never_anchored", "untested_files"):
            assert f not in r[key], (f, key)


def test_open_directory_anchor_covers_whole_dir(tmp_path):
    vault = tmp_path / "vault"
    (vault / "Projects").mkdir(parents=True)
    (vault / "Projects" / "Fixture Plan.md").write_text(
        PLAN.replace("code:: src/engine.py", "code:: src, web"))
    plan = load_plan(vault, "Projects/Fixture Plan.md")
    r = gaps.gaps(plan, make_graph(tmp_path))
    assert "web/app.js" not in r["uncovered_files"]
    assert r["uncovered_dirs"] == []
    assert r["unresolved_anchors"] == ["src/ghost.py"]  # "src, web" splits on commas


def test_components_group_by_system_map(tmp_path):
    plan = make_plan(tmp_path)
    system = make_system(tmp_path, plan)
    r = gaps.gaps(plan, make_graph(tmp_path), system=system, lines=LINES)
    eng = r["components"]["engine"]
    assert eng["files"] == ["src/engine.py", "src/fresh.py", "src/legacy.py", "src/untouched.py"]
    assert eng["lines"] == 165
    assert eng["done"] == 1      # old (src/legacy.py)
    assert eng["open"] == 3      # open, fresh, ghost
    web = r["components"]["web"]
    assert web["files"] == ["web/app.js"]
    assert web["lines"] == 20
    assert web["done"] == 0 and web["open"] == 0


def test_components_lines_none_without_line_counts(tmp_path):
    plan = make_plan(tmp_path)
    r = gaps.gaps(plan, make_graph(tmp_path), system=make_system(tmp_path, plan))
    assert r["components"]["engine"]["lines"] is None
    assert r["components"]["engine"]["done"] == 1 and r["components"]["engine"]["open"] == 3


def test_no_system_map_means_no_components_key(tmp_path):
    r = gaps.gaps(make_plan(tmp_path), make_graph(tmp_path))
    assert "components" not in r


def test_system_map_for_finds_system_md_beside_the_plan(tmp_path):
    plan = make_plan(tmp_path)
    system = make_system(tmp_path, plan)
    assert system is not None and system.meta.get("type") == "system"
    assert "engine" in system.nodes and system.nodes["engine"].kind == "component"


def test_system_map_for_none_when_absent_or_wrong_type(tmp_path):
    plan = make_plan(tmp_path)
    vault = tmp_path / "vault"
    assert gaps.system_map_for(vault, plan) is None
    (vault / "Projects" / "System.md").write_text("---\ntype: plan\n---\n# X\n")
    assert gaps.system_map_for(vault, plan) is None


def test_file_lines_counts_repo_files_read_only(tmp_path):
    repo = tmp_path / "repo"
    (repo / "src").mkdir(parents=True)
    (repo / "src" / "a.py").write_text("one\ntwo\n")
    assert gaps.file_lines(str(repo), ["src/a.py", "src/missing.py"]) == {"src/a.py": 2}
    assert gaps.file_lines("", ["src/a.py"]) == {}
    assert gaps.file_lines(str(repo), []) == {}


def test_anchors_not_in_the_graph_are_reported_but_their_dirs_not_invented(tmp_path):
    """src/ghost.py is unresolved, but no production file exists for it — it appears
    nowhere in the file lists."""
    r = gaps.gaps(make_plan(tmp_path), make_graph(tmp_path))
    assert "src/ghost.py" not in r["uncovered_files"]
    assert "src/ghost.py" not in r["untested_files"]
