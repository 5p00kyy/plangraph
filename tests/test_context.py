"""Context packs from the code graph: for each owned file, what it calls and who calls it
(with signatures), plus the tests to keep green. The pack renders into the brief under the
brief budget — a worker starts from it instead of touring the repo.
"""
import json
import subprocess
from pathlib import Path

import pytest

from plangraph import context as cpack
from plangraph import overlays as ov
from plangraph import service

FILES = {
    "core/engine.py": '"""Engine."""\nfrom core import mathx\n\n\ndef start(ticks: int = 10) -> None:\n'
                      "    pass\n\n\ndef step(tick: int) -> int:\n    return mathx.add(tick, 1)\n",
    "core/mathx.py": '"""Tiny math."""\n\n\ndef add(a: int, b: int) -> int:\n    return a + b\n\n\n'
                     "def mul(a: int, b: int) -> int:\n    return a * b\n",
    "ui/hud.py": "from core import engine\n\n\ndef render(eng) -> str:\n    engine.start()\n"
                 "    return str(engine.step(1))\n",
    "tests/test_engine.py": "from core import engine\n\n\ndef test_start():\n    engine.start()\n",
    "tests/test_mathx.py": "from core import mathx\n\n\ndef test_add():\n    assert mathx.add(1, 2) == 3\n",
    "stray/unrelated.py": "def mystery(x):\n    return x\n",
}

PLAN = """---
type: plan
repo: {repo}
workspace: dir:{repo}
brief_budget: {budget}
---
# Game
A tiny arcade game.

## Engine
id:: engine
code:: core/engine.py
accept:: run: .venv/bin/python -m pytest -q tests/test_engine.py

Ship the engine.
"""

CONTRACT = ["## Goal", "## Done when", "## Owns (edit freely)", "## Callers to keep working",
            "## Rules", "## Stop and report if", "## Report"]


def git(cwd, *args):
    r = subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=True)
    assert r.returncode == 0, f"git {' '.join(args)}: {r.stderr}"
    return r.stdout.strip()


def build_graph() -> dict:
    """A graphify-shaped graph over FILES: file nodes, symbol nodes with source_location,
    calls/imports edges plus some 'contains' noise the pack must ignore."""
    def fid(f):
        return "f_" + f

    def sid(f, label):
        return f"{f}:{label}"

    syms = {
        "core/engine.py": [("start()", "L5"), ("step()", "L9")],
        "core/mathx.py": [("add()", "L4"), ("mul()", "L8")],
        "ui/hud.py": [("render()", "L4")],
        "tests/test_engine.py": [("test_start()", "L4")],
        "tests/test_mathx.py": [("test_add()", "L4")],
        "stray/unrelated.py": [("mystery()", "L1")],
    }
    nodes = [{"id": fid(f), "label": f.rsplit("/", 1)[-1], "file_type": "code",
              "source_file": f, "source_location": "L1"} for f in FILES]
    for f, ls in syms.items():
        nodes += [{"id": sid(f, l), "label": l, "file_type": "code", "source_file": f,
                   "source_location": loc, "_callable": True} for l, loc in ls]
    edges = []

    def edge(s, t, rel):
        edges.append({"source": s, "target": t, "relation": rel})

    for f, ls in syms.items():
        for l, _ in ls:
            edge(fid(f), sid(f, l), "contains")
    edge(sid("ui/hud.py", "render()"), sid("core/engine.py", "start()"), "calls")
    edge(sid("ui/hud.py", "render()"), sid("core/engine.py", "step()"), "calls")
    edge(sid("core/engine.py", "step()"), sid("core/mathx.py", "add()"), "calls")
    edge(sid("tests/test_engine.py", "test_start()"), sid("core/engine.py", "start()"), "calls")
    edge(sid("tests/test_mathx.py", "test_add()"), sid("core/mathx.py", "add()"), "calls")
    for a, b in [("core/engine.py", "core/mathx.py"), ("ui/hud.py", "core/engine.py"),
                 ("tests/test_engine.py", "core/engine.py"), ("tests/test_mathx.py", "core/mathx.py")]:
        edge(fid(a), fid(b), "imports")
    return {"nodes": nodes, "edges": edges}


@pytest.fixture()
def repo(tmp_path, monkeypatch):
    """A git repo matching FILES, with its pinned graph in a scratch Graphify cache."""
    r = tmp_path / "game"
    for f, text in FILES.items():
        p = r / f
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)
    git(r, "init", "-q", "-b", "main")
    git(r, "-c", "user.email=t@t", "-c", "user.name=t", "add", "-A")
    git(r, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "init")
    cache = tmp_path / "graphify-cache"
    monkeypatch.setattr(ov, "GRAPHIFY_CACHE", cache)
    out = cache / ov.cache_key(str(r)) / "graphify-out"
    out.mkdir(parents=True)
    (out / "graph.json").write_text(json.dumps(build_graph()))
    ov.write_rev_sidecar(str(r))
    ov._load_graph.cache_clear()
    cpack._graph.cache_clear()
    cpack._def_line.cache_clear()
    return r


