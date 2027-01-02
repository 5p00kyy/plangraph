"""A plan carrying `role::` opens in the previous release and round-trips byte-identically.

Roles added no plan syntax: `role::` is an unknown `key:: value` line to model.py, which keeps every
field it does not know. This fixture pins that down: a plan naming a known role (`role:: designer`),
one naming a role nobody has (`role:: gone`) and one naming no role at all, opened by the release
before this one and written back, comes back byte for byte -- role:: lines and all, including one
written after the node's accept:: lines.

model.py has no writer of its own, so the write half goes through the engine's writer (ops), which
starts from the text the parser read: the previous release's `load_plan` is installed as the parser,
so that release's own reading code carries the fixture into the write. With no release tag reachable
(a shallow CI checkout) that half skips with the reason; the current-model half always runs.
"""
from __future__ import annotations

import importlib.util
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from plangraph import model, ops

ROOT = Path(__file__).parent.parent
FIXTURE = Path(__file__).parent / "fixtures" / "roles_plan.md"
DEMO = Path(__file__).parent / "fixtures" / "vault" / "Projects" / "Demo" / "Plan.md"
PLAN = "Projects/Demo/Roles.md"
# the fixture's three tasks: (id, the role it names -- "" when it names none)
TASKS = (("sketch", "designer"), ("code", "gone"), ("ship", ""))
ROLES = [role for _nid, role in TASKS]


def fixture_text() -> str:
    return FIXTURE.read_text(encoding="utf-8")


def vault_with_fixture(tmp_path) -> Path:
    """The fixture in a vault of its own: the write half must never touch the fixture in the repo."""
    d = tmp_path / "vault"
    (d / PLAN).parent.mkdir(parents=True, exist_ok=True)
    (d / PLAN).write_text(fixture_text(), encoding="utf-8")
    (d / ".plangraph-scratch").write_text("")
    return d


def write_back(vault: Path, parser=None, monkeypatch=None) -> str:
    """The engine's write path over the fixture, as one no-op edit: setting a node's accept:: and
    role:: to what they already say changes nothing, so whatever the writer does to the rest of the
    file -- dropping or moving an unknown `role::` line -- shows up as different bytes.

    `parser` is a model module (the previous release's) installed as the engine's parser, so that
    release reads the fixture and the engine writes back what it read.
    """
    if parser is not None:
        assert monkeypatch is not None, "installing a parser needs the monkeypatch fixture"
        monkeypatch.setattr(ops, "load_plan", parser.load_plan)
    ops.apply_ops(vault, PLAN, [
        {"op": "set", "node": "sketch", "field": "accept",
         "value": ["the screens exist", "the buttons line up"]},
        {"op": "set", "node": "sketch", "field": "role", "value": "designer"},
    ])
    return (vault / PLAN).read_text(encoding="utf-8")


def previous_model(tmp_path):
    """The previous release's model.py as a module, or a skip naming why it can't be reached."""
    if not shutil.which("git"):
        pytest.skip("no git here: cannot read the previous release's plangraph/model.py")
    tag = subprocess.run(["git", "describe", "--tags", "--abbrev=0"], cwd=ROOT, capture_output=True, text=True)
    if tag.returncode != 0 or not tag.stdout.strip():
        pytest.skip("no release tag reachable from HEAD (a shallow CI checkout?): "
                    f"git describe --tags --abbrev=0 said {tag.stderr.strip() or tag.stdout.strip() or 'nothing'}")
    tag = tag.stdout.strip()
    src = subprocess.run(["git", "show", f"{tag}:plangraph/model.py"], cwd=ROOT, capture_output=True, text=True)
    if src.returncode != 0:
        pytest.skip(f"{tag} has no plangraph/model.py (a shallow CI checkout?): {src.stderr.strip()}")
    path = tmp_path / "previous_model.py"
    path.write_text(src.stdout, encoding="utf-8")
    spec = importlib.util.spec_from_file_location("plangraph._previous_model", path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    # dataclasses resolve a class's string annotations through sys.modules[cls.__module__], so the
    # module has to be registered before it runs. Its name sits inside the package because model.py
    # imports a neighbour lazily (`from . import localnotes`) from 0.5 on.
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


def roles_read(plan) -> list[str]:
    return [plan.nodes[nid].f("role") for nid, _role in TASKS]


# ---- 1. the previous release -------------------------------------------------------------------

def test_the_previous_release_reads_the_plan_and_writes_it_back_unchanged(tmp_path, monkeypatch):
    old = previous_model(tmp_path)
    vault = vault_with_fixture(tmp_path)

    plan = old.load_plan(vault, PLAN)                       # the previous release reads the fixture
    assert roles_read(plan) == ROLES
    assert plan.files[PLAN] == fixture_text()               # read verbatim: an unknown field is kept

    text = write_back(vault, old, monkeypatch)              # ... and written back the same way
    assert text == fixture_text()
    assert "role:: designer\n" in text and "role:: gone\n" in text


# ---- 2. the current model ----------------------------------------------------------------------

def test_the_current_model_round_trips_the_fixture_byte_identically(tmp_path):
    vault = vault_with_fixture(tmp_path)

    plan = model.load_plan(vault, PLAN)
    assert roles_read(plan) == ROLES

    text = write_back(vault)
    assert text == fixture_text()
    assert "role:: designer\n" in text and "role:: gone\n" in text


# ---- 3. no new frontmatter key ------------------------------------------------------------------

def test_roles_need_no_new_frontmatter_key():
    fixture_meta, _start = model.split_frontmatter(fixture_text())
    existing_meta, _start = model.split_frontmatter(DEMO.read_text(encoding="utf-8"))
    assert fixture_meta, "the fixture has no frontmatter to compare"
    assert set(fixture_meta) <= set(existing_meta), (
        f"the roles fixture adds frontmatter key(s) {sorted(set(fixture_meta) - set(existing_meta))} "
        f"that the plan fixture {DEMO.name} does not use")


# ---- the adversarial case -----------------------------------------------------------------------

def test_a_role_line_after_accept_lines_stays_in_place(tmp_path):
    """The adversarial case: `role:: designer` is written after the node's accept:: lines, and the
    write path re-sets both fields without the role:: line moving."""
    vault = vault_with_fixture(tmp_path)
    before = fixture_text().split("\n")
    at = before.index("role:: designer")
    assert before[at - 2].startswith("accept:: ") and before[at - 1].startswith("accept:: ")

    after = write_back(vault).split("\n")
    assert after.index("role:: designer") == at
    assert after[at - 2:at + 1] == ["accept:: the screens exist", "accept:: the buttons line up",
                                    "role:: designer"]
