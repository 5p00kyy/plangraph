"""The survey pack (Phase 3, the system layer): `plangraph survey <plan> [--goal --budget]`
prints, within a character budget and with no model call, the components a goal or the
plan's open anchors touch — each with its files, hub files (Graphify degree),
cross-component edges, 30-day Git churn, open and recent tasks and its binding
decisions — plus the plan's open anchors, binding decisions and proving commands.
A plan with no map still gets anchors, churn and decisions, and says the map is
missing. Tests run over a scratch vault, a scratch git repo with dated commits and a
faked Graphify cache — never a live vault or a live cache.
"""
import json
import os
import subprocess
from datetime import datetime, timedelta

import pytest

from plangraph import cli, model, overlays, service, survey

P = "Projects/Demo/Survey.md"
NOMAP_P = "Projects/Demo/Bare.md"

PLAN = """---
type: plan
repo: {repo}
test: env -u VIRTUAL_ENV PYTHONPATH=. .venv/bin/python -m pytest -q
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
size:: M
code:: src/api.py

### Land the model
id:: model-task
status:: done
code:: src/model.py
"""

NOMAP_PLAN = """---
type: plan
repo: {repo}
test: .venv/bin/python -m pytest -q
---
# Bare plan

## Decisions

### Pick a format
id:: fmt
kind:: decision
status:: done
option:: a
option:: b
answer:: pick the map format (Alice, 2026-11-15)

## Phase 1

### Write the survey
id:: api-task
status:: active
code:: src/api.py

### A note no component claims
id:: doc-task
status:: next
new:: docs/notes.md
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
decisions:: [[Projects/Demo/Rules]]
"""

MULTI_NEW_PLAN = """---
type: plan
repo: {repo}
test: .venv/bin/python -m pytest -q
---
# Multi new plan

### Create the api and notes
id:: api-task
status:: active
new:: src/api.py, docs/notes.md

### Create the engine file and extra notes
id:: model-task
status:: next
new:: [src/model.py, "docs/extra.md"]
"""

RULES = """---
type: design
---
# Rules

## Pick one
id:: pick
kind:: decision
status:: done
option:: a
option:: b
answer:: pick b (Alice, 2026-11-15)
"""

GHOST_MAP = MAP.replace("[[Projects/Demo/Rules]]", "[[Projects/Demo/Ghost]]")

AGENTS = "# demo repo rules\n\n- Run the tests with `.venv/bin/python -m pytest -q` before reporting.\n- No live vault in tests.\n"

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


def write(v, rel, text):
    p = v / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text)


def make_vault(tmp_path, monkeypatch, plan_text=P, map_text=MAP):
    v = tmp_path / "vault"
    v.mkdir()
    (v / ".plangraph-scratch").touch()
    monkeypatch.setattr(service, "VAULT", v)
    return v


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
    (repo / "docs").mkdir()
    (repo / "docs" / "notes.md").write_text("x")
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


def seed_cache(tmp_path, repo, monkeypatch, graph=None):
    """A fake Graphify cache for `repo` pinned to its HEAD (fresh, not stale)."""
    cache = tmp_path / "cache"
    monkeypatch.setattr(overlays, "GRAPHIFY_CACHE", cache)
    out = cache / overlays.cache_key(repo) / "graphify-out"
    out.mkdir(parents=True)
    (out / "graph.json").write_text(json.dumps(graph if graph is not None else GRAPH))
    (out / "plangraph-rev.json").write_text(json.dumps(
        {"rev": head_of(repo), "dirty": False, "built": datetime.now().isoformat()}))
    return out / "graph.json"


def packed(v, p=P, goal="", budget=survey.DEFAULT_BUDGET):
    return survey.pack(model.load_plan(v, p), goal, budget)


# ----------------------------------------------------------------- the map case ----

