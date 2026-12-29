"""An empty plan (frontmatter and a title, no tasks) must not read as Clean.

A file saved over by mistake looks exactly like this, and `plangraph list` showed
0/0 done. Now `analyse` warns `no-tasks` (severity warn, plan-level), so `check`
prints `[warning] no tasks in this file` and still exits 0. A plan with one task
stays Clean, and a real error still exits 1.
"""
from plangraph import cli, journal, service
from plangraph.analysis import analyse
from plangraph.model import load_plan

EMPTY = "---\ntype: plan\n---\n# Empty plan\n\nA goal, no tasks.\n"
ONE = "---\ntype: plan\n---\n# One\n\n## Only task\nid:: only\naccept:: run: true\n"
BROKEN = ("---\ntype: plan\n---\n# Broken\n\n## Needs a ghost\nid:: needy\n"
          "needs:: Ghost task\naccept:: run: true\n")


def _codes(plan, name):
    return [c for c in analyse(plan).checks if c["code"] == name]


def _write(vault, name, text):
    vault.mkdir(parents=True, exist_ok=True)
    (vault / name).write_text(text)


def test_empty_plan_warns_no_tasks(tmp_path):
    _write(tmp_path, "Empty.md", EMPTY)
    got = _codes(load_plan(tmp_path, "Empty.md"), "no-tasks")
    assert len(got) == 1, got
    assert got[0]["severity"] == "warn" and got[0]["node"] is None
    assert got[0]["msg"] == "no tasks in this file"


def test_one_task_plan_has_no_no_tasks_warning(tmp_path):
    _write(tmp_path, "One.md", ONE)
    assert _codes(load_plan(tmp_path, "One.md"), "no-tasks") == []


def test_many_tasks_have_no_no_tasks_warning(tmp_path):
    text = "---\ntype: plan\n---\n# Many\n\n" + "".join(
        f"## Task {i}\nid:: t{i}\naccept:: run: true\n\n" for i in range(5))
    _write(tmp_path, "Many.md", text)
    assert _codes(load_plan(tmp_path, "Many.md"), "no-tasks") == []


def test_check_on_empty_plan_warns_and_exits_zero(tmp_path, monkeypatch, capsys):
    _write(tmp_path / "vault", "Empty.md", EMPTY)
    monkeypatch.setattr(service, "VAULT", tmp_path / "vault")
    monkeypatch.setenv("PLANGRAPH_JOURNAL_DIR", str(tmp_path / "journal"))
    journal.last_error = None
    assert cli.main(["check", "Empty.md"]) == 0
    out = capsys.readouterr().out
    assert "[warning] no tasks in this file" in out
    assert "Clean." not in out


def test_check_on_one_task_plan_still_prints_clean(tmp_path, monkeypatch, capsys):
    _write(tmp_path / "vault", "One.md", ONE)
    monkeypatch.setattr(service, "VAULT", tmp_path / "vault")
    monkeypatch.setenv("PLANGRAPH_JOURNAL_DIR", str(tmp_path / "journal"))
    journal.last_error = None
    assert cli.main(["check", "One.md"]) == 0
    assert capsys.readouterr().out.strip() == "Clean."


def test_check_on_plan_with_real_error_still_exits_one(tmp_path, monkeypatch, capsys):
    _write(tmp_path / "vault", "Broken.md", BROKEN)
    monkeypatch.setattr(service, "VAULT", tmp_path / "vault")
    monkeypatch.setenv("PLANGRAPH_JOURNAL_DIR", str(tmp_path / "journal"))
    journal.last_error = None
    assert cli.main(["check", "Broken.md"]) == 1
    assert "[warning] no tasks in this file" not in capsys.readouterr().out
