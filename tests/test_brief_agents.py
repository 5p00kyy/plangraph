"""Brief mentions AGENTS.md only when it exists and was too big to inline."""
import shutil, subprocess
from pathlib import Path

import pytest

from plangraph import service as svc

PLAN = """---
type: plan
repo: {repo}
---
# P
Goal.

## Task
code:: a.py
accept:: run: true
"""


def _setup(tmp_path, monkeypatch, agents):
    vault = tmp_path / "vault"; vault.mkdir(); (vault / ".plangraph-scratch").write_text("")
    repo = tmp_path / "repo"; repo.mkdir()
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    (repo / "a.py").write_text("x = 1\n")
    if agents is not None:
        (repo / "AGENTS.md").write_text(agents)
    subprocess.run(["git", "-C", str(repo), "add", "-A"], check=True)
    subprocess.run(["git", "-C", str(repo), "-c", "user.email=t@example.com", "-c", "user.name=t",
                    "commit", "-qm", "init"], check=True)
    (vault / "P.md").write_text(PLAN.format(repo=repo))
    monkeypatch.setattr(svc, "VAULT", vault)
    return svc.brief("P.md", "task")


def _repo_line(b):
    return next(l for l in b.splitlines() if l.startswith("Repo:"))


def test_no_agents_file_no_pointer(tmp_path, monkeypatch):
    b = _setup(tmp_path, monkeypatch, None)
    assert "AGENTS.md" not in _repo_line(b)


def test_small_agents_inlined_no_pointer(tmp_path, monkeypatch):
    b = _setup(tmp_path, monkeypatch, "- rule one\n")
    assert "AGENTS.md" not in _repo_line(b)


def test_big_agents_pointer(tmp_path, monkeypatch):
    b = _setup(tmp_path, monkeypatch, "- rule\n" * 800)
    assert "Read its AGENTS.md first." in _repo_line(b)