def test_pack_shows_touched_components_with_hubs_edges_churn_tasks_and_decisions(tmp_path, monkeypatch):
    v = make_vault(tmp_path, monkeypatch)
    repo = make_repo(tmp_path)
    seed_cache(tmp_path, repo, monkeypatch)
    write(v, P, PLAN.format(repo=repo))
    write(v, "Projects/Demo/System.md", MAP.format(repo=repo))
    write(v, "Projects/Demo/Rules.md", RULES)

    text = packed(v, goal="build the api and model")

    assert text.startswith(f"Survey: {P}: Survey plan")
    assert f"repo: {repo}" in text
    assert "System map: Projects/Demo/System.md: 2 components, 2/4 files claimed" in text
    # goal words (api, model) and the open anchor (src/api.py) both land in the map
    assert "Touched: Engine, API" in text

    for section in ("## Engine (engine)", "## API (api)"):
        assert section in text
    # hub files ranked by Graphify degree
    assert "hubs: src/api.py (degree 2)" in text
    assert "hubs: src/model.py (degree 2)" in text
    # cross-component edges, directional, only the component's own end
    api = text.split("## API (api)")[1].split("\n\n")[0]
    assert "edges: ← engine (calls, 1), → engine (imports, 1)" in api

    # 30-day churn: the fresh commit touched src/api.py, the 45-day-old one did not
    assert "churn: 1 commit in the last 30 days" in text
    engine = text.split("## Engine (engine)")[1].split("\n\n")[0]
    assert "churn: 0 commits in the last 30 days" in engine

    # open vs recent tasks on the component
    assert "open: api-task (active)" in text
    assert "recent: model-task (done)" in engine

    # the component's binding decision, resolved through its decisions:: link
    assert "decisions: [[Projects/Demo/Rules]]: Pick one: pick b (Alice, 2026-11-15)" in text

    # plan-level binding decisions with their answers
    assert "## Decisions (binding)" in text
    assert "- Pick the map format: System.md beside the plan (Alice, 2026-11-15 19:07)" in text

    # the repo's proving commands: the plan's test: line and the pytest line of AGENTS.md
    assert "## Proving commands" in text
    assert "plan test: env -u VIRTUAL_ENV PYTHONPATH=. .venv/bin/python -m pytest -q" in text
    assert ".venv/bin/python -m pytest -q" in text.split("AGENTS.md:")[1]

    assert len(text) <= survey.DEFAULT_BUDGET
    # deterministic: no model call, same input gives the same pack
    assert survey.pack(model.load_plan(v, P), "build the api and model") == text


def test_goal_matching_is_word_based_and_deterministic():
    assert survey._goal_hits("rewrite the planner profile", {"planning", "suggest"})
    assert survey._goal_hits("touch the model layer", {"model"})
    assert not survey._goal_hits("add tea", {"planning"})
    # file stems, not directory names
    assert survey._stem_tokens("Planning help", ["plangraph/suggest.py", "web/e2e"]) == \
        {"planning", "help", "suggest", "e2e"}


def test_open_anchors_touch_their_components_even_without_goal_words(tmp_path, monkeypatch):
    v = make_vault(tmp_path, monkeypatch)
    repo = make_repo(tmp_path)
    seed_cache(tmp_path, repo, monkeypatch)
    write(v, P, PLAN.format(repo=repo))
    write(v, "Projects/Demo/System.md", MAP.format(repo=repo))

    # a goal that matches nothing: the open anchor src/api.py still touches API
    assert "Touched: API" in packed(v, goal="zzz qqq")
    # no goal at all: same, anchors only
    assert "Touched: API" in packed(v)


def test_new_comma_lists_split_into_one_anchor_per_file(tmp_path, monkeypatch):
    """`new` is not a LIST_FIELD, so `new:: a, b` arrives as one string — the pack must
    split it (like gaps._new_entries), dedupe against code::, and let each entry touch
    its component instead of becoming one bogus anchor."""
    assert survey._new_entries("a.py, b.py") == ["a.py", "b.py"]
    assert survey._new_entries('[a.py, "b.py"]') == ["a.py", "b.py"]
    assert survey._new_entries("") == []

    v = make_vault(tmp_path, monkeypatch)
    repo = make_repo(tmp_path)
    seed_cache(tmp_path, repo, monkeypatch)
    write(v, P, MULTI_NEW_PLAN.format(repo=repo))
    write(v, "Projects/Demo/System.md", MAP.format(repo=repo))

    # no goal words: the anchors alone must do the touching
    text = packed(v, goal="zzz qqq")

    # the claimed entries (split out of the new:: lists) touch their components
    assert "Touched: Engine, API" in text
    # the bogus one-string anchors are gone: each file is its own anchor
    assert "src/api.py, docs/notes.md" not in text
    assert "src/model.py, docs/extra.md" not in text
    # a claimed entry never appears under the unclaimed anchors
    assert "src/api.py (api-task" not in text
    # the unclaimed entries each appear on their own line, with their churn
    assert "- docs/notes.md (api-task, 0 commits in 30 days)" in text
    assert "- docs/extra.md (model-task, 0 commits in 30 days)" in text


