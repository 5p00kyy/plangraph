"""plangraph 0.4 roles: the critic's instruction knows the roles.

The critic is told about a task's `role` field the same way the drafting instruction is: give it only
when another role fits the work better than the builder, leave it out for builder work, and draw it
only from the listed role names - never an invented one. The sentence lives in critique.INSTRUCTION
and reaches the critic through build_prompt.
"""
import pytest

from plangraph import critique, model, service

PLAN = "Roles/Critic.md"
PLAN_TEXT = """---
type: plan
---
# Roles critic
Check that the critic instruction knows the roles.

## Build
### Write it
size:: S
code:: src/app.py
accept:: run: pytest -q tests/test_app.py
"""

# the sentence the drafting instruction (intake.INSTRUCTION) carries; the critic carries the same one
ROLE_SENTENCE = ("Give a task `role` in fields when another role fits it better than the builder; "
                 "leave it out for builder work; use only the role names listed.")


@pytest.fixture()
def env(tmp_path, monkeypatch):
    v = tmp_path / "vault"
    (v / "Roles").mkdir(parents=True)
    (v / PLAN).write_text(PLAN_TEXT)
    monkeypatch.setattr(service, "VAULT", v)
    monkeypatch.setenv("PLANGRAPH_JOURNAL_DIR", str(tmp_path / "j"))
    return v


def test_the_critic_instruction_carries_the_role_sentence():
    """The critic's instruction carries the same role sentence the drafting instruction carries."""
    assert ROLE_SENTENCE in critique.INSTRUCTION


def test_the_critic_asks_for_role_only_from_the_listed_names():
    """Adversarial: the instruction bounds `role`. It is given only when another role fits better than
    the builder, is left out for builder work, and is drawn only from the listed role names - the
    critic is never invited to invent one."""
    t = critique.INSTRUCTION
    assert "Give a task `role` in fields" in t
    assert "when another role fits it better than the builder" in t
    assert "leave it out for builder work" in t
    assert "use only the role names listed" in t


def test_the_role_sentence_reaches_the_critic_prompt(env):
    """The sentence is wired in, not just a constant: build_prompt folds it into what the critic is asked."""
    plan = model.load_plan(service.VAULT, PLAN)
    prompt = critique.build_prompt(plan, PLAN, in_memory=True)
    assert ROLE_SENTENCE in prompt