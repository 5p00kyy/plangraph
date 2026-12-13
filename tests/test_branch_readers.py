"""A card's branch is found under both namings: the one dispatch records now (`<type>/<task id>`)
and the one it cut before that (`plangraph/<plan-hash>/<node>`).

The two readers that rebuild the old name — `integrate._branch_of` (which branch a wave merges) and
`service._node_branch` (whether a task's work is still unmerged) — ask `dispatch.branch_of` first,
and fall back to the older namings when the journal recorded nothing for the card or the recorded
branch is gone. Real temp git repos and real journal files, no mocks of git (same style as
test_branch_names.py).
"""
import hashlib
import re
import subprocess

import pytest

from plangraph import dispatch, integrate, journal, model, service

PLAN = "P/Plan.md"
NID = "landing-lock"


def git(d, *a):
    r = subprocess.run(["git", "-C", str(d), "-c", "user.email=t@t", "-c", "user.name=t", *a],
                       capture_output=True, text=True)
    assert r.returncode == 0, (a, r.stderr)
    return r.stdout.strip()


@pytest.fixture
def repo(tmp_path):
    """A repo on `main` with one commit; branches are cut off it the way dispatch cuts a card's."""
    r = tmp_path / "repo"
    r.mkdir()
    git(r, "init", "-q", "-b", "main")
    (r / "a.py").write_text("A = 1\n")
    git(r, "add", "-A")
    git(r, "commit", "-qm", "one")
    return r


@pytest.fixture(autouse=True)
def journal_to_tmp(tmp_path, monkeypatch):
    """A journal dir of this test's own: a plan path reused across tests must not see another's entries."""
    monkeypatch.setenv("PLANGRAPH_JOURNAL_DIR", str(tmp_path / "journal"))


def old_parts(rel=PLAN, nid=NID):
    """The two halves of the pre-change naming: the plan-hash dir and the scrubbed node id."""
    h = hashlib.sha1(rel.encode()).hexdigest()[:8]
    return h, re.sub(r"[^A-Za-z0-9._-]+", "-", nid).strip("-") or "node"


def old_name(rel=PLAN, nid=NID):
    """The branch dispatch cut before branches were named like a person names one."""
    h, safe = old_parts(rel, nid)
    return f"plangraph/{h}/{safe}"


def old_wt(rel=PLAN, nid=NID):
    """A card worktree path of the pre-change layout: its dirs name the old branch."""
    h, safe = old_parts(rel, nid)
    return f"/w/.plangraph-worktrees/{h}/{safe}"


def cut(repo, branch):
    """A branch off `main` carrying one commit of its own, so it reads as ahead of the base."""
    git(repo, "checkout", "-q", "-b", branch, "main")
    (repo / "b.py").write_text(f"B = {branch!r}\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", branch)
    git(repo, "checkout", "-q", "main")
    return branch


def plan(tmp_path, fields="", *, rel=PLAN, nid=NID, repo=""):
    """Write a real plan file and hand back (vault, parsed plan); `fields` are the node's own lines."""
    vault = tmp_path / "vault"
    p = vault / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(f"---\ntype: plan\n" + (f"repo: {repo}\n" if repo else "")
                 + f"workspace: worktrees:main\n---\n# Plan\n\n## Landing lock\nid:: {nid}\n{fields}\n")
    return vault, model.load_plan(vault, rel)


# ------------------------------------------------------------- integrate._branch_of --
def test_integrate_finds_the_recorded_branch(tmp_path, repo):
    cut(repo, "feat/landing-lock")
    journal.card_dispatched(PLAN, NID, "t_1", branch="feat/landing-lock")
    _vault, p = plan(tmp_path)
    assert integrate._branch_of(PLAN, p, NID, str(repo)) == ("feat/landing-lock", "dispatch")


def test_integrate_asks_for_the_recorded_branch_first(tmp_path, repo):
    """Both exist: the name dispatch recorded answers, ahead of the node's own `branch::`."""
    cut(repo, "feat/landing-lock")
    cut(repo, "mine/landing-lock")
    journal.card_dispatched(PLAN, NID, "t_1", branch="feat/landing-lock")
    _vault, p = plan(tmp_path, "branch:: mine/landing-lock")
    assert integrate._branch_of(PLAN, p, NID, str(repo)) == ("feat/landing-lock", "dispatch")


def test_integrate_still_finds_a_card_sent_under_the_old_naming(tmp_path, repo):
    """No dispatch entry recorded a branch (a card sent before the change): the old name is rebuilt."""
    cut(repo, old_name())
    _vault, p = plan(tmp_path)
    assert integrate._branch_of(PLAN, p, NID, str(repo)) == (old_name(), "card worktree")


def test_integrate_falls_back_when_the_recorded_branch_is_gone(tmp_path, repo):
    """The recorded branch was deleted: no exception, the old naming answers instead."""
    cut(repo, old_name())
    journal.card_dispatched(PLAN, NID, "t_1", branch="feat/landing-lock")
    _vault, p = plan(tmp_path)
    assert integrate._branch_of(PLAN, p, NID, str(repo)) == (old_name(), "card worktree")


def test_integrate_finds_no_branch_when_neither_naming_exists(tmp_path, repo):
    journal.card_dispatched(PLAN, NID, "t_1", branch="feat/landing-lock")
    _vault, p = plan(tmp_path)
    assert integrate._branch_of(PLAN, p, NID, str(repo)) == (None, "")


