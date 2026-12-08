"""Checks that use the plan's system map (Phase 3, the system layer): with a `System.md`
beside the plan, `analyse` adds spans-components (an open leaf's code:: touching more than
two components, tests never counted), component-clash (two tasks the dispatch would land
in the same wave on files joined by call/import edges, hub-damped, ranked above a weight
threshold), decision-uncited (a task on a component the map binds to a decision the task
neither needs:: nor links) and unclaimed-code (an open task's file no component claims).
Without a map, only missing-anchor-open applies: an OPEN task (status todo/next/active,
own or inherited — an idea task never fires) naming a code:: file that exists neither in
its repo nor in its new:: (a glob anchor matches the repo's file list) — the live
missing-anchor rule only reports started work, so this surfaces the silent cases.
A done task never triggers any of them; a new:: file is never reported missing. The code
graph behind component-clash comes from a faked Graphify cache over a scratch git repo —
never a live cache.
"""
import json
import os
import subprocess

from plangraph import analysis, overlays, service
from plangraph.model import load_plan

# ----------------------------------------------------------------- fixtures ----------

REPO_FILES = [
    "plangraph/model.py",
    "plangraph/analysis.py",
    "plangraph/service.py",
    "plangraph/factory.py",
    "tests/test_x.py",
]

# Five components; `analysis` is bound to the plan's `budget` decision.
MAP = """# Probe system

## Engine
id:: engine
kind:: component
code:: plangraph/model.py

## Analysis
id:: analysis
kind:: component
code:: plangraph/analysis.py
decisions:: [[budget]]

## Service
id:: service
kind:: component
code:: plangraph/service.py

## Factory
id:: factory
kind:: component
code:: plangraph/factory.py

## Tests
id:: tests
kind:: component
code:: tests/
"""

MAP_NO_DECISION = MAP.replace("decisions:: [[budget]]\n", "")

# The clash scenarios' graph: factory calls analysis (n edges) — the only cross-leaf
# file pair in the base plan; plus the intra-leaf and tests edges nothing may report.
def clash_graph(n: int, extra: list[dict] | None = None) -> dict:
    nodes = [
        {"id": "m1", "label": "Plan", "source_file": "plangraph/model.py"},
        {"id": "a1", "label": "analyse()", "source_file": "plangraph/analysis.py"},
        {"id": "s1", "label": "view()", "source_file": "plangraph/service.py"},
        {"id": "f1", "label": "factory()", "source_file": "plangraph/factory.py"},
        {"id": "t1", "label": "test_x()", "source_file": "tests/test_x.py"},
    ]
    edges = [{"source": "f1", "target": "a1", "relation": "calls"} for _ in range(n)]
    edges += [
        {"source": "a1", "target": "m1", "relation": "imports"},
        {"source": "t1", "target": "a1", "relation": "imports"},
    ]
    if extra:
        edges += extra
    return {"nodes": nodes, "edges": edges}

BASE_BODY = """
## Decide the budget
id:: budget
kind:: decision

## Task one
id:: task-one
code:: plangraph/analysis.py
accept:: run: true

## Task two
id:: task-two
code:: plangraph/factory.py
accept:: run: true

## Done task
id:: done-task
code:: plangraph/gone.py
status:: done
accept:: run: true
"""


def make_repo(tmp_path, files, name="repo"):
    """A scratch git repo with one commit of `files`."""
    repo = tmp_path / name
    repo.mkdir(exist_ok=True)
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
    return str(repo)


def head_of(repo):
    r = subprocess.run(["git", "-C", repo, "rev-parse", "HEAD"], check=True,
                       capture_output=True, text=True)
    return r.stdout.strip()


