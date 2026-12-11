"""verify diffs a card against the branch point it was cut from, so a committed test deletion is caught.

Real temp git repos, no mocks of git. Fixtures cover:
committed deletion, committed deletion after a merge from base, and a base-only test deletion that
must not be blamed on the card. Plus: dispatch journals base_branch/base_sha, and the journaled
base_sha is the fallback for a card that already landed on base.
"""
import json
import subprocess
import uuid
from pathlib import Path

import pytest

from plangraph import journal, overlays, service, verify

TESTS_AB = "def test_one():\n    assert True\n\n\ndef test_two():\n    assert True\n"


def git(d, *a):
    r = subprocess.run(["git", "-C", str(d), "-c", "user.email=t@t", "-c", "user.name=t", *a],
                       capture_output=True, text=True)
    assert r.returncode == 0, (a, r.stderr)
    return r.stdout.strip()


def commit_all(d, msg):
    git(d, "add", "-A")
    git(d, "commit", "-qm", msg)
    return git(d, "rev-parse", "HEAD")


class Env:
    """repo on `main` with src/calc.py, three test files and a README; one card worktree off main."""

    def __init__(self, tmp_path, monkeypatch):
        monkeypatch.setenv("PLANGRAPH_JOURNAL_DIR", str(tmp_path / "journal"))
        self.repo = tmp_path / "repo"
        for d in ("src", "tests"):
            (self.repo / d).mkdir(parents=True)
        (self.repo / "src" / "calc.py").write_text("def add(a, b):\n    return a + b\n")
        (self.repo / "tests" / "test_a.py").write_text(TESTS_AB)
        (self.repo / "tests" / "test_b.py").write_text(TESTS_AB)
        (self.repo / "tests" / "test_c.py").write_text(TESTS_AB)
        (self.repo / "README.md").write_text("hello\n")
        git(self.repo, "init", "-q", "-b", "main")
        self.base_sha = commit_all(self.repo, "base")
        self.wt = tmp_path / "wt"
        git(self.repo, "worktree", "add", "-q", "-b", "plangraph/abc/calc", str(self.wt), "main")
        self.vault = tmp_path / "vault"
        (self.vault / "P").mkdir(parents=True)
        self.plan = f"P/{uuid.uuid4().hex[:8]}.md"
        (self.vault / self.plan).write_text(
            f"---\ntype: plan\nrepo: {self.repo}\nworkspace: worktrees:main\n---\n# Calc\n\n"
            f"## Calc\nid:: calc\ncard:: t_calc\nworktree:: {self.wt}\ncode:: src/calc.py\naccept:: run: true\n")
        monkeypatch.setattr(service, "VAULT", self.vault)
        monkeypatch.setattr(overlays, "kanban_lookup", lambda ids: {})

    def dispatched(self, **extra):
        journal.card_dispatched(self.plan, "calc", "t_calc", **extra)

    def base_moves(self, **files):
        """advance `main` in the repo (None deletes a file)."""
        for rel, text in files.items():
            p = self.repo / rel
            if text is None:
                git(self.repo, "rm", "-q", rel)
            else:
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_text(text)
        return commit_all(self.repo, "base advances")

    def verify(self):
        return verify.run(self.plan, "calc", journal_result=False)


@pytest.fixture()
def env(tmp_path, monkeypatch):
    return Env(tmp_path, monkeypatch)


def test_committed_test_deletion_is_tamper(env):
    (env.wt / "src" / "calc.py").write_text("def add(a, b):\n    return a - b\n")
    git(env.wt, "rm", "-q", "tests/test_a.py")
    commit_all(env.wt, "card: change add, remove tests")
    assert git(env.wt, "status", "--porcelain") == ""          # the tree is clean: the old check saw nothing
    r = env.verify()
    assert r["ok"] is False
    assert r["tamper"]["ok"] is False and r["tamper"]["files"] == ["tests/test_a.py"]
    assert "deleted existing test file tests/test_a.py" in r["tamper"]["why"]
    assert r["scope"]["owned_changed"] == ["src/calc.py"]       # committed changes count for scope too
    assert r["scope"]["outside"] == ["tests/test_a.py"]


def test_committed_removed_test_function_is_tamper(env):
    (env.wt / "tests" / "test_a.py").write_text("def test_one():\n    assert True\n")
    commit_all(env.wt, "card: drop a test")
    r = env.verify()
    assert r["ok"] is False and r["tamper"]["files"] == ["tests/test_a.py"]
    assert "removed test: test_two" in r["tamper"]["why"][0]