@pytest.fixture()
def brief_env(tmp_path, monkeypatch):
    """The repo fixture plus a plan vault pointing at it."""
    r = tmp_path / "game"
    for f, text in FILES.items():
        p = r / f
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)
    git(r, "init", "-q", "-b", "main")
    git(r, "-c", "user.email=t@t", "-c", "user.name=t", "add", "-A")
    git(r, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "init")
    cache = tmp_path / "graphify-cache"
    monkeypatch.setattr(ov, "GRAPHIFY_CACHE", cache)
    out = cache / ov.cache_key(str(r)) / "graphify-out"
    out.mkdir(parents=True)
    (out / "graph.json").write_text(json.dumps(build_graph()))
    ov.write_rev_sidecar(str(r))
    ov._load_graph.cache_clear()
    cpack._graph.cache_clear()
    cpack._def_line.cache_clear()
    vault = tmp_path / "vault"
    (vault / "G").mkdir(parents=True)
    (vault / "G" / "Game.md").write_text(PLAN.format(repo=r, budget="100000"))
    monkeypatch.setattr(service, "VAULT", vault)
    monkeypatch.setattr(ov, "kanban_lookup", lambda ids: {})
    return service


def test_pack_lists_calls_callers_and_tests(repo):
    pk = cpack.pack(str(repo), ["core/engine.py"],
                    accept=["run: .venv/bin/python -m pytest -q tests/test_engine.py"])
    d = pk["files"]["core/engine.py"]
    assert set(d["calls"]) == {"core/mathx.py"} and "add()" in d["calls"]["core/mathx.py"]
    assert set(d["callers"]) == {"ui/hud.py"} and "render()" in d["callers"]["ui/hud.py"]
    assert d["tests"] == ["tests/test_engine.py"]   # test files: listed as tests, not as callers
    assert pk["unresolved"] == []
    assert pk["accept_tests"] == []                 # the accept test is already under tests


def test_pack_mathx_is_called_by_engine_not_its_tests(repo):
    pk = cpack.pack(str(repo), ["core/mathx.py"])
    d = pk["files"]["core/mathx.py"]
    assert d["calls"] == {}
    assert set(d["callers"]) == {"core/engine.py"} and "step()" in d["callers"]["core/engine.py"]
    assert d["tests"] == ["tests/test_mathx.py"]


def test_pack_rendered_with_signatures_and_rev_pin(repo):
    pk = cpack.pack(str(repo), ["core/engine.py"])
    text = "\n".join(cpack.render_pack(str(repo), pk))
    assert text.lstrip("\n").startswith("## Context pack (code graph @ ")
    assert "def add(a: int, b: int) -> int" in text       # real signature, read from the def line
    assert "def render(eng) -> str" in text
    assert "- tests to keep green: `tests/test_engine.py`" in text
    assert "No repo tour" in text


def test_pack_is_no_repo_tour(repo):
    text = "\n".join(cpack.render_pack(str(repo), cpack.pack(str(repo), ["core/engine.py"])))
    for gone in ("stray/", "unrelated", "mystery", "test_mathx"):
        assert gone not in text, gone
    for kept in ("core/engine.py", "core/mathx.py", "ui/hud.py"):
        assert kept in text, kept


def test_render_pack_short_uses_labels_and_drop_is_empty(repo):
    pk = cpack.pack(str(repo), ["core/engine.py"])
    short = "\n".join(cpack.render_pack(str(repo), pk, "short"))
    assert "render()" in short and "def render(eng) -> str" not in short
    assert cpack.render_pack(str(repo), pk, "drop") == []
    assert cpack.render_pack(str(repo), {}, "full") == []


def test_no_graph_means_empty_pack(tmp_path, monkeypatch):
    monkeypatch.setattr(ov, "GRAPHIFY_CACHE", tmp_path / "no-cache")
    cpack._graph.cache_clear()
    assert cpack.pack(str(tmp_path / "no-repo"), ["core/engine.py"]) == {}


def test_new_files_are_unresolved_and_card_tests_still_listed(repo):
    pk = cpack.pack(str(repo), ["new/thing.py"],
                    accept=["run: .venv/bin/python -m pytest -q tests/test_thing.py"])
    assert pk["unresolved"] == ["new/thing.py"] and pk["files"] == {}
    assert cpack.render_pack(str(repo), pk) == []        # nothing owned in the graph: contract carries it

    pk2 = cpack.pack(str(repo), ["core/engine.py", "new/thing.py"],
                     accept=["run: pytest -q tests/test_thing.py"])
    assert pk2["unresolved"] == ["new/thing.py"]
    assert pk2["accept_tests"] == ["tests/test_thing.py"]
    text = "\n".join(cpack.render_pack(str(repo), pk2))
    assert "Card tests (from Done when): `tests/test_thing.py`" in text
    assert "anchors not in the code graph" in text