def seed_cache(tmp_path, repo, graph, monkeypatch, name="cache"):
    """A fake Graphify cache for `repo` holding `graph`, pinned fresh at the repo's HEAD
    (the same convention as test_system_edges.py)."""
    cache = tmp_path / name
    monkeypatch.setattr(overlays, "GRAPHIFY_CACHE", cache)
    out = cache / overlays.cache_key(repo) / "graphify-out"
    out.mkdir(parents=True)
    (out / "graph.json").write_text(json.dumps(graph))
    (out / "plangraph-rev.json").write_text(json.dumps(
        {"rev": head_of(repo), "dirty": False, "built": "2026-11-15T00:00:00+1000"}))
    return out / "graph.json"


def run(tmp_path, monkeypatch, *, body=BASE_BODY, extra_meta="", map_body: str | None = MAP,
        graph: dict | None = None, repo_files=REPO_FILES):
    """A scratch vault + git repo + fake cache; returns `analyse` of the plan."""
    repo = make_repo(tmp_path, repo_files)
    (tmp_path / "P").mkdir(exist_ok=True)
    (tmp_path / "P" / "a.md").write_text(
        f"---\ntype: plan\nrepo: {repo}\n{extra_meta}---\n# Probe\n{body}")
    if map_body is not None:
        (tmp_path / "P" / "System.md").write_text(map_body)
    if graph is not None:
        seed_cache(tmp_path, repo, graph, monkeypatch)
    monkeypatch.setattr(service, "VAULT", tmp_path)
    return analysis.analyse(load_plan(tmp_path, "P/a.md"))


def checks_of(a, code):
    return [c for c in a.checks if c["code"] == code]


NEW_CODES = {"spans-components", "missing-anchor-open", "component-clash",
             "decision-uncited", "unclaimed-code"}

# ---------------------------------------------------------- missing-anchor-open ------

def test_missing_anchor_open_flags_open_task_without_map(tmp_path, monkeypatch):
    body = """
## Open task
id:: open-task
status:: next
code:: plangraph/ghost.py
accept:: run: true
"""
    a = run(tmp_path, monkeypatch, body=body, map_body=None, repo_files=["plangraph/model.py"])
    got = checks_of(a, "missing-anchor-open")
    assert len(got) == 1
    assert got[0]["node"] == "open-task" and got[0]["severity"] == "warn"
    assert "plangraph/ghost.py" in got[0]["msg"]
    # and no map check leaks in where there is no map
    assert not any(c["code"] in NEW_CODES - {"missing-anchor-open"} for c in a.checks)


def test_missing_anchor_open_fires_with_map_too(tmp_path, monkeypatch):
    body = BASE_BODY + """
## Ghost
id:: ghost-task
status:: next
code:: plangraph/ghost.py
accept:: run: true
"""
    a = run(tmp_path, monkeypatch, body=body, graph=clash_graph(6))
    assert [c["node"] for c in checks_of(a, "missing-anchor-open")] == ["ghost-task"]
    # the map checks still run alongside it
    assert checks_of(a, "decision-uncited")


def test_missing_anchor_open_reports_only_the_missing_files(tmp_path, monkeypatch):
    body = """
## Mixed
id:: mixed
status:: next
code:: plangraph/analysis.py, plangraph/ghost.py
accept:: run: true
"""
    a = run(tmp_path, monkeypatch, body=body, map_body=None)
    got = checks_of(a, "missing-anchor-open")
    assert len(got) == 1 and got[0]["node"] == "mixed"
    assert "plangraph/ghost.py" in got[0]["msg"]
    assert "plangraph/analysis.py" not in got[0]["msg"]


def test_new_file_is_never_reported_missing(tmp_path, monkeypatch):
    body = """
## New one
id:: new-one
status:: next
code:: plangraph/integrate.py
new:: plangraph/integrate.py
accept:: run: true

## New two
id:: new-two
status:: next
code:: plangraph/integrate.py, plangraph/trust.py
new:: [plangraph/integrate.py, plangraph/trust.py]
accept:: run: true
"""
    a = run(tmp_path, monkeypatch, body=body, map_body=None)
    assert checks_of(a, "missing-anchor-open") == []