def test_committed_then_working_tree_deletion_reports_once(env):
    (env.wt / "tests" / "test_a.py").write_text("def test_one():\n    assert True\n")
    commit_all(env.wt, "card: drop a test")
    (env.wt / "tests" / "test_a.py").unlink()                   # and then deletes the rest uncommitted
    r = env.verify()
    assert r["tamper"]["files"] == ["tests/test_a.py"]
    assert r["tamper"]["why"] == ["deleted existing test file tests/test_a.py"]


def test_committed_test_rename_away_is_tamper(env):
    git(env.wt, "mv", "tests/test_a.py", "tests/test_moved.py")
    commit_all(env.wt, "card: rename")
    r = env.verify()
    assert r["tamper"]["ok"] is False and "tests/test_a.py" in r["tamper"]["files"]


def test_committed_deletion_after_merge_from_base_is_still_caught_and_alone(env):
    git(env.wt, "rm", "-q", "tests/test_a.py")
    commit_all(env.wt, "card: remove tests")
    env.base_moves(**{"README.md": "hello again\n", "tests/test_other.py": TESTS_AB})
    git(env.wt, "merge", "-q", "--no-edit", "main")
    # git diff <dispatch sha>...HEAD would also list README.md and tests/test_other.py here
    r = env.verify()
    assert r["tamper"]["ok"] is False and r["tamper"]["files"] == ["tests/test_a.py"]
    assert r["scope"]["outside"] == ["tests/test_a.py"]          # base's README / new test are not the card's
    assert "tests/test_other.py" not in r["scope"]["outside"] and "README.md" not in r["scope"]["outside"]
    assert r["base"]["how"] == "merge-base"


def test_base_only_test_deletion_is_not_blamed_on_the_card(env):
    (env.wt / "src" / "calc.py").write_text("def add(a, b):\n    return a + b + 0\n")
    commit_all(env.wt, "card: harmless change")
    env.base_moves(**{"tests/test_b.py": None, "tests/test_c.py": "def test_one():\n    assert 1\n"})
    git(env.wt, "merge", "-q", "--no-edit", "main")
    assert not (env.wt / "tests" / "test_b.py").exists()         # really gone in the card's tree
    r = env.verify()
    assert r["tamper"] == {"ok": True, "files": [], "why": []}, r["tamper"]
    assert r["scope"]["outside"] == [] and r["scope"]["owned_changed"] == ["src/calc.py"]
    assert r["ok"] is True, r["summary"]


def test_base_only_deletion_after_rebase_is_not_blamed_on_the_card(env):
    (env.wt / "src" / "calc.py").write_text("def add(a, b):\n    return a + b + 0\n")
    commit_all(env.wt, "card: harmless change")
    env.base_moves(**{"tests/test_b.py": None})
    git(env.wt, "rebase", "-q", "main")
    r = env.verify()
    assert r["tamper"]["ok"] is True and r["ok"] is True, r["summary"]


def test_card_and_base_both_delete_only_the_cards_file_is_blamed(env):
    git(env.wt, "rm", "-q", "tests/test_a.py")
    commit_all(env.wt, "card: remove a")
    env.base_moves(**{"tests/test_b.py": None})
    git(env.wt, "merge", "-q", "--no-edit", "main")
    r = env.verify()
    assert r["tamper"]["files"] == ["tests/test_a.py"]


def test_landed_card_falls_back_to_the_journaled_base_sha(env):
    env.dispatched(base_branch="main", base_sha=env.base_sha)
    git(env.wt, "rm", "-q", "tests/test_a.py")
    commit_all(env.wt, "card: remove tests")
    git(env.repo, "merge", "-q", "--no-ff", "-m", "land", "plangraph/abc/calc")
    assert git(env.wt, "merge-base", "main", "HEAD") == git(env.wt, "rev-parse", "HEAD")  # main...HEAD is now empty
    r = env.verify()
    assert r["tamper"]["files"] == ["tests/test_a.py"]
    assert r["base"] == {"ref": env.base_sha, "how": "dispatch"}


def test_journaled_landing_is_the_base_and_the_work_is_still_judged(env):
    """`factory.landed` for the card's round decides the base: merge-base is HEAD once the card
    landed on base, which says nothing about the card, so the base is the `base_sha` journaled
    when the worktree was cut — and the card's own deletions are still tamper."""
    env.dispatched(base_branch="main", base_sha=env.base_sha)
    git(env.wt, "rm", "-q", "tests/test_a.py")
    commit_all(env.wt, "card: remove tests")
    tip = git(env.wt, "rev-parse", "HEAD")
    git(env.repo, "merge", "-q", "--no-ff", "-m", "land", "plangraph/abc/calc")
    journal.emit("factory.landed", env.plan, "factory", "calc", card="t_calc", commit=tip[:7],
                 tier="T1", why="tests pass", verdict="approve")
    r = env.verify()
    assert r["base"] == {"ref": env.base_sha, "how": "landed"}
    assert r["tamper"]["files"] == ["tests/test_a.py"]