def test_integrate_reads_only_this_plan_s_recorded_branch(tmp_path, repo):
    """A task id two plans share: the other plan's recorded name is not this node's branch."""
    cut(repo, "feat/other-lock")
    journal.card_dispatched("P/Other.md", NID, "t_9", branch="feat/other-lock")
    _vault, p = plan(tmp_path)
    assert integrate._branch_of(PLAN, p, NID, str(repo)) == (None, "")


def test_integrate_still_reads_the_branch_and_worktree_fields(tmp_path, repo):
    """Nothing recorded: the node's own `branch::`, and the branch its `worktree::` path names."""
    cut(repo, "mine/landing-lock")
    cut(repo, old_name())
    _vault, p = plan(tmp_path, "branch:: mine/landing-lock")
    assert integrate._branch_of(PLAN, p, NID, str(repo)) == ("mine/landing-lock", "branch::")
    _vault, p = plan(tmp_path, f"worktree:: {old_wt()}")
    assert integrate._branch_of(PLAN, p, NID, str(repo)) == (old_name(), "worktree::")


# -------------------------------------------------------------- service._node_branch --
def test_service_finds_the_recorded_branch(tmp_path, repo):
    cut(repo, "feat/landing-lock")
    journal.card_dispatched(PLAN, NID, "t_1", branch="feat/landing-lock")
    _vault, p = plan(tmp_path)
    assert service._node_branch(str(repo), p.nodes[NID], "", PLAN) == "feat/landing-lock"


def test_service_still_finds_a_card_sent_under_the_old_naming(tmp_path, repo):
    cut(repo, old_name())
    _vault, p = plan(tmp_path, f"worktree:: {old_wt()}")
    assert service._node_branch(str(repo), p.nodes[NID], old_wt(), PLAN) == old_name()


def test_service_falls_back_when_the_recorded_branch_is_gone(tmp_path, repo):
    """The recorded branch was deleted: no exception, the old naming answers instead."""
    cut(repo, old_name())
    journal.card_dispatched(PLAN, NID, "t_1", branch="feat/landing-lock")
    _vault, p = plan(tmp_path, f"worktree:: {old_wt()}")
    assert service._node_branch(str(repo), p.nodes[NID], old_wt(), PLAN) == old_name()


def test_service_finds_no_branch_when_neither_naming_exists(tmp_path, repo):
    journal.card_dispatched(PLAN, NID, "t_1", branch="feat/landing-lock")
    _vault, p = plan(tmp_path, f"worktree:: {old_wt()}")
    assert service._node_branch(str(repo), p.nodes[NID], old_wt(), PLAN) is None


def test_service_without_a_plan_still_reads_the_branch_field(tmp_path, repo):
    """A caller that has only the node (no plan rel) skips the recorded name and is not an error."""
    cut(repo, "mine/landing-lock")
    _vault, p = plan(tmp_path, "branch:: mine/landing-lock")
    assert service._node_branch(str(repo), p.nodes[NID]) == "mine/landing-lock"


def test_the_live_worktree_branch_still_wins(tmp_path, repo):
    """The card worktree is there: its own HEAD answers, whatever the journal recorded."""
    wt = tmp_path / "wt"
    git(repo, "worktree", "add", "-b", "feat/landing-lock", str(wt), "main")
    journal.card_dispatched(PLAN, NID, "t_1", branch="feat/landing-lock")
    _vault, p = plan(tmp_path)
    assert service._node_branch(str(repo), p.nodes[NID], str(wt), PLAN) == "feat/landing-lock"


# --------------------------------------------------------- service.unmerged_branch --
def _unmerged(tmp_path, monkeypatch, repo, fields="", *, rel=PLAN, nid=NID):
    vault, _p = plan(tmp_path, fields, rel=rel, nid=nid, repo=str(repo))
    monkeypatch.setattr(service, "VAULT", vault)
    return service.unmerged_branch(rel, nid)


def test_unmerged_branch_finds_the_recorded_branch(tmp_path, repo, monkeypatch):
    cut(repo, "feat/landing-lock")
    journal.card_dispatched(PLAN, NID, "t_1", branch="feat/landing-lock")
    assert _unmerged(tmp_path, monkeypatch, repo) == {"branch": "feat/landing-lock", "base": "main", "ahead": 1}


def test_unmerged_branch_still_finds_a_card_sent_under_the_old_naming(tmp_path, repo, monkeypatch):
    cut(repo, old_name())
    assert _unmerged(tmp_path, monkeypatch, repo, f"worktree:: {old_wt()}") == \
        {"branch": old_name(), "base": "main", "ahead": 1}


def test_unmerged_branch_falls_back_when_the_recorded_branch_is_gone(tmp_path, repo, monkeypatch):
    cut(repo, old_name())
    journal.card_dispatched(PLAN, NID, "t_1", branch="feat/landing-lock")
    assert _unmerged(tmp_path, monkeypatch, repo, f"worktree:: {old_wt()}") == \
        {"branch": old_name(), "base": "main", "ahead": 1}


def test_unmerged_branch_is_none_when_the_recorded_branch_is_gone(tmp_path, repo, monkeypatch):
    """Nothing left to find: no exception, and the task reads as fully landed."""
    journal.card_dispatched(PLAN, NID, "t_1", branch="feat/landing-lock")
    assert _unmerged(tmp_path, monkeypatch, repo, f"worktree:: {old_wt()}") is None