def test_done_task_never_triggers_the_system_checks(tmp_path, monkeypatch):
    body = """
## Wide done task
id:: wide-done
code:: plangraph/analysis.py, plangraph/model.py, plangraph/service.py
status:: done
accept:: run: true

## Done unclaimed
id:: done-unclaimed
code:: docs/notes.md
status:: done
accept:: run: true

## Done bound
id:: done-bound
code:: plangraph/analysis.py
status:: done
accept:: run: true
"""
    a = run(tmp_path, monkeypatch, body=body, graph=clash_graph(6))
    for c in a.checks:
        if c["code"] in NEW_CODES:
            assert c["node"] not in ("wide-done", "done-unclaimed", "done-bound")


def test_remote_repo_is_skipped(tmp_path, monkeypatch):
    body = """
## Open task
id:: open-task
status:: next
code:: plangraph/ghost.py
accept:: run: true
"""
    (tmp_path / "P").mkdir(exist_ok=True)
    (tmp_path / "P" / "a.md").write_text(
        "---\ntype: plan\nrepo: https://x.example/repo.git\n---\n# Probe\n" + body)
    monkeypatch.setattr(service, "VAULT", tmp_path)
    a = analysis.analyse(load_plan(tmp_path, "P/a.md"))
    assert not any(c["code"] in NEW_CODES for c in a.checks)


def test_no_repo_says_nothing(tmp_path, monkeypatch):
    body = """
## Open task
id:: open-task
status:: next
code:: plangraph/ghost.py
accept:: run: true
"""
    (tmp_path / "P").mkdir(exist_ok=True)
    (tmp_path / "P" / "a.md").write_text("---\ntype: plan\n---\n# Probe\n" + body)
    monkeypatch.setattr(service, "VAULT", tmp_path)
    a = analysis.analyse(load_plan(tmp_path, "P/a.md"))
    assert checks_of(a, "missing-anchor-open") == []


def test_idea_task_never_fires_missing_anchor_open(tmp_path, monkeypatch):
    # the raw default status is idea: naming an absent, un-new::'d file stays silent
    # whether the idea is default or explicit. review and blocked are not open work either.
    body = """
## Default idea
id:: silent-default
code:: plangraph/ghost.py
accept:: run: true

## Explicit idea
id:: silent-idea
status:: idea
code:: plangraph/ghost2.py
accept:: run: true

## Review task
id:: silent-review
status:: review
code:: plangraph/ghost3.py
accept:: run: true

## Blocked task
id:: silent-blocked
status:: blocked
code:: plangraph/ghost4.py
accept:: run: true
"""
    a = run(tmp_path, monkeypatch, body=body, map_body=None, repo_files=["plangraph/model.py"])
    assert checks_of(a, "missing-anchor-open") == []


def test_inherited_open_status_fires_missing_anchor_open(tmp_path, monkeypatch):
    # a status-less task under a status:: next section is open work
    body = """
## Section next
id:: section
status:: next

### Child
id:: child
code:: plangraph/ghost.py
accept:: run: true
"""
    a = run(tmp_path, monkeypatch, body=body, map_body=None, repo_files=["plangraph/model.py"])
    got = checks_of(a, "missing-anchor-open")
    assert [c["node"] for c in got] == ["child"]


def test_glob_anchor_is_matched_against_the_repo(tmp_path, monkeypatch):
    body = """
## Glob hit
id:: glob-hit
status:: next
code:: plangraph/*.py
accept:: run: true

## Glob miss
id:: glob-miss
status:: next
code:: plangraph/ghost-*.py
accept:: run: true
"""
    a = run(tmp_path, monkeypatch, body=body, map_body=None)
    got = checks_of(a, "missing-anchor-open")
    assert [c["node"] for c in got] == ["glob-miss"]
    assert "plangraph/ghost-*.py" in got[0]["msg"]

# ----------------------------------------------------------- spans-components --------

