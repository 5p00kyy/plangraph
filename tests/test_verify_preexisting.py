"""Shared checkout: a file dirty before the card was handed over is not this card's scope violation.

`.gitignore`, edited the night before dispatch,
stopped a research card as a scope violation."""
import os
import subprocess
import time

from plangraph import journal, service as svc, verify

PLAN = """---
type: plan
repo: {repo}
---
# P
Goal.

## Mine
id:: mine
card:: t_mine
code:: a.py
accept:: run: true
"""


def _git(d, *a):
    return subprocess.run(["git", "-C", str(d), "-c", "user.email=t@example.com", "-c", "user.name=t", *a],
                          capture_output=True, text=True, check=True).stdout


def _setup(tmp_path, monkeypatch, dispatched_at):
    vault = tmp_path / "vault"; vault.mkdir(); (vault / ".plangraph-scratch").write_text("")
    repo = tmp_path / "repo"; repo.mkdir()
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    (repo / "a.py").write_text("x = 1\n")
    (repo / ".gitignore").write_text("*.log\n")
    _git(repo, "add", "-A"); _git(repo, "commit", "-qm", "init")
    (vault / "P.md").write_text(PLAN.format(repo=repo))
    monkeypatch.setattr(svc, "VAULT", vault)
    monkeypatch.setenv("PLANGRAPH_JOURNAL_DIR", str(tmp_path / "journal"))
    journal.append({"v": 2, "kind": "card.dispatched", "ts": dispatched_at, "plan": "P.md", "node": "mine",
                    "card": "t_mine", "actor": "dispatch"})
    return repo


def test_file_dirty_before_dispatch_is_not_charged(tmp_path, monkeypatch):
    now = time.time()
    repo = _setup(tmp_path, monkeypatch, dispatched_at=now)
    (repo / ".gitignore").write_text("*.log\n.worktrees/\n")
    os.utime(repo / ".gitignore", (now - 3600, now - 3600))   # edited an hour before the hand-over
    (repo / "a.py").write_text("x = 2\n")
    r = verify.run("P.md", "mine", journal_result=False)
    assert r["scope"]["outside"] == [], r["scope"]
    assert r["scope"]["preexisting"] == [".gitignore"]
    assert r["ok"] is True, r["summary"]


def test_file_changed_after_dispatch_is_still_a_violation(tmp_path, monkeypatch):
    repo = _setup(tmp_path, monkeypatch, dispatched_at=time.time() - 3600)
    (repo / ".gitignore").write_text("*.log\n.worktrees/\n")
    r = verify.run("P.md", "mine", journal_result=False)
    assert r["scope"]["outside"] == [".gitignore"]
    assert r["ok"] is False
