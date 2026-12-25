"""Shared-plan guidance in the worker and planner skills.

Covers the worker's "When the plan is shared" section and the planner's "What a task must
say" section: both exist, stay under 1,200 characters, name only commands and `plan` tool
actions that exist, and the worker section never tells a lone user's builder to wait for
another person.
"""
from __future__ import annotations

import contextlib
import io
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
SKILLS = ROOT / "hermes" / "skills"

WORKER = ("plangraph-worker", "When the plan is shared")
PLANNER = ("plangraph-planner", "What a task must say")

CLI_RE = re.compile(r"`plangraph\s+([a-z][a-z-]*)")
ACTION_RE = re.compile(r"`plan` tool\s+`([a-z_]+)` action")


def _section(skill: str, heading: str) -> str:
    """The `## <heading>` section of a shipped skill, headings included."""
    text = (SKILLS / skill / "SKILL.md").read_text(encoding="utf-8")
    marker = f"## {heading}\n"
    assert marker in text, f"{skill} has no section {heading!r}"
    start = text.index(marker)
    rest = text[start + len(marker):]
    end = rest.find("\n## ")
    body = rest if end < 0 else rest[:end]
    return f"## {heading}\n{body}".strip()


def _cli_commands() -> set[str]:
    from plangraph import cli

    out = io.StringIO()
    with contextlib.redirect_stdout(out), pytest.raises(SystemExit) as done:
        cli._main(["--help"])
    assert done.value.code == 0
    match = re.search(r"positional arguments:\n\s+\{([^}]+)\}", out.getvalue())
    assert match, out.getvalue()
    return set(match.group(1).split(","))


def _plan_actions() -> set[str]:
    from plangraph import mcp_server

    return set(mcp_server._ACTIONS)


def test_worker_shared_section_covers_the_four_growth_cases():
    text = _section(*WORKER).lower()
    assert "only when the plan is shared" in text
    assert "only on the task you were given" in text
    assert "needed to finish this task: do it" in text
    assert "free task on the plan: finish yours first" in text
    assert "other person holds" in text and "say so in the hand-off" in text
    assert "not on the plan" in text and "found work" in text and "carry on" in text


def test_planner_section_says_what_works_what_is_left_out_files_and_size():
    text = _section(*PLANNER).lower()
    assert "what works when it is done" in text
    assert "leaves out" in text
    assert "files it expects to touch" in text
    assert "a day or two" in text
    assert "`accept::`" in text and "`code::`" in text and "`new::`" in text
    assert "`size:: s`" in text or "`size:: m`" in text


@pytest.mark.parametrize("skill,heading", [WORKER, PLANNER], ids=["worker", "planner"])
def test_shared_sections_stay_under_1200_characters(skill, heading):
    section = _section(skill, heading)
    assert len(section) < 1200, f"{skill} {heading!r} is {len(section)} characters"


def test_sections_name_only_commands_and_plan_actions_that_exist():
    commands, actions = _cli_commands(), _plan_actions()
    for skill, heading in (WORKER, PLANNER):
        section = _section(skill, heading)
        named = CLI_RE.findall(section)
        assert named, f"{skill} names no plangraph command"
        assert set(named) <= commands, f"{skill} names missing commands: {sorted(set(named) - commands)}"
        named_actions = ACTION_RE.findall(section)
        assert named_actions, f"{skill} names no plan tool action"
        assert set(named_actions) <= actions, (f"{skill} names missing plan actions: "
                                               f"{sorted(set(named_actions) - actions)}")


def test_worker_shared_section_does_not_make_a_lone_builder_wait():
    section = _section(*WORKER)
    low = " ".join(section.lower().split())
    assert "wait" not in low
    # the shared-only condition comes before any mention of the other person
    assert low.index("only when the plan is shared") < low.index("other person")
    assert "on a plan only you" in low