def test_spans_components_warns_above_two(tmp_path, monkeypatch):
    body = """
## Wide
id:: wide
code:: plangraph/analysis.py, plangraph/model.py, plangraph/service.py
accept:: run: true

## Two plus tests
id:: two-plus-tests
code:: plangraph/analysis.py, plangraph/model.py, tests/test_x.py
accept:: run: true
"""
    a = run(tmp_path, monkeypatch, body=body)
    got = checks_of(a, "spans-components")
    assert len(got) == 1
    assert got[0]["node"] == "wide" and got[0]["severity"] == "warn"
    assert "analysis" in got[0]["msg"] and "engine" in got[0]["msg"] and "service" in got[0]["msg"]
    # tests never count: two real components is not a span


def test_spans_components_never_counts_the_tests_component(tmp_path, monkeypatch):
    body = """
## Only tests
id:: tests-only
code:: tests/test_x.py
accept:: run: true
"""
    a = run(tmp_path, monkeypatch, body=body)
    assert checks_of(a, "spans-components") == []

# ------------------------------------------------------------ unclaimed-code ---------

def test_unclaimed_code_info(tmp_path, monkeypatch):
    body = """
## Unclaimed
id:: unclaimed
code:: docs/notes.md
accept:: run: true

## Claimed
id:: claimed
code:: plangraph/model.py
accept:: run: true
"""
    a = run(tmp_path, monkeypatch, body=body)
    got = checks_of(a, "unclaimed-code")
    assert len(got) == 1
    assert got[0]["node"] == "unclaimed" and got[0]["severity"] == "info"
    assert "docs/notes.md" in got[0]["msg"]

# ----------------------------------------------------------- decision-uncited --------

def test_decision_uncited_info(tmp_path, monkeypatch):
    a = run(tmp_path, monkeypatch, graph=clash_graph(6))
    # task-one touches `analysis`, bound to `budget`, and cites nothing
    got = checks_of(a, "decision-uncited")
    assert [c["node"] for c in got] == ["task-one"]
    assert got[0]["severity"] == "info"
    assert "Decide the budget" in got[0]["msg"]


def test_decision_uncited_silenced_by_needs(tmp_path, monkeypatch):
    body = """
## Decide the budget
id:: budget
kind:: decision

## Needs it
id:: needs-it
code:: plangraph/analysis.py
needs:: budget
accept:: run: true
"""
    a = run(tmp_path, monkeypatch, body=body)
    assert checks_of(a, "decision-uncited") == []


def test_decision_uncited_silenced_by_prose_link(tmp_path, monkeypatch):
    body = """
## Decide the budget
id:: budget
kind:: decision

## Links it
id:: links-it
code:: plangraph/analysis.py
Per the budget decision, scope this tightly.
accept:: run: true
"""
    a = run(tmp_path, monkeypatch, body=body)
    assert checks_of(a, "decision-uncited") == []


def test_decision_link_that_resolves_to_nothing_is_skipped(tmp_path, monkeypatch):
    map_body = MAP.replace("decisions:: [[budget]]", "decisions:: [[no-such-decision]]")
    a = run(tmp_path, monkeypatch, map_body=map_body, graph=clash_graph(6))
    assert checks_of(a, "decision-uncited") == []
    # a map decision link is not a plan need: it may not dangle
    assert checks_of(a, "dangling-need") == []

# ------------------------------------------------------------ component-clash --------

def test_component_clash_ranked_with_example(tmp_path, monkeypatch):
    a = run(tmp_path, monkeypatch, graph=clash_graph(6))
    got = checks_of(a, "component-clash")
    assert len(got) == 1
    c = got[0]
    assert c["severity"] == "info"
    assert c["node"] == "task-one"
    # the example pair and the summed weight are named
    assert "plangraph/factory.py" in c["msg"] and "plangraph/analysis.py" in c["msg"]
    assert "Task one" in c["msg"] and "Task two" in c["msg"]
    assert "(6 call/import edges)" in c["msg"]


def test_component_clash_quiet_at_the_threshold(tmp_path, monkeypatch):
    # exactly 5 edges: the threshold is shown only ABOVE, not at
    a = run(tmp_path, monkeypatch, graph=clash_graph(5))
    assert checks_of(a, "component-clash") == []


