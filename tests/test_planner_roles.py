"""plangraph 0.4 roles: the planner and the spec writer are given the live role list.

`plangraph/suggest.py` (the planner's prompt) and `plangraph/intake.py` (the spec writer's prompt)
both carry a ROLES block built from `settings.all_roles()` at call time, one line per role:
`name: purpose (max size S|M|L[, vision])`. The block is read live, never cached: a role the owner
saves after the module is imported is in the very next prompt, with no restart. The drafting
instruction (`intake.INSTRUCTION`) tells the model to give a task a `role` only from the listed names.
"""
import pytest

from plangraph import intake, model, service, settings, suggest

PLAN = "Roles/Planner.md"
PLAN_TEXT = """---
type: plan
---
# Roles planner
Check that the planner prompt knows the roles.

## Build
### Write it
size:: S
code:: src/app.py
accept:: run: pytest -q tests/test_app.py
"""

# the sentence the drafting instruction carries; the critic carries the same one (planner-critic)
ROLE_SENTENCE = ("Give a task `role` in fields when another role fits it better than the builder; "
                 "leave it out for builder work; use only the role names listed.")

GOAL = "add a docs page"


def row(name="builder", purpose="Writes the code for each task.", profile="builder", **extra):
    d = {"name": name, "purpose": purpose, "carrier": {"kind": "hermes", "profile": profile}}
    d.update(extra)
    return d


@pytest.fixture()
def env(tmp_path, monkeypatch):
    """A scratch vault with one plan and an isolated settings file: never the live vault or config."""
    v = tmp_path / "vault"
    (v / "Roles").mkdir(parents=True)
    (v / ".plangraph-scratch").touch()
    (v / PLAN).write_text(PLAN_TEXT)
    monkeypatch.setattr(service, "VAULT", v)
    monkeypatch.setenv("PLANGRAPH_JOURNAL_DIR", str(tmp_path / "journal"))
    monkeypatch.setenv("PLANGRAPH_CONFIG", str(tmp_path / "config.yaml"))
    return v


def planner_prompt() -> str:
    return suggest.build_prompt(model.load_plan(service.VAULT, PLAN), GOAL)


def spec_prompt() -> str:
    return intake.build_prompt(model.load_plan(service.VAULT, PLAN), GOAL)


# ---- the planner prompt lists the roles -------------------------------------------------------------

def test_the_planner_prompt_lists_each_role_one_line_with_size_and_vision(env):
    settings.save_roles([row(), row("docs", purpose="Writes the docs.", max_size="M", vision=True)])
    prompt = planner_prompt()
    assert "ROLES (the roles a task can be built by):" in prompt
    assert "builder: Writes the code for each task. (max size L)" in prompt      # no ", vision" when off
    assert "docs: Writes the docs. (max size M, vision)" in prompt


def test_the_planner_prompt_lists_the_builder_alone_when_no_role_is_added(env):
    assert "builder: Writes the code for each task. (max size L)" in planner_prompt()


def test_a_role_saved_after_import_is_in_the_next_prompt(env):
    """Adversarial: the block is read live, not frozen at import. A role saved after the module is
    imported is in the very next prompt, with no restart and no cache."""
    settings.save_roles([row()])
    assert "docs: Writes the docs. (max size L)" not in planner_prompt()
    settings.save_roles([row(), row("docs", purpose="Writes the docs.")])
    assert "docs: Writes the docs. (max size L)" in planner_prompt()     # the next prompt, no restart
    # and a later edit is seen too: nothing is cached between two calls
    settings.save_roles([row(), row("docs", purpose="Writes the docs.", max_size="S")])
    assert "docs: Writes the docs. (max size S)" in planner_prompt()


# ---- the spec writer prompt lists the roles, and its instruction bounds `role` ----------------------

def test_the_spec_writer_prompt_lists_the_live_roles(env):
    settings.save_roles([row(), row("docs", purpose="Writes the docs.", max_size="M")])
    assert "docs: Writes the docs. (max size M)" in spec_prompt()


def test_the_drafting_instruction_carries_the_role_sentence():
    assert ROLE_SENTENCE in intake.INSTRUCTION
    assert ROLE_SENTENCE in intake.instruction("software")


def test_the_instruction_asks_for_role_only_from_the_listed_names():
    """Adversarial: the instruction bounds `role`. It is given only when another role fits better than
    the builder, is left out for builder work, and is drawn only from the listed role names."""
    t = intake.INSTRUCTION
    assert "Give a task `role` in fields" in t
    assert "when another role fits it better than the builder" in t
    assert "leave it out for builder work" in t
    assert "use only the role names listed" in t


def test_the_role_sentence_reaches_the_spec_writer_prompt(env):
    assert ROLE_SENTENCE in spec_prompt()