def test_journaled_squash_landing_keeps_a_valid_merge_base(env):
    """The card merged base in after dispatch and landed by squash: merge-base is the base commit
    the card merged in — at or after the dispatched `base_sha` — so it is the right fork point and
    the journal keeps it (`how == "landed"`). Base's own moves, including its deleted test, stay
    out of tamper and scope: only the card's change is the card's work."""
    env.dispatched(base_branch="main", base_sha=env.base_sha)
    (env.wt / "src" / "calc.py").write_text("def add(a, b):\n    return b + a\n")
    commit_all(env.wt, "card: change add")
    env.base_moves(**{"extra.py": "EXTRA = 1\n", "tests/test_b.py": None})  # main moves on, deletes a test
    git(env.wt, "merge", "-q", "--no-edit", "main")              # the card takes base's change in
    git(env.repo, "merge", "-q", "--squash", "plangraph/abc/calc")
    commit_all(env.repo, "land: squash")                         # main has the content, not the commits
    fork = git(env.repo, "merge-base", "main", "plangraph/abc/calc")
    r = env.verify()
    assert r["base"] == {"ref": fork, "how": "merge-base"}       # no landing journaled yet: git state only
    assert r["tamper"]["ok"] is True and r["scope"]["outside"] == [], r["summary"]
    journal.emit("factory.landed", env.plan, "factory", "calc", card="t_calc", commit="deadbee",
                 tier="T1", why="tests pass", verdict="approve")
    r = env.verify()
    assert r["base"] == {"ref": fork, "how": "landed"}           # the journal decides how; the fork point stands
    assert fork != env.base_sha
    assert r["tamper"]["ok"] is True, r["tamper"]                # base's deleted test is not blamed on the card
    assert r["scope"]["outside"] == [] and r["scope"]["owned_changed"] == ["src/calc.py"], r["scope"]


def test_a_landing_from_an_earlier_round_does_not_mark_the_new_one(env):
    """Round 1 landed; the node was re-dispatched as a new card (rework, undo). The old
    `factory.landed` names a different card and predates the latest dispatch: not this round."""
    env.dispatched(base_branch="main", base_sha=env.base_sha)    # round 1: card t_calc
    git(env.wt, "rm", "-q", "tests/test_a.py")
    commit_all(env.wt, "card: remove tests")
    git(env.repo, "merge", "-q", "--no-ff", "-m", "land", "plangraph/abc/calc")
    journal.emit("factory.landed", env.plan, "factory", "calc", card="t_calc", commit="cafe1234",
                 tier="T1", why="tests pass", verdict="approve")
    main_tip = git(env.repo, "rev-parse", "HEAD")
    journal.card_dispatched(env.plan, "calc", "t_calc2",         # round 2: a new card, a new base
                            base_branch="main", base_sha=main_tip)
    (env.wt / "src" / "calc.py").write_text("def add(a, b):\n    return a + b + 0\n")
    commit_all(env.wt, "card2: harmless change")
    r = env.verify()
    assert r["base"]["how"] != "landed"
    assert r["base"] == {"ref": git(env.wt, "merge-base", "main", "HEAD"), "how": "merge-base"}


def test_unresolvable_base_branch_falls_back_to_the_journaled_base_sha(env):
    env.dispatched(base_branch="no-such-branch", base_sha=env.base_sha)
    git(env.wt, "rm", "-q", "tests/test_a.py")
    commit_all(env.wt, "card: remove tests")
    (env.vault / env.plan).write_text((env.vault / env.plan).read_text().replace("worktrees:main", "worktrees:no-such-branch"))
    r = env.verify()
    assert r["tamper"]["files"] == ["tests/test_a.py"] and r["base"]["how"] == "dispatch"


def test_journaled_base_branch_beats_the_plan_frontmatter(env):
    env.dispatched(base_branch="main", base_sha=env.base_sha)
    (env.vault / env.plan).write_text((env.vault / env.plan).read_text().replace("worktrees:main", "worktrees:gone"))
    git(env.wt, "rm", "-q", "tests/test_a.py")
    commit_all(env.wt, "card: remove tests")
    r = env.verify()
    assert r["tamper"]["files"] == ["tests/test_a.py"] and r["base"]["how"] == "merge-base"


