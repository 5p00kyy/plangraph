"""The survey pack in the planner's prompt, and on the MCP surface (Phase 3: the system layer).

`suggest.build_prompt` carries the survey pack — `survey.pack(plan, request, 4000)`,
deterministic, no model call — in place of the repo notes when the plan has a system
map, and falls back to the repo notes when it has none. The MCP surface registers
`plan_survey`, the same pack on request, and the always-loaded surface stays under
the 2,500-char budget (Efficiency and Recall Rules, token rule 2).
"""
import asyncio
import json
import os
import re
import subprocess
import sys
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest


def _purge_foreign_site_packages() -> None:
    # The gate's accept line can run under a PYTHONPATH that leaks another
    # Python version's site-packages. Foreign-version packages then shadow the
    # venv's on sys.path and importing mcp_server dies with an ABI ImportError.
    own = f"python{sys.version_info[0]}.{sys.version_info[1]}"
    for entry in list(sys.path):
        if "site-packages" not in entry:
            continue
        m = re.search(r"python\d+\.\d+", entry)
        if m and m.group(0) != own:
            sys.path.remove(entry)


_purge_foreign_site_packages()

from plangraph import mcp_server as m
from plangraph import model, overlays, service, survey, suggest

P = "Projects/Demo/SurveyPlan.md"
NOMAP_P = "Projects/Demo/BarePlan.md"

PLAN = """---
type: plan
repo: {repo}
test: .venv/bin/python -m pytest -q
---
# Survey plan

## Decisions

### Pick the map format
id:: fmt
kind:: decision
status:: done
option:: a System.md
option:: b frontmatter
answer:: System.md beside the plan (Alice, 2026-11-15 19:07)

Where the map lives.

## Phase 1

### Build the api
id:: api-task
status:: active
code:: src/api.py

### Land the model
id:: model-task
status:: done
code:: src/model.py
"""

MAP = """---
type: system
repo: {repo}
---
# Demo system map

### Engine
id:: engine
kind:: component
code:: src/model.py

### API
id:: api
kind:: component
code:: src/api.py
"""

NOMAP_PLAN = """---
type: plan
repo: {repo}
test: .venv/bin/python -m pytest -q
---
# Bare plan

## Phase 1

### Write the api
id:: api-task
status:: active
code:: src/api.py
"""

AGENTS = "# demo repo rules\n\n- Run the tests with `.venv/bin/python -m pytest -q` before reporting.\n"

# api -> engine (imports), engine -> api (calls): one cross-component edge each way.
GRAPH = {
    "nodes": [
        {"id": "n1", "label": "api()", "source_file": "src/api.py"},
        {"id": "n2", "label": "model()", "source_file": "src/model.py"},
        {"id": "n3", "label": "api2()", "source_file": "src/api.py"},
    ],
    "edges": [
        {"source": "n1", "target": "n2", "relation": "imports"},
        {"source": "n2", "target": "n3", "relation": "calls"},
    ],
}

GOAL = "build the api and model"


def write(v, rel, text):
    p = v / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text)


def make_repo(tmp_path, name="repo"):
    """A scratch git repo: an old commit (45 days ago, src/model.py) and a fresh commit
    (now, src/api.py), so the 30-day churn window only counts the fresh one."""
    repo = tmp_path / name
    repo.mkdir()
    env = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t",
           "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"}

    def g(date, *a):
        e = {**env, "GIT_AUTHOR_DATE": date, "GIT_COMMITTER_DATE": date} if date else env
        subprocess.run(["git", "-C", str(repo), *a], check=True, capture_output=True, text=True, env=e)

    old = datetime.now() - timedelta(days=45)
    g(None, "init", "-q")
    (repo / "src").mkdir()
    (repo / "src" / "model.py").write_text("x")
    (repo / "src" / "api.py").write_text("x")
    (repo / "AGENTS.md").write_text(AGENTS)
    g(None, "add", "-A")
    g(old.isoformat(), "commit", "-q", "-m", "old")
    (repo / "src" / "api.py").write_text("x2")
    g(None, "add", "-A")
    g(None, "commit", "-q", "-m", "fresh")
    return str(repo)


def head_of(repo):
    r = subprocess.run(["git", "-C", repo, "rev-parse", "HEAD"], check=True,
                       capture_output=True, text=True)
    return r.stdout.strip()