def test_unresolvable_decision_link_says_link_not_found(tmp_path, monkeypatch):
    v = make_vault(tmp_path, monkeypatch, map_text=GHOST_MAP)
    repo = make_repo(tmp_path)
    seed_cache(tmp_path, repo, monkeypatch)
    write(v, P, PLAN.format(repo=repo))
    write(v, "Projects/Demo/System.md", GHOST_MAP.format(repo=repo))
    text = packed(v, goal="api")
    assert "decisions: [[Projects/Demo/Ghost]] (link not found)" in text


# ------------------------------------------------------------ graph unavailable ----

def test_pack_says_when_the_graph_is_stale_and_drops_hubs_and_edges(tmp_path, monkeypatch):
    """A stale cache (HEAD moved past the pinned rev) must be said, not silenced:
    one line on the map section, no hubs:/edges: lines, the rest of the pack intact."""
    v = make_vault(tmp_path, monkeypatch)
    repo = make_repo(tmp_path)
    seed_cache(tmp_path, repo, monkeypatch)
    write(v, P, PLAN.format(repo=repo))
    write(v, "Projects/Demo/System.md", MAP.format(repo=repo))
    write(v, "Projects/Demo/Rules.md", RULES)

    # advance HEAD past the rev the cache was pinned to (an empty commit: no files change)
    env = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t",
           "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"}
    subprocess.run(["git", "-C", repo, "commit", "-q", "--allow-empty", "-m", "move head"],
                   check=True, capture_output=True, env=env)

    text = packed(v, goal="build the api and model")
    assert "graph: graph stale; hubs and edges unavailable" in text
    assert "hubs:" not in text
    assert "edges:" not in text
    # the rest of the pack still renders: touching, churn, decisions, proving
    assert "Touched: Engine, API" in text
    assert "churn: 1 commit in the last 30 days" in text
    assert "## Decisions (binding)" in text
    assert "## Proving commands" in text


def test_pack_says_when_there_is_no_graph_in_the_cache(tmp_path, monkeypatch):
    v = make_vault(tmp_path, monkeypatch)
    repo = make_repo(tmp_path)
    monkeypatch.setattr(overlays, "GRAPHIFY_CACHE", tmp_path / "empty-cache")
    write(v, P, PLAN.format(repo=repo))
    write(v, "Projects/Demo/System.md", MAP.format(repo=repo))

    text = packed(v, goal="build the api and model")
    assert "graph: no graph in cache; run refresh; hubs and edges unavailable" in text
    assert "hubs:" not in text
    assert "Touched: Engine, API" in text


# ---------------------------------------------------------------- no-map case -----

def test_pack_without_map_still_prints_anchors_churn_and_decisions_and_says_missing(tmp_path, monkeypatch):
    v = make_vault(tmp_path, monkeypatch)
    repo = make_repo(tmp_path)
    seed_cache(tmp_path, repo, monkeypatch)
    write(v, NOMAP_P, NOMAP_PLAN.format(repo=repo))  # no System.md beside it

    text = packed(v, NOMAP_P)

    assert "System map: missing, no System.md beside the plan and no system: frontmatter" in text
    assert "Touched:" not in text
    # the plan's open anchors, with their churn (src/api.py: the fresh commit)
    assert "## Open anchors" in text
    assert "- src/api.py (api-task, 1 commit in 30 days)" in text
    assert "- docs/notes.md (doc-task, 0 commits in 30 days)" in text
    # and its decisions and proving commands
    assert "## Decisions (binding)" in text
    assert "- Pick a format: pick the map format (Alice, 2026-11-15)" in text
    assert "## Proving commands" in text
    assert "plan test: .venv/bin/python -m pytest -q" in text
    assert len(text) <= survey.DEFAULT_BUDGET