def test_sig_falls_back_to_label_and_caps_apply(tmp_path, monkeypatch):
    """Seven synthetic callers of one owned symbol; no repo files exist, so signatures fall
    back to graph labels, and the listing caps at 8 (full) / 4 (short) per side."""
    cache = tmp_path / "cache"
    monkeypatch.setattr(ov, "GRAPHIFY_CACHE", cache)
    root = tmp_path / "x"
    nodes = [{"id": "o", "label": "owned.py", "file_type": "code", "source_file": "owned.py",
              "source_location": "L1"},
             {"id": "os", "label": "target()", "source_file": "owned.py", "source_location": "L3",
              "_callable": True}]
    for i in range(7):
        f = f"callers/caller_{i}.py"
        nodes += [{"id": f"c{i}", "label": f"caller_{i}.py", "file_type": "code", "source_file": f,
                   "source_location": "L1"},
                  {"id": f"cs{i}", "label": f"hit_{i}()", "source_file": f, "source_location": "L2",
                   "_callable": True}]
    edges = [{"source": f"cs{i}", "target": "os", "relation": "calls"} for i in range(7)]
    out = cache / ov.cache_key(str(root)) / "graphify-out"
    out.mkdir(parents=True)
    (out / "graph.json").write_text(json.dumps({"nodes": nodes, "edges": edges}))
    cpack._graph.cache_clear()
    cpack._def_line.cache_clear()
    pk = cpack.pack(str(root), ["owned.py"])
    full = "\n".join(cpack.render_pack(str(root), pk))
    assert full.count("hit_") == 7
    assert "hit_0()" in full                                  # label fallback (no file to read)
    assert "calls: none in the graph" in full
    assert full.splitlines()[1] == "## Context pack"           # no rev sidecar: no @ pin in the header
    short = cpack.render_pack(str(root), pk, "short")
    assert "\n".join(short).count("hit_") == cpack.SHORT_PER_SIDE
    assert "def " not in "\n".join(short)                      # short mode skips def lines


def test_brief_includes_pack_section(brief_env):
    b = brief_env.brief("G/Game.md", "engine")
    assert "## Context pack (code graph @" in b
    assert "def render(eng) -> str" in b
    assert "- tests to keep green: `tests/test_engine.py`" in b
    assert b.index("## Report") < b.index("## Context pack") < b.index("## Starting point")
    for m in CONTRACT:
        assert m in b, m


def test_brief_with_pack_stays_under_default_budget(brief_env):
    plan = brief_env.VAULT / "G" / "Game.md"
    plan.write_text(PLAN.format(repo=str(brief_env.VAULT.parent / "game"), budget="7000"))
    b = brief_env.brief("G/Game.md", "engine")
    assert len(b) <= 7000 and "## Context pack" in b


def test_pack_sheds_under_budget(brief_env, tmp_path, monkeypatch):
    """Walk the brief budget down: the pack renders full while it fits, then sheds entirely
    (the plain caller-file list in the contract keeps the information), never over the budget,
    never in a partial state. The short stage is covered at render level (test_render_pack_short)."""
    base = brief_env.VAULT / "G" / "Game.md"
    full = brief_env.brief("G/Game.md", "engine")
    assert "def render(eng) -> str" in full
    base.write_text(PLAN.format(repo=str(brief_env.VAULT.parent / "game"), budget="1"))
    floor = len(brief_env.brief("G/Game.md", "engine"))    # fully shed brief: contract + minimal starting point
    seen = {}
    for n in range(len(full), floor + 30, -5):
        base.write_text(PLAN.format(repo=str(brief_env.VAULT.parent / "game"), budget=str(n)))
        b = brief_env.brief("G/Game.md", "engine")
        stage = ("full" if "def render(eng) -> str" in b
                 else "short" if "## Context pack" in b and "render()" in b
                 else "gone" if "context pack dropped" in b and "## Context pack" not in b
                 else "???")
        assert stage != "???", f"budget {n}: neither full nor short pack: {b[-400:]}"
        assert len(b) <= n, f"budget {n}: brief is {len(b)}"
        seen.setdefault(stage, n)
    for want in ("full", "gone"):
        assert want in seen, seen
    assert seen["full"] > seen["gone"]                       # sheds, never regrows


def test_tiny_budget_keeps_contract_and_plain_caller_list(brief_env):
    base = brief_env.VAULT / "G" / "Game.md"
    base.write_text(PLAN.format(repo=str(brief_env.VAULT.parent / "game"), budget="800"))
    b = brief_env.brief("G/Game.md", "engine")
    for m in CONTRACT:
        assert m in b, m
    assert "## Context pack" not in b
    assert "context pack dropped" in b
    assert "Contract sections alone" in b


def test_stale_graph_is_flagged_in_header(repo):
    (repo / "core/engine.py").write_text(FILES["core/engine.py"] + "def later() -> None:\n    pass\n")
    git(repo, "add", "-A")
    git(repo, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "two")
    text = "\n".join(cpack.render_pack(str(repo), cpack.pack(str(repo), ["core/engine.py"])))
    assert "stale" in text
