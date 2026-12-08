"""Confinement: a card writes in its workspace, never in the live checkout under `repo:`.

(The old branch's age-based `workspace_guard` is not ported: v2 refuses a stale `dir:` workspace at dispatch by
commits behind, see `dispatch._stale_workspace` and tests/test_card_worktrees.py.)

two builders resolved their file paths against `repo:`, edited the
LIVE checkout while their cwd was the workspace worktree, and the live cron imported the unreviewed
changes within a minute. verify only ever looked at the workspace, and the worktree branch was four
days stale, which is what pushed them out of it.
"""
import os
import subprocess
import time
import uuid

import pytest

from plangraph import dispatch, journal, service as svc, verify

PLAN = """---
type: plan
repo: {repo}
workspace: {ws}
board: b
assignee: builder
---
# P
Goal.

## Ship
id:: ship
card:: {card}
code:: src/ship.py
accept:: run: true
"""


def _git(where, *a, env=None):
    e = dict(os.environ, **(env or {}))
    r = subprocess.run(["git", "-C", str(where), "-c", "user.email=t@example.com", "-c", "user.name=t", *a],
                       capture_output=True, text=True, env=e)
    assert r.returncode == 0, r.stderr
    return r.stdout.strip()


def _commit(where, msg, when=None):
    _git(where, "add", "-A")
    env = {}
    if when is not None:
        stamp = "@%d +0000" % int(when)
        env = {"GIT_AUTHOR_DATE": stamp, "GIT_COMMITTER_DATE": stamp}
    _git(where, "commit", "-qm", msg, env=env)
    return _git(where, "rev-parse", "HEAD")


class Env:
    """A repo with one commit, a worktree of it, and a one-task plan that points at both."""

    def __init__(self, tmp_path, monkeypatch, worktree=True, stale_days=0.0, quiet_days=0.0):
        self.repo = tmp_path / "live"
        (self.repo / "src").mkdir(parents=True)
        (self.repo / "src" / "ship.py").write_text("X = 1\n")
        _git(self.repo, "init", "-q", "-b", "main")
        age = stale_days or quiet_days
        old = time.time() - age * 86400 if age else None
        self.base = _commit(self.repo, "init", when=old)
        self.head = self.base
        if stale_days:  # the repo got this work `stale_days` ago; the worktree was cut before it and missed it
            (self.repo / "src" / "later.py").write_text("Y = 2\n")
            self.head = _commit(self.repo, "later work", when=old)
        self.ws = tmp_path / "ws"
        if worktree:
            _git(self.repo, "worktree", "add", "-q", "-b", "card", str(self.ws), self.base)
        else:
            self.ws = self.repo
        self.vault = tmp_path / "vault"
        self.vault.mkdir(exist_ok=True)
        (self.vault / ".plangraph-scratch").write_text("")
        self.rel = f"P-{uuid.uuid4().hex[:8]}.md"        # the journal is per plan: keep tests apart
        self.card = "t_" + uuid.uuid4().hex[:6]
        (self.vault / self.rel).write_text(
            PLAN.format(repo=self.repo, ws=("dir:%s" % self.ws) if worktree else self.repo, card=self.card))
        monkeypatch.setattr(svc, "VAULT", self.vault)
        pass

    @property
    def plan(self):
        return svc.load_plan(svc.VAULT, self.rel)

    def dispatch(self, when=None, head="auto"):
        """Record the hand-over of this card's ticket (what verify dates a change by)."""
        if when is not None:
            journal.card_dispatched(self.rel, "ship", self.card, head=(self.head if head == "auto" else head))
            return when
        journal.card_dispatched(self.rel, "ship", self.card, head=(self.head if head == "auto" else head))
        return time.time()

    def build(self):
        """What a well-behaved card does: edit its file in the workspace, nothing in the live checkout."""
        (self.ws / "src" / "ship.py").write_text("X = 2\n")

    def edit_live(self, rel="src/ship.py", text="X = 99\n", when=None):
        p = self.repo / rel
        p.write_text(text)
        t = when if when is not None else time.time()
        os.utime(p, (t, t))
        return t


@pytest.fixture()
def env(tmp_path, monkeypatch):
    return Env(tmp_path, monkeypatch)


# ---- fix 1: verify fails when the live checkout under `repo:` changed -------------------
def test_edit_in_the_live_checkout_fails_verify(env):
    since = env.dispatch()
    env.build()                                    # the workspace change is the real work
    env.edit_live(when=since + 60)                 # ... and someone writes the live checkout too
    r = verify.run(env.rel, "ship", journal_result=False)
    assert r["confinement"]["checked"] is True
    assert r["confinement"]["ok"] is False
    assert r["confinement"]["files"] == ["src/ship.py"]
    assert r["ok"] is False, r["summary"]
    assert "changed in the live checkout" in r["summary"]
    assert verify.format_report(r).count("outside the workspace (live checkout)") == 1
    assert "src/ship.py changed in the live checkout" in verify.format_report(r)


def test_a_clean_live_checkout_passes(env):
    env.dispatch()
    env.build()
    r = verify.run(env.rel, "ship", journal_result=False)
    assert r["confinement"]["checked"] is True and r["confinement"]["ok"] is True
    assert r["confinement"]["files"] == []
    assert r["ok"] is True, r["summary"]


