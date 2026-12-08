"""Parse system maps (Phase 3, the system layer): `system.load(plan)` reads the map the
plan's `system:` frontmatter names (or `System.md` beside the plan) into components with
`id`, `title`, `code` globs, `host`, `service` and `decisions` links, using the plan
model's node rules; `System.component_of(path)` maps a repo path to its components
(overlapping globs claim all of them); `System.coverage(files)` says which of the repo's
files no component claims; and `service.view` adds `system: {components, coverage}` when a
map exists and nothing when it doesn't. The map is read, never written back.
"""
import os
import shutil
import subprocess
from pathlib import Path

from plangraph import model, service, system

FIX = Path(__file__).parent / "fixtures" / "vault"
P = "Projects/Demo/Plan.md"

MAP_A = """---
type: system
---
# Demo system map

### Engine
id:: engine
kind:: component
code:: plangraph/model.py, src/api.py

### Web surface
id:: web
kind:: component
code:: web/src
host:: home network
service:: demo-web
decisions:: [[Projects/Demo/Rules]]

### Shared code
id:: shared
kind:: component
code:: src/*.py
"""

MAP_B = """---
type: system
repo: /elsewhere
---
# Other map

### One
id:: one
kind:: component
code:: a.py
"""

REPO_FILES = ["plangraph/model.py", "src/api.py", "src/util.py", "web/src/app.tsx", "docs/notes.md"]


def make_vault(tmp_path, name="vault"):
    v = tmp_path / name
    shutil.copytree(FIX, v)
    return v


def write(v, rel, text):
    p = v / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text)


def make_repo(tmp_path, files, name="repo"):
    repo = tmp_path / name
    repo.mkdir()
    env = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t",
           "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"}
    g = lambda *a: subprocess.run(["git", "-C", str(repo), *a], check=True,  # noqa: E731
                                  capture_output=True, text=True, env=env)
    g("init", "-q")
    for f in files:
        p = repo / f
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("x")
    g("add", "-A")
    g("commit", "-q", "-m", "init")
    return str(repo)


def load(v, p=P):
    return system.load(model.load_plan(v, p))


# ------------------------------------------------------------------ load() -----------------

def test_plan_without_map_loads_none(tmp_path, monkeypatch):
    v = make_vault(tmp_path)
    monkeypatch.setattr(service, "VAULT", v)
    assert load(v) is None  # no system: frontmatter and no System.md beside the plan


def test_frontmatter_naming_a_missing_map_loads_none(tmp_path, monkeypatch):
    v = make_vault(tmp_path)
    monkeypatch.setattr(service, "VAULT", v)
    write(v, "Projects/Demo/Ghosted.md", "---\ntype: plan\nsystem: Projects/Demo/Ghost.md\n---\n# Ghosted\n\n## Task\nid:: task\n")
    assert load(v, "Projects/Demo/Ghosted.md") is None


def test_default_system_md_beside_the_plan(tmp_path, monkeypatch):
    v = make_vault(tmp_path)
    monkeypatch.setattr(service, "VAULT", v)
    repo = make_repo(tmp_path, REPO_FILES)
    write(v, "Projects/Demo/Mapped.md", f"---\ntype: plan\nrepo: {repo}\n---\n# Mapped\n\n## Task\nid:: task\ncode:: src/api.py\n")
    write(v, "Projects/Demo/System.md", MAP_A)
    s = load(v, "Projects/Demo/Mapped.md")
    assert s is not None
    assert s.path == "Projects/Demo/System.md"
    assert s.repo == repo  # the map has no repo: of its own: the plan's repo applies
    assert [c.id for c in s.components] == ["engine", "web", "shared"]
    eng, web, shared = s.components
    assert eng.title == "Engine" and eng.code == ["plangraph/model.py", "src/api.py"]
    assert eng.host == "" and eng.service == "" and eng.decisions == []
    assert web.host == "home network" and web.service == "demo-web"
    assert web.decisions == ["[[Projects/Demo/Rules]]"]
    assert shared.code == ["src/*.py"]


