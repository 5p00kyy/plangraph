"""The brief's "Do not touch" list names only work that could meet this task.

A 50-line list of every open task's files pushed the repo rules and interfaces out of the brief budget, and a
builder cannot act on most of it. Near work (same directory, or in flight) is still named; the rest is one line.
"""
import shutil
from pathlib import Path

import pytest

FIX = Path(__file__).parent / "fixtures" / "vault"
P = "Projects/Fence/Plan.md"


def plan_text(n_far: int) -> str:
    out = ["---", "type: plan", "project: Fence", "---", "# Fence", "", "## Work", "",
           "### Mine", "code:: src/core/mine.py", "accept:: run: true", "",
           "### Neighbour", "code:: src/core/neighbour.py", "accept:: run: true", ""]
    for i in range(n_far):
        out += [f"### Far {i}", f"code:: other/pkg{i}/far{i}.py", "accept:: run: true", ""]
    return "\n".join(out) + "\n"


@pytest.fixture()
def svc(tmp_path, monkeypatch):
    d = tmp_path / "vault"
    shutil.copytree(FIX, d)
    from plangraph import service
    monkeypatch.setattr(service, "VAULT", d)
    return service, d


def fence_lines(brief: str) -> list[str]:
    part = brief.split("## Do not touch", 1)[1]
    part = part.split("\n## ", 1)[0]
    return [x for x in part.splitlines() if x.startswith("- ")]


def test_many_far_tasks_collapse_to_one_line(svc):
    service, d = svc
    (d / P).parent.mkdir(parents=True, exist_ok=True)
    (d / P).write_text(plan_text(30))
    b = service.brief(P, "mine")
    lines = fence_lines(b)
    assert any("Neighbour" in x for x in lines), lines            # same directory: named
    assert not any("Far 3" in x for x in lines), lines             # elsewhere: not named one by one
    assert any("30 more open tasks" in x for x in lines), lines    # but counted, with the rule
    assert len(lines) <= service.FENCE_MAX + 1


def test_a_far_task_is_still_named_when_nothing_else_is_near(svc):
    # Adversarial: with only far tasks, the brief must still say the rule, never drop the section silently.
    service, d = svc
    (d / P).parent.mkdir(parents=True, exist_ok=True)
    (d / P).write_text(plan_text(2).replace("### Neighbour\ncode:: src/core/neighbour.py\naccept:: run: true\n", ""))
    b = service.brief(P, "mine")
    assert "## Do not touch" in b
    assert any("2 more open tasks" in x and "not under Owns" in x for x in fence_lines(b))


def test_few_tasks_are_listed_plainly(svc):
    service, d = svc
    (d / P).parent.mkdir(parents=True, exist_ok=True)
    (d / P).write_text(plan_text(0))
    lines = fence_lines(service.brief(P, "mine"))
    assert lines == ["- `src/core/neighbour.py`: Neighbour"], lines