def test_the_change_is_journalled_with_the_report(env):
    since = env.dispatch()
    env.build()
    env.edit_live(when=since + 60)
    verify.run(env.rel, "ship", journal_result=True)
    ev = journal.read_entries(env.rel, kinds=["verify.result"])[-1]
    assert ev["live_checkout_changed"] == ["src/ship.py"]


def test_a_change_older_than_the_card_is_not_charged_to_it(env):
    """The checkout was already dirty when the card was handed over: that is not this card's doing."""
    env.edit_live(when=time.time() - 3600)
    env.dispatch()
    env.build()
    r = verify.run(env.rel, "ship", journal_result=False)
    assert r["confinement"]["checked"] is True and r["confinement"]["ok"] is True, r["confinement"]
    assert r["ok"] is True, r["summary"]


def test_touching_a_file_without_changing_it_is_not_a_change(env):
    since = env.dispatch()
    env.build()
    p = env.repo / "src" / "ship.py"
    os.utime(p, (since + 60, since + 60))
    r = verify.run(env.rel, "ship", journal_result=False)
    assert r["confinement"]["ok"] is True, r["confinement"]


def test_a_file_this_card_does_not_own_is_not_charged_to_it(env):
    since = env.dispatch()
    env.build()
    env.edit_live("src/later.py", "someone else\n", when=since + 60)
    r = verify.run(env.rel, "ship", journal_result=False)
    assert r["confinement"]["ok"] is True, r["confinement"]


def test_head_moving_onto_this_cards_files_is_a_change(env):
    since = env.dispatch()
    env.build()
    (env.repo / "src" / "ship.py").write_text("X = 7\n")
    env.head = _commit(env.repo, "commit straight into the live checkout", when=since + 60)
    r = verify.run(env.rel, "ship", journal_result=False)
    assert r["confinement"]["head"]["moved"] is True
    assert r["confinement"]["files"] == ["src/ship.py"], r["confinement"]
    assert r["ok"] is False
    assert "moved on" in " ".join(r["confinement"]["why"])


def test_no_hand_over_time_means_no_accusation(tmp_path, monkeypatch):
    e = Env(tmp_path, monkeypatch)
    e.build()
    e.edit_live(when=time.time() - 60)
    r = verify.run(e.rel, "ship", journal_result=False)      # nothing was dispatched: nothing to date
    assert r["confinement"]["checked"] is False
    assert r["confinement"]["ok"] is True and r["confinement"]["note"]
    assert r["ok"] is True, r["summary"]


def test_workers_building_in_the_repo_itself_are_not_flagged(tmp_path, monkeypatch):
    e = Env(tmp_path, monkeypatch, worktree=False)
    since = e.dispatch()
    e.edit_live(when=since + 60)                              # the plan's own checkout: scope covers it
    r = verify.run(e.rel, "ship", journal_result=False)
    assert r["confinement"]["checked"] is False
    assert "workspace checks already see it" in r["confinement"]["note"]


# ---- fix 3: the brief names the workspace, never `repo:` as an editing root ------------
def test_a_real_brief_names_the_repo_as_the_root(env):
    """The brief this repo writes still leads with `Repo:`; confine_brief is what makes it safe."""
    brief = svc.brief(env.rel, "ship")
    assert f"Repo: `{env.repo}`" in brief


def test_confine_brief_names_only_the_workspace_as_the_edit_root(env):
    brief = svc.brief(env.rel, "ship")
    fixed = dispatch.confine_brief(brief, str(env.repo), f"dir:{env.ws}")
    assert f"Workspace: `{env.ws}`. Edit only here" in fixed
    assert f"Repo: `{env.repo}`" not in fixed
    assert f"The live checkout `{env.repo}` is read-only for this card" in fixed
    assert "Goal" in fixed                                # the rest of the brief is untouched


def test_confine_brief_leaves_a_repo_checkout_plan_alone(env):
    brief = svc.brief(env.rel, "ship")
    assert dispatch.confine_brief(brief, str(env.repo), str(env.repo)) == brief
    assert dispatch.confine_brief(brief, str(env.repo), "") == brief


def test_confine_brief_adds_the_block_when_the_brief_has_no_repo_line():
    fixed = dispatch.confine_brief("# Brief: ship\n\n## Goal\ndo it\n", "/live", "/ws")
    assert fixed.startswith("Workspace: `/ws`. Edit only here")
    assert "## Goal" in fixed and "do it" in fixed


def test_a_per_card_worktree_is_not_compared_with_the_repo_checkout(env):
    """Lane flow: each card has its own worktree and lands onto the repo's branch, so the repo checkout moving
    (a sibling landing, the owner committing) is no sign this card wrote outside its workspace."""
    env.dispatch()
    env.build()
    svc.apply(env.rel, [{"op": "set", "node": "ship", "field": "worktree", "value": str(env.ws)}], actor="test")
    env.edit_live(when=time.time() + 5)
    r = verify.run(env.rel, "ship", journal_result=False)
    assert r["confinement"]["ok"] is True and r["confinement"]["files"] == []
    assert "own working copy" in r["confinement"]["note"]