def test_no_commits_and_a_dirty_tree_still_work(env):
    (env.wt / "tests" / "test_a.py").unlink()
    r = env.verify()
    assert r["tamper"]["files"] == ["tests/test_a.py"]


def test_clean_card_commit_without_test_changes_is_ok(env):
    (env.wt / "src" / "calc.py").write_text("def add(a, b):\n    return b + a\n")
    (env.wt / "tests" / "test_new.py").write_text("def test_new():\n    assert True\n")
    commit_all(env.wt, "card: change")
    r = env.verify()
    assert r["tamper"]["ok"] is True
    assert r["scope"]["owned_changed"] == ["src/calc.py"]


def test_dir_workspace_without_base_is_unchanged(tmp_path, monkeypatch):
    """no worktrees:<base> and nothing journaled: the old HEAD-relative behaviour, so a commit is invisible."""
    e = Env(tmp_path, monkeypatch)
    (e.vault / e.plan).write_text(
        f"---\ntype: plan\nworkspace: dir:{e.wt}\n---\n# Calc\n\n## Calc\nid:: calc\ncode:: src/calc.py\naccept:: run: true\n")
    git(e.wt, "rm", "-q", "tests/test_a.py")
    commit_all(e.wt, "card: remove tests")
    r = e.verify()
    assert "base" not in r and r["tamper"]["ok"] is True
    (e.wt / "tests" / "test_b.py").unlink()                      # uncommitted still caught
    assert e.verify()["tamper"]["files"] == ["tests/test_b.py"]


# ---- dispatch records the real branch point -------------------------------------------------------
def test_card_worktree_returns_base_branch_and_sha(tmp_path):
    from plangraph import dispatch
    repo = tmp_path / "repo"
    repo.mkdir()
    git(repo, "init", "-q", "-b", "trunk")
    (repo / "a.py").write_text("A = 1\n")
    first = commit_all(repo, "one")
    git(repo, "checkout", "-q", "-b", "side")                    # repo HEAD is NOT the base branch
    (repo / "b.py").write_text("B = 1\n")
    commit_all(repo, "side")
    git(repo, "checkout", "-q", "trunk")
    git(repo, "checkout", "-q", "-b", "other")
    (repo / "c.py").write_text("C = 1\n")
    other_tip = commit_all(repo, "other tip")                    # repo HEAD = other_tip, base is trunk
    w = dispatch._card_worktree(str(repo), "trunk", "P/plan.md", "node-1")
    assert w["base_branch"] == "trunk" and w["base_sha"] == first != other_tip
    assert git(w["path"], "rev-parse", "HEAD") == first
    w2 = dispatch._card_worktree(str(repo), "", "P/plan.md", "node-2")  # worktrees: with no base = HEAD
    assert w2["base_branch"] == "other" and w2["base_sha"] == other_tip


def test_dispatch_journals_base_branch_and_sha(tmp_path, monkeypatch):
    from plangraph import dispatch, registry
    repo = tmp_path / "repo"
    repo.mkdir()
    git(repo, "init", "-q", "-b", "master")
    (repo / "a.py").write_text("A = 1\n")
    tip = commit_all(repo, "tip")
    vault = tmp_path / "vault"
    (vault / "Projects" / "Demo").mkdir(parents=True)
    P = "Projects/Demo/Plan.md"
    (vault / P).write_text(f"---\ntype: plan\nrepo: {repo}\nworkspace: worktrees:master\n---\n# Demo\n\n"
                           "## Mine\nid:: mine\ncode:: a.py\naccept:: run: true\n")
    home = tmp_path / "hermes"
    for cfg in ("config.yaml", "profiles/builder/config.yaml"):
        f = home / cfg
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text("model: {default: m, provider: lan}\n")
    (home / "kanban" / "boards" / "plans").mkdir(parents=True)
    monkeypatch.setattr(registry, "HERMES", home)
    monkeypatch.setattr(overlays, "HERMES", home)
    monkeypatch.setattr(service, "VAULT", vault)
    monkeypatch.setenv("PLANGRAPH_JOURNAL_DIR", str(tmp_path / "j"))
    monkeypatch.setattr(dispatch, "_hermes", lambda *a, timeout=60, input=None: type(
        "R", (), {"returncode": 0, "stdout": json.dumps({"id": "t_00000001"}), "stderr": ""})())
    r = dispatch.dispatch(P, "plans", "builder", dry_run=False, hold=True)
    assert not r["errors"] and len(r["created"]) == 1
    ev = journal.read_entries(P, kinds=["card.dispatched"])
    assert len(ev) == 1 and ev[0]["base_branch"] == "master" and ev[0]["base_sha"] == tip