def test_system_frontmatter_names_the_map_by_path_and_by_link(tmp_path, monkeypatch):
    v = make_vault(tmp_path)
    monkeypatch.setattr(service, "VAULT", v)
    repo = make_repo(tmp_path, REPO_FILES)
    write(v, "Projects/Demo/Other.md", MAP_B)
    write(v, "Projects/Demo/Named.md", f"---\ntype: plan\nrepo: {repo}\nsystem: Projects/Demo/Other.md\n---\n# Named\n\n## Task\nid:: task\n")
    write(v, "Projects/Demo/Linked.md", f"---\ntype: plan\nrepo: {repo}\nsystem: [[Projects/Demo/Other]]\n---\n# Linked\n\n## Task\nid:: task\n")
    by_path = load(v, "Projects/Demo/Named.md")
    by_link = load(v, "Projects/Demo/Linked.md")
    assert by_path is not None and by_link is not None
    assert by_path.path == by_link.path == "Projects/Demo/Other.md"
    # the map's own repo: frontmatter wins
    assert by_path.repo == "/elsewhere"
    assert [c.id for c in by_path.components] == ["one"]


def test_load_never_writes_to_the_map(tmp_path, monkeypatch):
    v = make_vault(tmp_path)
    monkeypatch.setattr(service, "VAULT", v)
    write(v, "Projects/Demo/System.md", MAP_A)
    p = v / "Projects/Demo/System.md"
    before = (p.stat().st_mtime_ns, p.read_bytes())
    for _ in range(3):
        assert load(v) is not None
    assert (p.stat().st_mtime_ns, p.read_bytes()) == before


def test_broken_map_loads_none(tmp_path, monkeypatch):
    # a map that is not valid UTF-8 (or otherwise does not parse) is treated as no map —
    # it must not raise out of load, and the plan's view must survive it
    v = make_vault(tmp_path)
    monkeypatch.setattr(service, "VAULT", v)
    (v / "Projects" / "Demo" / "System.md").write_bytes(b"# Map\n\xff\xfe\x00 broken\n")
    assert load(v) is None
    d = service.view(P, overlays=False)
    assert "system" not in d


def test_parse_reuses_the_models_node_rules(tmp_path, monkeypatch):
    # a section without kind:: but with an explicit id and code:: is a component; a section
    # that carries status:: (a plan task) is never one
    v = make_vault(tmp_path)
    monkeypatch.setattr(service, "VAULT", v)
    write(v, "Projects/Demo/System.md", """# Map
### Plain
id:: plain
code:: a.py

### Taskish
id:: taskish
kind:: component
status:: active
code:: b.py
""")
    s = load(v)
    assert s is not None
    assert [c.id for c in s.components] == ["plain"]


# ---------------------------------------------------------- component_of() -----------------

def _sys(tmp_path, monkeypatch):
    v = make_vault(tmp_path)
    monkeypatch.setattr(service, "VAULT", v)
    write(v, "Projects/Demo/System.md", MAP_A)
    s = load(v)
    assert s is not None
    return s


def test_component_of_exact_prefix_and_glob(tmp_path, monkeypatch):
    s = _sys(tmp_path, monkeypatch)
    assert s.component_of("plangraph/model.py") == ["engine"]          # exact file
    assert s.component_of("web/src/app.tsx") == ["web"]                # directory prefix
    assert s.component_of("src/util.py") == ["shared"]                 # fnmatch glob
    assert s.component_of("docs/notes.md") == []


def test_overlapping_globs_return_both_components(tmp_path, monkeypatch):
    s = _sys(tmp_path, monkeypatch)
    assert s.component_of("src/api.py") == ["engine", "shared"]  # claimed by both, in map order


def test_a_path_matching_two_globs_of_one_component_is_listed_once(tmp_path):
    s = system.System(path="m.md", components=[
        system.Component(id="x", title="X", code=["a.py", "a/*.py"])])
    assert s.component_of("a.py") == ["x"]


# ---------------------------------------------------------------- coverage ------------------

def test_coverage_counts_claimed_and_unclaimed(tmp_path, monkeypatch):
    s = _sys(tmp_path, monkeypatch)
    cov = s.coverage(REPO_FILES)
    assert cov["files"] == 5
    assert cov["claimed"] == 4
    assert cov["unclaimed"] == ["docs/notes.md"]
    # src/api.py is claimed by engine AND shared: counted once per component, once claimed
    assert cov["per_component"] == {"engine": 2, "web": 1, "shared": 2}


