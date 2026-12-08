"""Shared-worktree tamper rules."""
import subprocess

from plangraph import service as svc, verify

PLAN = """---
type: plan
repo: {repo}
test: python3 -m unittest discover -s tests
---
# P
Goal.

## Mine
id:: mine
card:: t_mine
code:: a.py, tests/test_a.py
accept:: run: true

## Theirs
id:: theirs
card:: t_theirs
code:: b.py, tests/test_b.py
accept:: run: true
"""

T = "import unittest\nclass T(unittest.TestCase):\n{body}"


def _git(d, *a):
    return subprocess.run(["git", "-C", str(d), "-c", "user.email=t@example.com", "-c", "user.name=t", *a],
                          capture_output=True, text=True, check=True).stdout


def _setup(tmp_path, monkeypatch):
    vault = tmp_path / "vault"; vault.mkdir(); (vault / ".plangraph-scratch").write_text("")
    repo = tmp_path / "repo"; (repo / "tests").mkdir(parents=True)
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    (repo / "tests" / "test_a.py").write_text(T.format(body="    def test_1(self): pass\n"))
    (repo / "tests" / "test_b.py").write_text(T.format(body="    def test_1(self): pass\n"))
    _git(repo, "add", "-A"); _git(repo, "commit", "-qm", "init")
    (vault / "P.md").write_text(PLAN.format(repo=repo))
    monkeypatch.setattr(svc, "VAULT", vault)
    return repo


def test_other_tasks_test_file_is_not_my_tamper(tmp_path, monkeypatch):
    repo = _setup(tmp_path, monkeypatch)
    (repo / "tests" / "test_b.py").write_text(T.format(body="    def test_1(self): pass\n    def test_2(self): pass\n"))
    r = verify.run("P.md", "mine", journal_result=False)
    assert r["tamper"]["ok"] is True
    assert r["tamper"].get("others") == ["tests/test_b.py"]


def test_adding_to_own_unittest_file_is_extension(tmp_path, monkeypatch):
    repo = _setup(tmp_path, monkeypatch)
    (repo / "tests" / "test_a.py").write_text(T.format(body="    def test_1(self): pass\n    def test_2(self): pass\n"))
    r = verify.run("P.md", "mine", journal_result=False)
    assert r["ok"] is True, r["summary"]
    assert r["tamper"].get("extended") == ["tests/test_a.py"]
    assert r["regression"]["baseline"]["passed"] == 2 and r["regression"]["now"]["passed"] == 3


def test_extension_allowed_when_only_other_tasks_tests_fail(tmp_path, monkeypatch):
    """added tests, but a sibling's in-progress test was red, so it read as tamper."""
    repo = _setup(tmp_path, monkeypatch)
    (repo / "tests" / "test_a.py").write_text(T.format(body="    def test_1(self): pass\n    def test_2(self): pass\n"))
    (repo / "tests" / "test_b.py").write_text(T.format(body="    def test_1(self): pass\n    def test_2(self): self.fail('wip')\n"))
    r = verify.run("P.md", "mine", journal_result=False)
    assert r["tamper"]["ok"] is True, r["tamper"]
    assert r["tamper"].get("extended") == ["tests/test_a.py"]
    assert r["ok"] is True, r["summary"]