def test_pack_without_map_and_without_repo_stays_plain(tmp_path, monkeypatch):
    v = make_vault(tmp_path, monkeypatch)
    write(v, NOMAP_P, NOMAP_PLAN.format(repo=""))
    text = packed(v, NOMAP_P)
    assert "repo: -" in text
    assert "- src/api.py (api-task)" in text      # no churn available: no count
    assert "AGENTS.md: (no repo named)" in text


# ------------------------------------------------------------------- the budget ---

def test_budget_is_respected_by_rendering_coarser_and_hard_cutting(tmp_path, monkeypatch):
    v = make_vault(tmp_path, monkeypatch)
    repo = make_repo(tmp_path)
    seed_cache(tmp_path, repo, monkeypatch)
    write(v, P, PLAN.format(repo=repo))
    write(v, "Projects/Demo/System.md", MAP.format(repo=repo))
    write(v, "Projects/Demo/Rules.md", RULES)

    for budget in (4000, 2000, 800, 300, 100):
        text = packed(v, goal="build the api and model", budget=budget)
        assert len(text) <= budget, (budget, len(text))
        assert text.startswith(f"Survey: {P}:")

    # a budget shorter than the header hard-cuts to exactly the budget
    tiny = packed(v, goal="build the api and model", budget=20)
    assert len(tiny) <= 20

    # at a comfortable budget the full detail survives; at a small one it is trimmed
    full = packed(v, goal="build the api and model")
    small = packed(v, goal="build the api and model", budget=600)
    assert "hubs:" in full and "recent:" in full
    assert "recent:" not in small
    assert "## Decisions (binding)" in small


def test_a_tiny_budget_still_names_the_map_and_decisions(tmp_path, monkeypatch):
    v = make_vault(tmp_path, monkeypatch)
    repo = make_repo(tmp_path)
    seed_cache(tmp_path, repo, monkeypatch)
    write(v, P, PLAN.format(repo=repo))
    write(v, "Projects/Demo/System.md", MAP.format(repo=repo))
    text = packed(v, budget=200 + len(repo))   # the pack names the repo's path, and a temp folder's can be long
    assert "System map:" in text
    assert "## Decisions (binding)" in text


# ---------------------------------------------------------------------- the CLI ---

def test_cli_survey_prints_the_pack_within_budget(tmp_path, monkeypatch, capsys):
    v = make_vault(tmp_path, monkeypatch)
    repo = make_repo(tmp_path)
    seed_cache(tmp_path, repo, monkeypatch)
    write(v, P, PLAN.format(repo=repo))
    write(v, "Projects/Demo/System.md", MAP.format(repo=repo))
    write(v, "Projects/Demo/Rules.md", RULES)

    code = cli.main(["survey", P, "--goal", "build the api and model"])
    out = capsys.readouterr().out
    assert code == 0
    assert out.startswith(f"Survey: {P}: Survey plan")
    assert "Touched: Engine, API" in out
    assert "Traceback" not in out

    code = cli.main(["survey", P, "--goal", "api", "--budget", "500"])
    out = capsys.readouterr().out
    assert code == 0 and len(out.rstrip("\n")) <= 500


def test_cli_survey_on_a_missing_plan_prints_error_and_exits_1(tmp_path, monkeypatch, capsys):
    v = make_vault(tmp_path, monkeypatch)
    code = cli.main(["survey", "nope.md"])
    out = capsys.readouterr().out
    assert code == 1
    assert out.startswith("ERROR: ") and "Traceback" not in out


def test_cli_survey_help_lists_the_flags(capsys):
    with pytest.raises(SystemExit):
        cli.main(["survey", "--help"])
    out = capsys.readouterr().out
    assert "--goal" in out and "--budget" in out
