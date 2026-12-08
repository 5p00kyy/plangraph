"""Planner guidance for plain-website plans: the words every planner path ships with."""
from pathlib import Path

from plangraph import intake, suggest

SKILL = Path(intake.__file__).parent / "hermes_assets" / "skills" / "plangraph-planner" / "SKILL.md"


def _texts():
    return {"skill": SKILL.read_text(), "suggest": suggest.SYSTEM, "intake": intake.INSTRUCTION}


def test_every_planner_path_says_to_run_node_test_with_a_glob_not_a_directory():
    for name, t in _texts().items():
        low = " ".join(t.split()).lower()
        assert "node --test tests/*.test.js" in low, name
        assert "never `node --test tests/`" in low or "never a directory" in low, name
        assert "node 24" in low, name


def test_every_planner_path_says_screen_tasks_need_the_tasks_that_make_their_files():
    for name, t in _texts().items():
        low = " ".join(t.split()).lower()
        assert "screen:" in low and "stylesheet" in low and "in parallel" in low and "needs" in low, name
