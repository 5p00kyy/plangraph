"""`land: pr`: the factory lands approved work through a pull request instead of merging into the base itself.

For repositories whose base branch only takes pull requests. Uses the lane fixture board and repo from the
reconciler tests; GitHub is a fake standing in for `prland`'s gh calls (open, read, merge, update, sync).
Pinned: approved work opens a PR and is NOT done yet; running checks wait; green merges and lands with the merge
commit; red checks, a conflict or a closed PR stop the task once; a branch behind its base is updated; the base
is never merged into locally; `land:` values are checked; undo refuses a PR landing.
"""
import pytest

from plangraph import analysis, prland, service
from test_reconciler import P, _git, build, env  # noqa: F401


class FakeGitHub:
    def __init__(self, monkeypatch):
        self.opened, self.merged, self.updated, self.synced = [], [], [], []
        self.view = {"state": "OPEN", "merge_state": "BLOCKED", "merge_commit": "", "failed": [], "pending": True,
                     "url": "https://github.com/o/r/pull/7"}
        monkeypatch.setattr(prland, "open_pr", self.open_pr)
        monkeypatch.setattr(prland, "status", lambda repo, num: dict(self.view))
        monkeypatch.setattr(prland, "merge", self.merge)
        monkeypatch.setattr(prland, "update_branch", lambda repo, num: self.updated.append(num) or "")
        monkeypatch.setattr(prland, "sync_base", lambda repo, base: self.synced.append(base) or "")

    def open_pr(self, repo, wt, base, title, body):
        self.opened.append({"base": base, "title": title, "body": body,
                            "head": _git(wt, "log", "-1", "--format=%s")})
        return {"pr": 7, "url": "https://github.com/o/r/pull/7", "branch": _git(wt, "rev-parse", "--abbrev-ref", "HEAD")}

    def merge(self, repo, num, subject=None, body=None):
        self.merged.append(num)
        self.squash = (subject, body)
        self.view.update(state="MERGED", merge_commit="abcdef1234567")
        return ""

    def checks(self, *, pending=False, failed=(), merge_state="CLEAN"):
        self.view.update(pending=pending, failed=list(failed), merge_state=merge_state)


@pytest.fixture()
def gh(env, monkeypatch):
    env.edit("commit_on_accept: true\n", "commit_on_accept: true\nland: pr\n")
    return FakeGitHub(monkeypatch)


def dids(r):
    return [a["did"] for a in r["actions"]]


def approve(env):
    r = env.tick()
    assert dids(r) == ["sent"]
    c = env.card()
    env.board.set(c, "running")
    build(env, 3)
    env.board.builder_ships(c)
    env.board.reviewer_approves(c)
    return c


def test_approved_work_opens_a_pull_request_and_is_not_done_yet(env, gh):
    master = _git(env.repo, "rev-parse", "master")
    approve(env)
    wt = env.wt()
    r = env.tick()
    assert dids(r)[:3] == ["verified", "decided", "pr opened"], r
    subject = "Keep the counter in step with the file"         # the builder's own message (test_reconciler.HANDOFF)
    assert gh.opened[0]["base"] == "master" and gh.opened[0]["title"] == subject
    assert gh.opened[0]["head"] == subject                       # the work was committed in the card worktree
    body = gh.opened[0]["body"]
    assert body.startswith("The counter was read once") and body.endswith("checks the value after a second write.")
    assert _git(env.repo, "rev-parse", "master") == master       # nothing merged locally
    assert env.status() != "done" and wt.is_dir() and not env.kinds("factory.landed")
    assert env.kinds("factory.pr_opened")[-1]["pr"] == 7
    st = env.stage()
    assert st["lane_stage"] == "pull request" and "#7" in st["reasons"][0]
    assert env.card("beta") == ""                                # downstream waits for the real landing


def test_running_checks_wait_then_green_merges_and_lands(env, gh):
    approve(env)
    env.tick()
    assert env.tick()["actions"] == [] and gh.merged == []       # checks still running: nothing to do
    gh.checks()
    r = env.tick()
    assert dids(r)[:2] == ["landed", "sent"], r                  # landed, then beta goes out
    landed = r["actions"][0]
    assert landed["pr"] == 7 and landed["commit"] == "abcdef1"
    assert gh.merged == [7] and gh.synced == ["master"]
    assert env.status() == "done"
    ev = env.kinds("factory.landed")[-1]
    assert ev["pr"] == 7 and ev["commit"] == "abcdef1" and ev["url"].endswith("/pull/7")
    assert "landed" not in dids(env.tick()) and len(env.kinds("factory.landed")) == 1   # lands once


def test_a_pull_request_merged_by_hand_still_lands(env, gh):
    approve(env)
    env.tick()
    gh.view.update(state="MERGED", merge_commit="1234567abc")
    r = env.tick()
    assert "landed" in dids(r) and gh.merged == [] and env.status() == "done"


@pytest.mark.parametrize("change, words", [
    (dict(failed=["Python 3.12"]), "checks failed: Python 3.12"),
    (dict(merge_state="DIRTY"), "conflicts with master"),
])
def test_red_checks_or_a_conflict_stop_it_once(env, gh, change, words):
    approve(env)
    env.tick()
    gh.checks(**change)
    r = env.tick()
    assert dids(r) == ["land failed"] and words in r["actions"][0]["errors"][0]
    assert env.status() != "done" and gh.merged == []
    assert env.stage()["stage"] == "stopped"
    assert env.tick()["actions"] == []                           # said once, not every tick
    gh.checks()                                                  # a fix pushed to the PR goes green
    assert "landed" in dids(env.tick())


def test_a_closed_pull_request_stops_it(env, gh):
    approve(env)
    env.tick()
    gh.view.update(state="CLOSED")
    r = env.tick()
    assert dids(r) == ["land failed"] and "closed without merging" in r["actions"][0]["errors"][0]


def test_a_branch_behind_its_base_is_brought_up_to_date(env, gh):
    approve(env)
    env.tick()
    gh.checks(merge_state="BEHIND")
    assert dids(env.tick()) == ["pr updated"] and gh.updated == [7]


def test_land_values_are_checked(env):
    env.edit("commit_on_accept: true\n", "commit_on_accept: true\nland: pull-request\n")
    plan = service.load_plan(env.vault, P)
    assert any(c["code"] == "unknown-value" and "land" in c["msg"] for c in analysis.analyse(plan).checks)
    assert prland.land_mode({"land": "PR "}) == "pr" and prland.land_mode({}) == "merge"


def test_undo_of_a_pull_request_landing_says_how(env, gh):
    approve(env)
    env.tick()
    gh.checks()
    env.tick()
    with pytest.raises(ValueError, match="pull request #7"):
        env.factory.undo(P, "alpha")


def test_summarize_reads_gh_check_rollups():
    v = {"state": "OPEN", "mergeStateStatus": "BLOCKED", "mergeCommit": None, "url": "u", "statusCheckRollup": [
        {"__typename": "CheckRun", "name": "a", "status": "COMPLETED", "conclusion": "SUCCESS"},
        {"__typename": "CheckRun", "name": "b", "status": "IN_PROGRESS", "conclusion": ""},
        {"__typename": "StatusContext", "context": "c", "state": "FAILURE"}]}
    s = prland.summarize(v)
    assert s["pending"] is True and s["failed"] == ["c"] and s["merge_commit"] == "" and s["state"] == "OPEN"