def test_component_clash_custom_threshold_frontmatter(tmp_path, monkeypatch):
    a = run(tmp_path, monkeypatch, graph=clash_graph(5), extra_meta="clash_threshold: 3\n")
    got = checks_of(a, "component-clash")
    assert len(got) == 1 and "threshold 3" in got[0]["msg"]


def test_component_clash_different_waves_quiet(tmp_path, monkeypatch):
    body = BASE_BODY.replace(
        "## Task two\nid:: task-two\ncode:: plangraph/factory.py",
        "## Task two\nid:: task-two\ncode:: plangraph/factory.py\nneeds:: task-one")
    a = run(tmp_path, monkeypatch, body=body, graph=clash_graph(6))
    assert checks_of(a, "component-clash") == []


def test_component_clash_edges_into_a_hub_are_ignored(tmp_path, monkeypatch):
    # analysis is called by four of the other four components: a hub, so the
    # factory->analysis edges say nothing. factory->service counts: service is not a hub.
    extra = [
        {"source": "s1", "target": "a1", "relation": "calls"},
        {"source": "t1", "target": "a1", "relation": "calls"},
        {"source": "m1", "target": "a1", "relation": "calls"},
        {"source": "f1", "target": "s1", "relation": "calls"},
        {"source": "f1", "target": "s1", "relation": "calls"},
        {"source": "f1", "target": "s1", "relation": "calls"},
        {"source": "f1", "target": "s1", "relation": "calls"},
        {"source": "f1", "target": "s1", "relation": "calls"},
        {"source": "f1", "target": "s1", "relation": "calls"},
    ]
    body = BASE_BODY + """
## Task three
id:: task-three
code:: plangraph/service.py
accept:: run: true
"""
    a = run(tmp_path, monkeypatch, body=body, graph=clash_graph(6, extra))
    got = checks_of(a, "component-clash")
    assert len(got) == 1
    # the only counted pair is factory<->service; the hub-damped analysis edges are silent
    assert "plangraph/service.py" in got[0]["msg"] and "plangraph/analysis.py" not in got[0]["msg"]


def test_component_clash_no_graph_is_quiet_and_safe(tmp_path, monkeypatch):
    a = run(tmp_path, monkeypatch)  # map present, no cache seeded
    assert checks_of(a, "component-clash") == []


def test_component_clash_relations_other_than_imports_calls_are_ignored(tmp_path, monkeypatch):
    g = clash_graph(0)
    g["edges"] += [{"source": "f1", "target": "a1", "relation": "uses"} for _ in range(9)]
    a = run(tmp_path, monkeypatch, graph=g)
    assert checks_of(a, "component-clash") == []

# --------------------------------------------------------------- the map itself ------

def test_unreadable_map_contributes_nothing(tmp_path, monkeypatch):
    repo = make_repo(tmp_path, REPO_FILES)
    (tmp_path / "P").mkdir(exist_ok=True)
    (tmp_path / "P" / "a.md").write_text(f"---\ntype: plan\nrepo: {repo}\n---\n# Probe\n{BASE_BODY}")
    (tmp_path / "P" / "System.md").write_bytes(b"\xff\xfe\x00not-utf8")
    monkeypatch.setattr(service, "VAULT", tmp_path)
    a = analysis.analyse(load_plan(tmp_path, "P/a.md"))
    assert not any(c["code"] in NEW_CODES - {"missing-anchor-open"} for c in a.checks)


def test_every_system_check_has_the_check_shape(tmp_path, monkeypatch):
    a = run(tmp_path, monkeypatch, graph=clash_graph(6))
    got = [c for c in a.checks if c["code"] in NEW_CODES]
    assert any(c["code"] == "decision-uncited" for c in got)
    assert any(c["code"] == "component-clash" for c in got)
    for c in got:
        assert set(c) == {"code", "severity", "node", "msg"}
        assert c["severity"] in ("warn", "info")