def seed_cache(tmp_path, repo, monkeypatch):
    """A fake Graphify cache for `repo` pinned to its HEAD (fresh, not stale)."""
    cache = tmp_path / "cache"
    monkeypatch.setattr(overlays, "GRAPHIFY_CACHE", cache)
    out = cache / overlays.cache_key(repo) / "graphify-out"
    out.mkdir(parents=True)
    (out / "graph.json").write_text(json.dumps(GRAPH))
    (out / "plangraph-rev.json").write_text(json.dumps(
        {"rev": head_of(repo), "dirty": False, "built": datetime.now().isoformat()}))


@pytest.fixture()
def env(tmp_path, monkeypatch):
    """The scratch vault (both plans, no system map) plus the scratch git repo and the
    faked Graphify cache — never a live vault or a live cache."""
    v = tmp_path / "vault"
    v.mkdir()
    (v / ".plangraph-scratch").touch()
    monkeypatch.setenv("PLANGRAPH_JOURNAL_DIR", str(tmp_path / "journal"))
    repo = make_repo(tmp_path)
    seed_cache(tmp_path, repo, monkeypatch)
    write(v, P, PLAN.format(repo=repo))
    write(v, NOMAP_P, NOMAP_PLAN.format(repo=repo))
    monkeypatch.setattr(service, "VAULT", v)
    return SimpleNamespace(vault=v, repo=repo)


def with_map(env):
    """The system map beside the survey plan (the bare plan shares the directory, so it
    picks the map up too — the map case is the survey plan's)."""
    write(env.vault, "Projects/Demo/System.md", MAP.format(repo=env.repo))


# ------------------------------------------------------------- the planner prompt ---

def test_build_prompt_carries_the_survey_pack_when_the_map_exists(env):
    with_map(env)
    plan = model.load_plan(service.VAULT, P)
    prompt = suggest.build_prompt(plan, GOAL)
    pack = survey.pack(plan, GOAL, suggest.SURVEY_BUDGET)
    # the same pack the survey command prints, verbatim, and within its budget
    assert pack in prompt
    assert len(pack) <= suggest.SURVEY_BUDGET
    assert f"Survey: {P}: Survey plan" in prompt
    # the map case: touched components from the goal, binding decisions, proving commands
    assert "System map: Projects/Demo/System.md" in prompt
    assert "Touched: Engine, API" in prompt
    assert "## Decisions (binding)" in prompt
    assert "## Proving commands" in prompt
    # in place of the repo notes — even though this repo has agent rules
    assert "REPO NOTES" not in prompt
    # the prompt still carries the request and the plan, unchanged
    assert "REQUEST:\n" + GOAL in prompt
    assert f"PLAN FILE ({P}):" in prompt


def test_build_prompt_falls_back_to_repo_notes_without_a_map(env):
    plan = model.load_plan(service.VAULT, NOMAP_P)
    prompt = suggest.build_prompt(plan, GOAL)
    assert "REPO NOTES (start of its agent rules; follow the test and build commands it names):\n" + AGENTS in prompt
    assert "SURVEY PACK" not in prompt
    assert f"PLAN FILE ({NOMAP_P}):" in prompt


def test_the_pack_budget_is_the_planners_4000_chars():
    assert suggest.SURVEY_BUDGET == 4000


# ------------------------------------------------------------------- the MCP tool ---

def test_plan_survey_returns_the_same_pack_the_planner_prompt_carries(env):
    with_map(env)
    plan = model.load_plan(service.VAULT, P)
    out = m.plan_survey(P, GOAL)
    assert out == survey.pack(plan, GOAL, suggest.SURVEY_BUDGET)
    assert out == suggest.build_prompt(plan, GOAL).split(
        "SURVEY PACK (what the request touches: files, churn, open tasks, decisions, proving commands; do not rebuild this):\n")[1].split("\n\nREQUEST:")[0]
    assert out.startswith(f"Survey: {P}: Survey plan")


def test_plan_survey_answers_the_result_contract(env):
    with_map(env)
    out = m.plan_survey(P, GOAL)
    assert m.result_violations(out) == []
    assert m.plan_survey(NOMAP_P, "").startswith("Survey: " + NOMAP_P)  # no map: still a pack


def test_plan_survey_is_an_error_line_on_a_missing_plan(env):
    out = m.plan_survey("Projects/Demo/Missing.md", GOAL)
    assert out.startswith("ERROR")


def test_the_surface_still_fits_the_budget_with_plan_survey():
    total = m.check_budget()  # raises BudgetError when over
    assert total <= m.BUDGET
    tools = asyncio.run(m.mcp.list_tools())
    names = {t.name for t in tools}
    assert "plan_survey" in names
    survey_tool = next(t for t in tools if t.name == "plan_survey")
    assert m.tool_footprint(survey_tool) < 350  # name + description + schema stay small