def test_repo_files_lists_tracked_files_only(tmp_path):
    repo = make_repo(tmp_path, ["a.py"])
    (Path(repo) / "untracked.py").write_text("x")
    assert system.repo_files(repo) == ["a.py"]
    assert system.repo_files(str(tmp_path / "missing")) is None
    assert system.repo_files("") is None
    assert system.repo_files(None) is None


# --------------------------------------------------------------- service.view ---------------

def test_view_adds_system_with_coverage(tmp_path, monkeypatch):
    v = make_vault(tmp_path)
    monkeypatch.setattr(service, "VAULT", v)
    repo = make_repo(tmp_path, REPO_FILES)
    write(v, "Projects/Demo/Mapped.md", f"---\ntype: plan\nrepo: {repo}\n---\n# Mapped\n\n## Task\nid:: task\ncode:: src/api.py\n")
    write(v, "Projects/Demo/System.md", MAP_A)
    d = service.view("Projects/Demo/Mapped.md", overlays=False)
    assert "system" in d
    assert [c["id"] for c in d["system"]["components"]] == ["engine", "web", "shared"]
    for c in d["system"]["components"]:
        assert set(c) == {"id", "title", "code", "host", "service", "decisions"}
    assert d["system"]["coverage"] == {"files": 5, "claimed": 4, "unclaimed": ["docs/notes.md"],
                                       "per_component": {"engine": 2, "web": 1, "shared": 2}}


def test_view_without_repo_reports_components_with_no_coverage(tmp_path, monkeypatch):
    v = make_vault(tmp_path)
    monkeypatch.setattr(service, "VAULT", v)
    write(v, "Projects/Demo/System.md", MAP_A)
    d = service.view(P, overlays=False)  # the fixture plan has no repo: in frontmatter
    assert [c["id"] for c in d["system"]["components"]] == ["engine", "web", "shared"]
    assert d["system"]["coverage"] is None


def test_view_without_a_map_has_no_system_key_at_all(tmp_path, monkeypatch):
    v = make_vault(tmp_path)
    monkeypatch.setattr(service, "VAULT", v)
    d = service.view(P, overlays=False)  # no System.md beside the plan
    assert "system" not in d


def test_view_measures_coverage_against_the_maps_repo_not_the_plans(tmp_path, monkeypatch):
    # the map's own repo: wins: its code:: globs are measured against the map's repo's
    # files, even when the plan names a different repo
    v = make_vault(tmp_path)
    monkeypatch.setattr(service, "VAULT", v)
    map_repo = make_repo(tmp_path, ["plangraph/model.py", "src/api.py", "docs/notes.md"], name="maprepo")
    plan_repo = make_repo(tmp_path, ["src/util.py"], name="planrepo")
    write(v, "Projects/Demo/MapRepo.md", f"---\ntype: plan\nrepo: {plan_repo}\n---\n# MapRepo\n\n## Task\nid:: task\n")
    write(v, "Projects/Demo/System.md", f"""---
type: system
repo: {map_repo}
---
# Map

### Engine
id:: engine
kind:: component
code:: src/api.py, plangraph/
""")
    cov = service.view("Projects/Demo/MapRepo.md", overlays=False)["system"]["coverage"]
    assert cov is not None
    assert cov["files"] == 3 and cov["claimed"] == 2
    assert cov["unclaimed"] == ["docs/notes.md"]
    assert cov["per_component"] == {"engine": 2}


def test_view_with_map_repo_and_no_plan_repo_computes_coverage(tmp_path, monkeypatch):
    # repro of round-1: a map with repo: and a plan with none — coverage is computed from
    # the map's repo, not None (the plan's repo: used to be the only source)
    v = make_vault(tmp_path)
    monkeypatch.setattr(service, "VAULT", v)
    map_repo = make_repo(tmp_path, ["a.py", "b.py"], name="maprepo")
    write(v, "Projects/Demo/MapOnly.md", "---\ntype: plan\n---\n# MapOnly\n\n## Task\nid:: task\n")
    write(v, "Projects/Demo/System.md", f"""---
type: system
repo: {map_repo}
---
# Map

### One
id:: one
kind:: component
code:: a.py
""")
    cov = service.view("Projects/Demo/MapOnly.md", overlays=False)["system"]["coverage"]
    assert cov == {"files": 2, "claimed": 1, "unclaimed": ["b.py"], "per_component": {"one": 1}}
