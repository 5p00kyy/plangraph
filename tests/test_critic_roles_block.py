"""Critique: the prompt lists the role names it tells the critic to use.

`critique.INSTRUCTION` tells the critic to give a task a `role` field "using only the role names
listed". The list is `suggest.roles_block()` - the same block the drafting prompt and the spec writer
carry - read live through `settings.all_roles()` on every call. `build_prompt` folds it into what the
critic is asked, so the critic has a list to draw from instead of inventing a role name.

Adversarial: the ROLES block names every role `settings.all_roles()` returns, verbatim; the plan text,
the survey pack and the check output are still there; a fresh install with only the builder still gets
a block; a role added while the app runs is in the next prompt; and the list sits in the prompt before
the instruction that points at it.
"""
import pytest

from plangraph import critique, model, service, settings, suggest

PLAN = "Roles/Critic.md"
PLAN_TEXT = """---
type: plan
---
# Roles critic
Check that the critic prompt lists the roles it may name.

## Build
### Write it
size:: S
code:: src/app.py
accept:: run: pytest -q tests/test_app.py
"""

BUILDER_ROW = {"name": "builder", "purpose": "Writes the code for each task.",
               "carrier": {"kind": "hermes", "profile": "builder"}}
# a build role the owner added: a name, one line of purpose, a carrier, its own max size
DESIGNER_ROW = {"name": "designer", "purpose": "Draws the interface before it is built.",
                "carrier": {"kind": "hermes", "profile": "builder"}, "max_size": "S"}


@pytest.fixture()
def env(tmp_path, monkeypatch):
    v = tmp_path / "vault"
    (v / "Roles").mkdir(parents=True)
    (v / PLAN).write_text(PLAN_TEXT)
    monkeypatch.setattr(service, "VAULT", v)
    monkeypatch.setenv("PLANGRAPH_JOURNAL_DIR", str(tmp_path / "j"))
    # an isolated settings file: all_roles() reads it live, never the machine's own config
    monkeypatch.setenv("PLANGRAPH_CONFIG", str(tmp_path / "config.yaml"))
    return v


def _prompt():
    """The critique prompt for the plan, built in memory (no check run against the vault)."""
    plan = model.load_plan(service.VAULT, PLAN)
    return critique.build_prompt(plan, PLAN, in_memory=True)


def test_the_prompt_carries_a_roles_block_naming_every_live_role(env):
    """Every role settings.all_roles() returns is named in the prompt, inside the ROLES block."""
    settings.save_roles([BUILDER_ROW, DESIGNER_ROW])
    roles = settings.all_roles()
    assert [r.name for r in roles] == ["builder", "designer"]
    prompt = _prompt()
    assert suggest.roles_block() in prompt          # the exact block the drafting prompt carries
    assert "ROLES" in prompt
    for r in roles:
        assert f"{r.name}:" in prompt                # ...and every live role is named
    assert "designer: Draws the interface before it is built." in prompt


def test_a_fresh_install_with_only_the_builder_still_gets_the_block(env):
    """No roles.list saved: the legacy builder row alone. The block still appears, naming the builder."""
    assert [r.name for r in settings.all_roles()] == ["builder"]
    prompt = _prompt()
    assert "ROLES (the roles a task can be built by):" in prompt
    assert "builder:" in prompt


def test_a_role_added_while_the_app_runs_is_in_the_next_prompt(env):
    """The block is read live, never cached: a role saved after the first prompt shows up in the next."""
    settings.save_roles([BUILDER_ROW])
    assert "designer:" not in _prompt()
    settings.save_roles([BUILDER_ROW, DESIGNER_ROW])
    assert "designer:" in _prompt()


def test_the_prompt_still_carries_the_plan_the_survey_pack_and_the_check_output(env):
    """The roles block is added: the parts build_prompt already carried are all still there."""
    settings.save_roles([BUILDER_ROW, DESIGNER_ROW])
    prompt = _prompt()
    assert f"PLAN ({PLAN})" in prompt
    assert "Check that the critic prompt lists the roles it may name." in prompt
    assert "SURVEY PACK" in prompt and "CHECK OUTPUT" in prompt
    assert "Use only these ops: add, split, set, desc, link, unlink, move" in prompt
    assert "use only the role names listed" in prompt       # the instruction is unchanged


def test_the_listed_roles_come_before_the_instruction_that_points_at_them(env):
    """The instruction says "the role names listed": the list has to be in the prompt ahead of it."""
    settings.save_roles([BUILDER_ROW, DESIGNER_ROW])
    prompt = _prompt()
    assert prompt.index("ROLES (") < prompt.index("INSTRUCTION")
