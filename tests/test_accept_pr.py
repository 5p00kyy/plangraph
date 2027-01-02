"""`land: pr`: accepting a finished task by hand goes through its pull request, like the factory's landing.

A task with its own working copy on a shared plan is committed in that copy, its pull request is found
(open, else merged at the branch's current commit, else closed at it, else opened with the commit's subject
and body), merged when the checks pass, and only then ticked done. A pull request left over from an earlier
send (its head shares only base commits with the branch) is skipped for merged and closed ones, and when open
the accept asks to close it. GitHub is a fake standing in for `prland`'s gh calls; the repo, board and
worktrees come from the reconciler fixture.
"""
import json
import subprocess
import time
from pathlib import Path

import pytest

from plangraph import localnotes, paths, prland, service, shared
from test_reconciler import P, _git, build, env  # noqa: F401

_REAL_LOOKUPS = {name: getattr(prland, name) for name in ("find_open", "find_merged", "find_closed")}


@pytest.fixture(autouse=True)
def _isolation(tmp_path, monkeypatch):
    """Keep machine state (shared.json, owed notes, settings) under this test's tmp_path."""
    for var in ("XDG_STATE_HOME", "XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_CACHE_HOME"):
        monkeypatch.setenv(var, str(tmp_path / var.lower()))
    monkeypatch.setenv("PLANGRAPH_CONFIG", str(tmp_path / "settings.yaml"))
    shared._STATE_CACHE.clear()
    yield
    shared._STATE_CACHE.clear()


class FakeGitHub:
    def __init__(self, monkeypatch):
        self.opened, self.merged, self.synced = [], [], []
        self.open_calls, self.merged_calls, self.closed_calls = [], [], []
        self.pr = None
        self.fail_find = None
        self.fail_status = None
        self.open_error = None
        self.view = {"state": "OPEN", "merge_state": "BLOCKED", "merge_commit": "", "failed": [], "pending": True,
                     "url": "https://github.com/o/r/pull/7"}
        monkeypatch.setattr(prland, "open_pr", self.open_pr)
        monkeypatch.setattr(prland, "find_open", self.find_open)
        monkeypatch.setattr(prland, "find_merged", self.find_merged)
        monkeypatch.setattr(prland, "find_closed", self.find_closed)
        monkeypatch.setattr(prland, "status", self.status)
        monkeypatch.setattr(prland, "SETTLE", 0.0)      # no waiting here; test_settled_* cover the wait
        monkeypatch.setattr(prland, "merge", self.merge)
        monkeypatch.setattr(prland, "sync_base", lambda repo, base: self.synced.append(base) or "")

    def open_pr(self, repo, wt, base, title, body):
        self.opened.append({"base": base, "title": title, "body": body,
                            "head": _git(wt, "log", "-1", "--format=%s")})
        if self.open_error:
            return {"error": self.open_error}
        branch = _git(wt, "rev-parse", "--abbrev-ref", "HEAD")
        head = _git(wt, "rev-parse", "HEAD")
        num = 6 + len(self.opened)
        url = f"https://github.com/o/r/pull/{num}"
        self.pr = {"pr": num, "url": url, "branch": branch, "base": base, "head": head}
        self.view.update(state="OPEN", url=url, merge_commit="")
        return {"pr": num, "url": url, "branch": branch}

    def find_open(self, repo, branch, base=None):
        self.open_calls.append((branch, base))
        if self.fail_find:
            raise self.fail_find
        if (self.pr and self.view["state"] == "OPEN" and self.pr["branch"] == branch
                and (base is None or self.pr["base"] == base)):
            return {"pr": self.pr["pr"], "url": self.pr["url"], "branch": branch, "head": self.pr["head"]}
        return None

    def find_merged(self, repo, branch, sha, base=None):
        self.merged_calls.append((branch, sha, base))
        if self.fail_find:
            raise self.fail_find
        if (self.pr and self.view["state"] == "MERGED" and self.pr["branch"] == branch
                and (base is None or self.pr["base"] == base) and self.pr["head"] == sha):
            return {"pr": self.pr["pr"], "url": self.pr["url"], "branch": branch, "head": sha}
        return None

    def find_closed(self, repo, branch, sha, base=None):
        self.closed_calls.append((branch, sha, base))
        if self.fail_find:
            raise self.fail_find
        if (self.pr and self.view["state"] == "CLOSED" and self.pr["branch"] == branch
                and (base is None or self.pr["base"] == base) and self.pr["head"] == sha):
            return {"pr": self.pr["pr"], "url": self.pr["url"], "branch": branch, "head": sha}
        return None

    def status(self, repo, num):
        if self.fail_status:
            raise self.fail_status
        return dict(self.view)

    def merge(self, repo, num, subject=None, body=None):
        self.merged.append(num)
        self.squash = (subject, body)
        self.view.update(state="MERGED", merge_commit="abcdef1234567")
        return ""

    def checks(self, *, pending=False, failed=(), merge_state="CLEAN", state="OPEN"):
        self.view.update(pending=pending, failed=list(failed), merge_state=merge_state, state=state)


@pytest.fixture()
def gh(env, monkeypatch):
    env.edit("commit_on_accept: true\n", "commit_on_accept: true\nland: pr\n")
    return FakeGitHub(monkeypatch)


def branch_of(wt):
    return _git(wt, "rev-parse", "--abbrev-ref", "HEAD")


def branch_exists(env, branch):
    return subprocess.run(["git", "-C", str(env.repo), "rev-parse", "--verify", "-q", f"refs/heads/{branch}"],
                          capture_output=True).returncode == 0


def sent(env):
    """Alpha is sent: its card is running and its own worktree exists."""
    r = env.tick()
    assert [a["did"] for a in r["actions"]] == ["sent"], r
    env.board.set(env.card(), "running")
    return env.wt()


def dids(r):
    return [a["did"] for a in r["actions"]]


def approve(env):
    r = env.tick()
    assert dids(r) == ["sent"], r
    c = env.card()
    env.board.set(c, "running")
    build(env, 3)
    env.board.builder_ships(c)
    env.board.reviewer_approves(c)
    return c


def make_shared(env, monkeypatch, offline):
    """Register the plan as shared with faked pull/push; `offline` is a one-item dict toggled by the test."""
    from plangraph.model import sha
    clone = env.repo.parent / "clone"
    clone.mkdir(exist_ok=True)
    plan = service.load_plan(env.vault, P)
    notes_meta = {k: plan.meta[k] for k in localnotes.META_KEYS if str(plan.meta.get(k) or "").strip()}
    notes_nodes = {n.id: {k: n.f(k) for k in localnotes.NODE_KEYS if str(n.f(k) or "").strip()}
                   for n in plan.nodes.values()}
    d = paths.state_dir()
    d.mkdir(parents=True, exist_ok=True)
    text = (env.vault / P).read_text(encoding="utf-8")
    (d / shared.STATE_NAME).write_text(
        json.dumps({P: {"url": "https://example.test/repo", "clone": str(clone), "seen": sha(text)}}),
        encoding="utf-8")
    shared._STATE_CACHE.clear()
    for k, v in notes_meta.items():
        localnotes.set_meta(P, k, v)
    for nid, vals in notes_nodes.items():
        for k, v in vals.items():
            localnotes.set_node(P, nid, k, v)

    def pull(rel):
        if offline["on"]:
            raise shared.Offline("GitHub can't be reached, so the plan couldn't be synced.")
        return False

    def push(rel, text, message):
        if offline["on"]:
            raise shared.Offline("GitHub can't be reached, so the plan couldn't be synced.")
        return True

    monkeypatch.setattr(shared, "pull", pull)
    monkeypatch.setattr(shared, "push", push)


# ---- accepting through the pull request ----------------------------------------------------------------

def test_accept_opens_merges_and_ticks_once(env, gh):
    wt = sent(env)
    (wt / "a.py").write_text("A = 3\n")
    _git(wt, "add", "a.py")
    _git(wt, "commit", "-qm", "Keep the counter in step\n\nRead it again after each write.")
    branch = branch_of(wt)
    master = _git(env.repo, "rev-parse", "master")
    gh.checks(pending=False, merge_state="CLEAN")

    out = service.accept(P, "alpha")

    assert out["commit"] == "abcdef1" and "owed" not in out
    assert gh.opened == [{"base": "master", "title": "Keep the counter in step",
                          "body": "Read it again after each write.", "head": "Keep the counter in step"}]
    assert gh.merged == [7] and gh.synced == ["master"]
    assert _git(env.repo, "rev-parse", "master") == master          # never merged into locally
    assert (env.repo / "a.py").read_text() == "A = 1\n"
    assert env.status() == "done"
    assert not wt.exists() and not branch_exists(env, branch)
    act = env.kinds("owner.action")[-1]
    assert act["action"] == "accept" and act["commit"] == "abcdef1"


def test_running_checks_tick_nothing_and_the_second_accept_finishes_it(env, gh):
    wt = sent(env)
    build(env, 3)
    branch = branch_of(wt)

    with pytest.raises(ValueError) as ei:
        service.accept(P, "alpha")
    assert str(ei.value) == ("Pull request #7 is open and its checks are running: "
                             "https://github.com/o/r/pull/7. Accept again when they pass.")
    assert env.status() != "done" and gh.merged == [] and len(gh.opened) == 1
    assert wt.is_dir() and branch_exists(env, branch) and (env.repo / "a.py").read_text() == "A = 1\n"

    gh.checks()                                     # the checks pass
    out = service.accept(P, "alpha")
    assert out["commit"] == "abcdef1"
    assert len(gh.opened) == 1                      # accepting twice never opens a second pull request
    assert gh.merged == [7] and gh.synced == ["master"]
    assert env.status() == "done"
    assert not wt.exists() and not branch_exists(env, branch)


def test_red_checks_are_named_and_tick_nothing(env, gh):
    wt = sent(env)
    build(env, 3)
    gh.checks(pending=False, failed=["Python 3.12", "lint"], merge_state="CLEAN")

    with pytest.raises(ValueError) as ei:
        service.accept(P, "alpha")
    msg = str(ei.value)
    assert "failed" in msg and "Python 3.12" in msg and "lint" in msg
    assert env.status() != "done" and gh.merged == [] and wt.is_dir()


def test_failed_checks_are_named_while_other_checks_are_still_running(env, gh):
    wt = sent(env)
    build(env, 3)
    gh.checks(pending=True, failed=["lint"], merge_state="CLEAN")

    with pytest.raises(ValueError) as ei:
        service.accept(P, "alpha")
    msg = str(ei.value)
    assert "failed checks: lint" in msg and "still running" in msg
    assert env.status() != "done" and gh.merged == [] and wt.is_dir()


def test_a_conflict_says_so_and_ticks_nothing(env, gh):
    wt = sent(env)
    build(env, 3)
    gh.checks(pending=False, merge_state="DIRTY")

    with pytest.raises(ValueError) as ei:
        service.accept(P, "alpha")
    assert "conflicts with master" in str(ei.value)
    assert env.status() != "done" and gh.merged == [] and wt.is_dir()


def test_a_pull_request_closed_by_hand_says_so_and_ticks_nothing(env, gh):
    wt = sent(env)
    build(env, 3)
    with pytest.raises(ValueError):                 # opens #7 while the checks run
        service.accept(P, "alpha")
    gh.view.update(state="CLOSED", pending=False)

    with pytest.raises(ValueError) as ei:
        service.accept(P, "alpha")
    assert "closed without merging" in str(ei.value)
    assert len(gh.opened) == 1 and gh.merged == [] and env.status() != "done" and wt.is_dir()


def test_a_pull_request_merged_by_hand_before_the_accept_finishes_it(env, gh):
    wt = sent(env)
    build(env, 3)
    branch = branch_of(wt)
    with pytest.raises(ValueError):                 # opens #7 while the checks run
        service.accept(P, "alpha")
    gh.view.update(state="MERGED", merge_commit="1234567abc")

    out = service.accept(P, "alpha")

    assert out["commit"] == "1234567"
    assert gh.merged == [] and len(gh.opened) == 1
    assert gh.synced == ["master"] and env.status() == "done"
    assert not wt.exists() and not branch_exists(env, branch)


@pytest.mark.parametrize("failure", [FileNotFoundError("gh"), RuntimeError("gh: HTTP 500")])
def test_gh_missing_or_refusing_keeps_the_working_copy_and_ticks_nothing(env, gh, failure):
    wt = sent(env)
    build(env, 3)
    branch = branch_of(wt)
    gh.fail_find = failure

    with pytest.raises(ValueError) as ei:
        service.accept(P, "alpha")
    assert str(failure) in str(ei.value)
    assert env.status() != "done" and gh.opened == [] and gh.merged == []
    assert wt.is_dir() and branch_exists(env, branch) and (env.repo / "a.py").read_text() == "A = 1\n"


def test_a_changed_retry_refuses_an_outdated_pull_request_until_the_branch_is_pushed(env, gh):
    wt = sent(env)
    build(env, 3)
    branch = branch_of(wt)
    with pytest.raises(ValueError):                 # opens #7 while the checks run
        service.accept(P, "alpha")
    stale = _git(wt, "rev-parse", "HEAD")
    (wt / "a.py").write_text("A = 4\n")             # more work after the pull request went up
    gh.checks(pending=False, merge_state="CLEAN")   # the checks pass

    with pytest.raises(ValueError) as ei:
        service.accept(P, "alpha")
    msg = str(ei.value)
    assert "does not include the latest work" in msg and "Push" in msg and branch in msg
    assert env.status() != "done" and gh.merged == [] and len(gh.opened) == 1
    assert wt.is_dir() and branch_exists(env, branch)
    head = _git(wt, "rev-parse", "HEAD")
    assert head != stale and _git(wt, "show", f"{head}:a.py") == "A = 4"

    gh.pr["head"] = head                            # the branch is pushed: the pull request has the new work
    out = service.accept(P, "alpha")
    assert out["commit"] == "abcdef1" and env.status() == "done"
    assert len(gh.opened) == 1 and gh.merged == [7]
    assert not wt.exists() and not branch_exists(env, branch)


def test_a_pull_request_merged_into_another_base_is_not_this_tasks_merge(env, gh):
    wt = sent(env)
    build(env, 3)
    with pytest.raises(ValueError):                 # opens #7 while the checks run
        service.accept(P, "alpha")
    gh.pr["base"] = "release"                       # #7 was merged into another branch, not the plan's base
    gh.view.update(state="MERGED", merge_commit="1234567abc")
    gh.checks(pending=False, merge_state="CLEAN")

    out = service.accept(P, "alpha")

    assert [o["base"] for o in gh.opened] == ["master", "master"]
    assert any(base == "master" for _, _, base in gh.merged_calls)
    assert gh.merged == [8] and out["commit"] == "abcdef1"     # #7's merge did not tick the task
    assert env.status() == "done" and not wt.exists()


@pytest.mark.parametrize("already_open", [False, True])
def test_a_process_in_the_copy_defers_the_tick_and_the_retry_does_not_merge_twice(env, gh, already_open):
    wt = sent(env)
    build(env, 3)
    branch = branch_of(wt)
    if already_open:                                # the pull request was opened before this accept
        with pytest.raises(ValueError):
            service.accept(P, "alpha")
        assert len(gh.opened) == 1 and gh.merged == []
    gh.checks(pending=False, merge_state="CLEAN")
    proc = subprocess.Popen(["sleep", "60"], cwd=str(wt))
    try:
        deadline = time.monotonic() + 5
        while proc.pid not in env.factory.procs_in(wt) and time.monotonic() < deadline:
            time.sleep(0.05)
        assert proc.pid in env.factory.procs_in(wt)

        with pytest.raises(ValueError) as ei:
            service.accept(P, "alpha")
        msg = str(ei.value)
        assert str(proc.pid) in msg and "Accept again" in msg and "kept" in msg
        assert env.status() != "done" and gh.merged == [7] and len(gh.opened) == 1
        assert wt.is_dir() and branch_exists(env, branch)
        kept = env.kinds("factory.kept_copy")[-1]
        assert kept["kind"] == "factory.kept_copy" and kept["where"] == "landing", kept
        assert kept["worktree"] == str(wt) and proc.pid in kept["pids"], kept
        assert kept["node"] == "alpha" and kept["plan"] == P, kept
    finally:
        proc.terminate()
        proc.wait(timeout=10)

    out = service.accept(P, "alpha")
    assert out["commit"] == "abcdef1" and env.status() == "done"
    assert gh.merged == [7] and len(gh.opened) == 1                # one pull request, one merge, one tick
    assert not wt.exists() and not branch_exists(env, branch)
    assert len([e for e in env.kinds("owner.action") if e.get("action") == "accept"]) == 1


def test_without_commit_on_accept_uncommitted_task_files_refuse_before_merging(env, gh):
    env.edit("commit_on_accept: true\n", "")        # the plan does not commit the task's files on accept
    wt = sent(env)
    build(env, 3)
    _git(wt, "add", "a.py")
    _git(wt, "commit", "-qm", "Commit the first part")      # a task commit sits on the branch...
    (wt / "a.py").write_text("A = 4\n")                     # ...and more work is left uncommitted in the copy
    branch = branch_of(wt)
    gh.checks(pending=False, merge_state="CLEAN")

    with pytest.raises(ValueError) as ei:
        service.accept(P, "alpha")
    msg = str(ei.value)
    assert "uncommitted changes" in msg and "a.py" in msg and "commit_on_accept: true" in msg
    assert env.status() != "done" and gh.opened == [] and gh.merged == []
    assert wt.is_dir() and branch_exists(env, branch) and (wt / "a.py").read_text() == "A = 4\n"

    _git(wt, "commit", "-qam", "Finish the work")           # the person commits what was left
    out = service.accept(P, "alpha")
    assert out["commit"] == "abcdef1" and env.status() == "done"
    assert len(gh.opened) == 1 and gh.merged == [7] and gh.synced == ["master"]
    assert not wt.exists() and not branch_exists(env, branch)


def test_open_pr_error_keeps_the_working_copy_and_ticks_nothing(env, gh):
    wt = sent(env)
    build(env, 3)
    branch = branch_of(wt)
    gh.open_error = "pushing master failed: permission denied"

    with pytest.raises(ValueError) as ei:
        service.accept(P, "alpha")
    assert "permission denied" in str(ei.value)
    assert env.status() != "done" and gh.merged == []
    assert wt.is_dir() and branch_exists(env, branch)


def test_gh_failing_to_read_the_pull_request_ticks_nothing(env, gh):
    wt = sent(env)
    build(env, 3)
    branch = branch_of(wt)
    gh.fail_status = RuntimeError("gh: HTTP 503")

    with pytest.raises(ValueError) as ei:
        service.accept(P, "alpha")
    assert "HTTP 503" in str(ei.value)
    assert env.status() != "done" and gh.merged == []
    assert wt.is_dir() and branch_exists(env, branch)


def test_github_unreachable_for_the_plan_tick_leaves_an_owed_tick(env, gh, monkeypatch):
    wt = sent(env)
    build(env, 3)
    branch = branch_of(wt)
    offline = {"on": True}
    make_shared(env, monkeypatch, offline)
    gh.checks(pending=False, merge_state="CLEAN")

    out = service.accept(P, "alpha")

    assert out["owed"] is True and out["message"] == service.OWED_MESSAGE and out["commit"] == "abcdef1"
    assert localnotes.owed(P) == [{"node": "alpha", "status": "done"}]
    assert env.status() != "done" and "status:: done" not in (env.vault / P).read_text(encoding="utf-8")
    assert gh.merged == [7] and gh.synced == ["master"]
    assert not wt.exists() and not branch_exists(env, branch)

    offline["on"] = False
    actions = service.retry_owed(P)
    assert [a["did"] for a in actions] == ["owed landed"]
    assert env.status() == "done" and localnotes.owed(P) == []


# ---- the lookups themselves, through fake gh -------------------------------------------------------------

def real_lookups(monkeypatch, rows):
    """Accept uses prland's real lookups, with gh pr list answering `rows` keyed by state; status, merge, sync_base
    and open_pr stay the FakeGitHub ones."""
    for name, fn in _REAL_LOOKUPS.items():
        monkeypatch.setattr(prland, name, fn)
    calls = []

    def fake_gh(*args, **kw):
        calls.append(args)
        state = args[args.index("--state") + 1]
        return subprocess.CompletedProcess(list(args), 0, json.dumps(rows.get(state, [])), "")

    monkeypatch.setattr(prland, "_gh", fake_gh)
    monkeypatch.setattr(prland, "slug", lambda repo: "o/r")
    return calls


def origin_with_pr_head(env, wt, number, kind):
    """A bare origin holding refs/pull/<number>/head for a commit env.repo does not have. 'ahead' is a descendant
    of the worktree's HEAD; 'earlier' commits on the base branch's side (an earlier send sharing only base
    commits with HEAD); 'diverged' commits on top of a task commit on the branch that is not on base, so the
    two heads share task work but neither contains the other. Returns that commit."""
    origin = env.repo.parent / "origin.git"
    if not origin.exists():
        subprocess.run(["git", "init", "--bare", "-q", str(origin)], check=True)
        _git(origin, "symbolic-ref", "HEAD", "refs/heads/master")
        _git(env.repo, "remote", "add", "origin", str(origin))
    branch = branch_of(wt)
    if kind == "diverged":
        (wt / "part.txt").write_text("part\n")
        _git(wt, "add", "part.txt")
        _git(wt, "commit", "-qm", "First part of the work")       # a task commit that is not on base
    _git(env.repo, "push", "-q", "origin", "master", f"{branch}:refs/heads/{branch}")
    other = env.repo.parent / f"other-{number}-{kind}"
    _git(env.repo.parent, "clone", "-q", str(origin), str(other))
    _git(other, "fetch", "-q", "origin")
    if kind == "ahead":
        _git(other, "checkout", "-q", "-B", branch, f"origin/{branch}")
        (other / "later.txt").write_text("later\n")
        _git(other, "add", "later.txt")
        _git(other, "commit", "-qm", "A later fix on the pull request")
    elif kind == "diverged":
        _git(other, "checkout", "-q", "-B", branch, f"origin/{branch}")
        (other / "later.txt").write_text("later\n")
        _git(other, "add", "later.txt")
        _git(other, "commit", "-qm", "A fix on the pull request on top of the task's first commit")
    else:
        _git(other, "checkout", "-q", "-B", "elsewhere", "origin/master")
        (other / "elsewhere.txt").write_text("elsewhere\n")
        _git(other, "add", "elsewhere.txt")
        _git(other, "commit", "-qm", "Another change")
    head = _git(other, "rev-parse", "HEAD")
    _git(other, "push", "-q", "-f", "origin", f"{head}:refs/pull/{number}/head")
    return head


def test_a_pull_request_ahead_of_the_branch_merges_once_and_ticks(env, gh, monkeypatch):
    wt = sent(env)
    build(env, 3)
    _git(wt, "add", "a.py")
    _git(wt, "commit", "-qm", "Keep the counter in step")
    branch = branch_of(wt)
    local = _git(wt, "rev-parse", "HEAD")
    head = origin_with_pr_head(env, wt, 7, "ahead")      # the factory's update-branch, or a fix pushed to the PR
    assert head != local
    assert subprocess.run(["git", "-C", str(env.repo), "cat-file", "-e", head],
                          capture_output=True).returncode != 0       # the head is only on origin until fetched
    real_lookups(monkeypatch, {"open": [{"number": 7, "url": "https://github.com/o/r/pull/7", "headRefOid": head}]})
    gh.checks(pending=False, merge_state="CLEAN")

    out = service.accept(P, "alpha")

    assert out["commit"] == "abcdef1" and env.status() == "done"
    assert gh.opened == [] and gh.merged == [7] and gh.synced == ["master"]
    assert not wt.exists() and not branch_exists(env, branch)


def test_a_pull_request_ahead_of_the_branch_merged_by_hand_ticks_with_one_pull_request(env, gh, monkeypatch):
    wt = sent(env)
    build(env, 3)
    _git(wt, "add", "a.py")
    _git(wt, "commit", "-qm", "Keep the counter in step")
    branch = branch_of(wt)
    head = origin_with_pr_head(env, wt, 7, "ahead")
    calls = real_lookups(monkeypatch, {"merged": [
        {"number": 7, "url": "https://github.com/o/r/pull/7", "headRefOid": head}]})
    gh.view.update(state="MERGED", merge_commit="1234567abc")

    out = service.accept(P, "alpha")

    assert out["commit"] == "1234567" and env.status() == "done"
    assert gh.opened == [] and gh.merged == [] and gh.synced == ["master"]
    assert [c[c.index("--state") + 1] for c in calls] == ["open", "merged"]
    assert not wt.exists() and not branch_exists(env, branch)


def test_a_diverged_pull_request_head_is_refused_without_a_second_pull_request(env, gh, monkeypatch):
    wt = sent(env)
    build(env, 3)
    branch = branch_of(wt)
    head = origin_with_pr_head(env, wt, 7, "diverged")
    real_lookups(monkeypatch, {"open": [{"number": 7, "url": "https://github.com/o/r/pull/7", "headRefOid": head}]})
    gh.checks(pending=False, merge_state="CLEAN")

    with pytest.raises(ValueError) as ei:
        service.accept(P, "alpha")
    msg = str(ei.value)
    assert "does not include the latest work" in msg and "merge" in msg
    assert env.status() != "done" and gh.opened == [] and gh.merged == []
    assert wt.is_dir() and branch_exists(env, branch)


def test_a_merged_pull_request_with_a_diverged_head_is_refused_not_reopened(env, gh, monkeypatch):
    wt = sent(env)
    build(env, 3)
    branch = branch_of(wt)
    head = origin_with_pr_head(env, wt, 7, "diverged")
    real_lookups(monkeypatch, {"merged": [
        {"number": 7, "url": "https://github.com/o/r/pull/7", "headRefOid": head}]})
    gh.view.update(state="MERGED", merge_commit="1234567abc")

    with pytest.raises(ValueError) as ei:
        service.accept(P, "alpha")
    assert "has diverged" in str(ei.value)
    assert env.status() != "done" and gh.opened == [] and gh.merged == []
    assert wt.is_dir() and branch_exists(env, branch)


def test_a_redo_after_an_earlier_merged_pull_request_opens_one_new_pull_request(env, gh, monkeypatch):
    wt = sent(env)
    build(env, 3)
    branch = branch_of(wt)
    earlier = origin_with_pr_head(env, wt, 3, "earlier")       # the first send was merged and reverted
    real_lookups(monkeypatch, {"merged": [
        {"number": 3, "url": "https://github.com/o/r/pull/3", "headRefOid": earlier}]})
    gh.checks(pending=False, merge_state="CLEAN")

    out = service.accept(P, "alpha")

    assert out["commit"] == "abcdef1" and env.status() == "done"
    assert len(gh.opened) == 1 and gh.opened[0]["base"] == "master"
    assert gh.merged == [7] and gh.synced == ["master"]
    assert not wt.exists() and not branch_exists(env, branch)


def test_a_redo_after_an_earlier_closed_pull_request_opens_one_new_pull_request(env, gh, monkeypatch):
    wt = sent(env)
    build(env, 3)
    branch = branch_of(wt)
    earlier = origin_with_pr_head(env, wt, 3, "earlier")       # the first send was closed and the task redone
    real_lookups(monkeypatch, {"closed": [
        {"number": 3, "url": "https://github.com/o/r/pull/3", "headRefOid": earlier, "state": "CLOSED"}]})
    gh.checks(pending=False, merge_state="CLEAN")

    out = service.accept(P, "alpha")

    assert out["commit"] == "abcdef1" and env.status() == "done"
    assert len(gh.opened) == 1 and gh.merged == [7] and gh.synced == ["master"]
    assert not wt.exists() and not branch_exists(env, branch)


def test_an_open_pull_request_from_an_earlier_send_says_to_close_it_then_accept_again(env, gh, monkeypatch):
    wt = sent(env)
    build(env, 3)
    branch = branch_of(wt)
    earlier = origin_with_pr_head(env, wt, 3, "earlier")       # left open by an earlier round of the same task
    rows = {"open": [{"number": 3, "url": "https://github.com/o/r/pull/3", "headRefOid": earlier}]}
    real_lookups(monkeypatch, rows)
    gh.checks(pending=False, merge_state="CLEAN")

    with pytest.raises(ValueError) as ei:
        service.accept(P, "alpha")
    msg = str(ei.value)
    assert "earlier send" in msg and "Close that pull request" in msg and "merge" not in msg
    assert env.status() != "done" and gh.opened == [] and gh.merged == []
    assert wt.is_dir() and branch_exists(env, branch)

    rows["open"] = []
    rows["closed"] = [{"number": 3, "url": "https://github.com/o/r/pull/3", "headRefOid": earlier,
                       "state": "CLOSED"}]
    out = service.accept(P, "alpha")

    assert out["commit"] == "abcdef1" and env.status() == "done"
    assert len(gh.opened) == 1 and gh.merged == [7] and gh.synced == ["master"]
    assert not wt.exists() and not branch_exists(env, branch)


@pytest.mark.parametrize("state, view", [("open", "OPEN"), ("merged", "MERGED")])
def test_ancestry_that_cannot_be_checked_refuses_and_opens_nothing(env, gh, monkeypatch, state, view):
    wt = sent(env)
    build(env, 3)
    branch = branch_of(wt)
    real_lookups(monkeypatch, {state: [
        {"number": 7, "url": "https://github.com/o/r/pull/7", "headRefOid": "0" * 40}]})
    gh.view.update(state=view, merge_commit="1234567abc")

    with pytest.raises(ValueError) as ei:
        service.accept(P, "alpha")
    assert "could not check" in str(ei.value) and "Accept again" in str(ei.value)
    assert env.status() != "done" and gh.opened == [] and gh.merged == []
    assert wt.is_dir() and branch_exists(env, branch)


def test_find_lookups_ask_gh_for_the_plan_base_and_match_the_head(monkeypatch, tmp_path):
    repo = tmp_path / "r"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "master")
    (repo / "a.py").write_text("A = 1\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "init")
    _git(repo, "checkout", "-qb", "feat/a")
    (repo / "a.py").write_text("A = 2\n")
    _git(repo, "commit", "-qam", "work")
    head = _git(repo, "rev-parse", "HEAD")
    (repo / "a.py").write_text("A = 3\n")
    _git(repo, "commit", "-qam", "later fix on the pull request")
    ahead = _git(repo, "rev-parse", "HEAD")
    (repo / "a.py").write_text("A = 4\n")
    _git(repo, "commit", "-qam", "local work the pull request lacks")
    local = _git(repo, "rev-parse", "HEAD")
    _git(repo, "checkout", "-q", "master")
    (repo / "b.py").write_text("B = 2\n")
    _git(repo, "add", "b.py")
    _git(repo, "commit", "-qm", "elsewhere")
    earlier = _git(repo, "rev-parse", "HEAD")          # an earlier send: shares only base commits with local
    _git(repo, "checkout", "-q", "-b", "side", head)   # head is a task commit that is not on master
    (repo / "c.py").write_text("C = 1\n")
    _git(repo, "add", "c.py")
    _git(repo, "commit", "-qm", "another take on the task")
    diverged = _git(repo, "rev-parse", "HEAD")
    rows = {
        "open": [{"number": 3, "url": "https://x/pull/3", "headRefOid": head}],
        "merged": [{"number": 4, "url": "https://x/pull/4", "headRefOid": ahead},
                   {"number": 5, "url": "https://x/pull/5", "headRefOid": head}],
        "closed": [{"number": 6, "url": "https://x/pull/6", "headRefOid": ahead, "state": "CLOSED"},
                   {"number": 7, "url": "https://x/pull/7", "headRefOid": head, "state": "MERGED"}],
    }
    calls = []

    def fake_gh(*args, **kw):
        calls.append(args)
        state = args[args.index("--state") + 1]
        return subprocess.CompletedProcess(list(args), 0, json.dumps(rows[state]), "")

    monkeypatch.setattr(prland, "_gh", fake_gh)
    monkeypatch.setattr(prland, "slug", lambda repo: "o/r")
    url = str(repo)

    def arg(args, flag):
        return args[args.index(flag) + 1]

    assert prland.find_open(url, "feat/a", "master") == {
        "pr": 3, "url": "https://x/pull/3", "branch": "feat/a", "head": head}
    assert arg(calls[-1], "--state") == "open" and arg(calls[-1], "--base") == "master"
    assert "headRefOid" in arg(calls[-1], "--json")

    # an exact head or a descendant head carries the local commit; the exact one is preferred
    assert prland.find_merged(url, "feat/a", head, "master") == {
        "pr": 5, "url": "https://x/pull/5", "branch": "feat/a", "head": head}
    assert arg(calls[-1], "--state") == "merged" and arg(calls[-1], "--base") == "master"
    m = prland.find_merged(url, "feat/a", head, "master")
    assert m and m["pr"] == 5
    assert prland.find_merged(url, "feat/a", local, "master") is None   # both merged heads lack local work

    assert prland.find_closed(url, "feat/a", head, "master") == {
        "pr": 6, "url": "https://x/pull/6", "branch": "feat/a", "head": ahead}
    assert arg(calls[-1], "--state") == "closed" and arg(calls[-1], "--base") == "master"
    c = prland.find_closed(url, "feat/a", ahead, "master")
    assert c and c["pr"] == 6
    assert prland.find_closed(url, "feat/a", local, "master") is None   # both closed rows predate local work

    # a merged or closed pull request left over from an earlier send is ignored: a new one can be opened
    rows["merged"].append({"number": 9, "url": "https://x/pull/9", "headRefOid": earlier})
    rows["closed"].append({"number": 10, "url": "https://x/pull/10", "headRefOid": earlier, "state": "CLOSED"})
    assert prland.find_merged(url, "feat/a", local, "master") is None
    assert prland.find_closed(url, "feat/a", local, "master") is None

    # a merged pull request that diverged over a task commit not on base is still refused
    rows["merged"].append({"number": 8, "url": "https://x/pull/8", "headRefOid": diverged})
    with pytest.raises(prland.HeadMismatch) as ei:
        prland.find_merged(url, "feat/a", local, "master")
    assert ei.value.number == 8 and ei.value.relation == "diverged"


def test_a_lookup_gh_refuses_so_accept_keeps_the_work(env, gh, monkeypatch):
    wt = sent(env)
    build(env, 3)
    branch = branch_of(wt)
    _git(env.repo, "remote", "add", "origin", "https://github.com/o/r.git")
    for name, fn in _REAL_LOOKUPS.items():
        monkeypatch.setattr(prland, name, fn)

    def refusing_gh(*args, **kw):
        return subprocess.CompletedProcess(list(args), 1, "", "HTTP 500: Bad Gateway")

    monkeypatch.setattr(prland, "_gh", refusing_gh)

    with pytest.raises(ValueError) as ei:
        service.accept(P, "alpha")
    assert "HTTP 500" in str(ei.value) and "Accept again" in str(ei.value)
    assert env.status() != "done" and gh.opened == [] and gh.merged == []
    assert wt.is_dir() and branch_exists(env, branch)


# ---- what stays as it was --------------------------------------------------------------------------------

def test_land_merge_is_unchanged(env, monkeypatch):
    def no_pr(*a, **k):
        raise AssertionError("land: merge must not use pull requests")

    for name in ("open_pr", "find_open", "find_merged", "find_closed", "status", "merge"):
        monkeypatch.setattr(prland, name, no_pr)
    wt = sent(env)
    build(env, 3)
    branch = branch_of(wt)

    out = service.accept(P, "alpha")

    assert env.status() == "done"
    assert (env.repo / "a.py").read_text() == "A = 3\n"
    assert out["commit"] == _git(env.repo, "rev-parse", "--short", "master")
    assert not wt.exists() and not branch_exists(env, branch)


def test_a_task_without_a_working_copy_on_land_pr_behaves_as_today(env, gh):
    (env.repo / "b.py").write_text("B = 2\n")       # beta has no card and no worktree::

    out = service.accept(P, "beta")

    assert env.status("beta") == "done"
    assert out["commit"] == _git(env.repo, "rev-parse", "--short", "master")
    assert (env.repo / "b.py").read_text() == "B = 2\n"
    assert gh.opened == [] and gh.merged == [] and gh.open_calls == [] and gh.merged_calls == []


# ---- the factory opened it first -------------------------------------------------------------------------

def test_the_factory_opened_the_pull_request_and_accept_by_hand_uses_it(env, gh):
    approve(env)
    wt = env.wt()
    branch = branch_of(wt)
    r = env.tick()
    assert dids(r)[:3] == ["verified", "decided", "pr opened"], r
    assert len(gh.opened) == 1 and env.status() != "done" and wt.is_dir()

    with pytest.raises(ValueError) as ei:           # accepting while the checks run
        service.accept(P, "alpha")
    assert str(ei.value) == ("Pull request #7 is open and its checks are running: "
                             "https://github.com/o/r/pull/7. Accept again when they pass.")
    assert len(gh.opened) == 1 and gh.merged == []

    gh.checks()                                     # the checks pass; the person accepts by hand
    out = service.accept(P, "alpha")
    assert out["commit"] == "abcdef1" and env.status() == "done"
    assert len(gh.opened) == 1 and gh.merged == [7] and gh.synced == ["master"]
    assert not wt.exists() and not branch_exists(env, branch)
    assert "landed" not in dids(env.tick())         # the factory has nothing left to land
    assert len(gh.opened) == 1 and gh.merged == [7]
    assert len([e for e in env.kinds("owner.action") if e.get("action") == "accept"]) == 1
    assert env.kinds("factory.landed") == []


def _answers(*views):
    """A `read` that gives each view in turn, then the last one again, and the sleeps it was asked for."""
    left, slept = list(views), []
    return (lambda: dict(left.pop(0) if len(left) > 1 else left[0])), slept


def _view(**over):
    return {"state": "OPEN", "merge_state": "CLEAN", "merge_commit": "", "failed": [], "pending": False,
            "checks": 0, "url": "", **over}


def test_settled_waits_while_github_is_still_deciding():
    read, slept = _answers(_view(merge_state="UNKNOWN"), _view(merge_state="UNKNOWN"), _view(checks=1))
    assert prland.settled(read, False, slept.append)["merge_state"] == "CLEAN" and len(slept) == 2


def test_settled_does_not_take_a_new_pull_request_with_no_checks_yet_as_passed():
    read, slept = _answers(_view(), _view(checks=1, pending=True, merge_state="UNSTABLE"))
    assert prland.settled(read, True, slept.append)["pending"] is True and len(slept) == 1


def test_settled_goes_on_when_the_repository_has_no_checks():
    read, slept = _answers(_view())
    assert prland.settled(read, True, slept.append)["merge_state"] == "CLEAN"
    assert sum(slept) == prland.CHECKS_APPEAR
    slept.clear()
    prland.settled(read, False, slept.append)
    assert slept == []                       # an older pull request without checks is not waited for


def test_settled_gives_up_when_github_never_decides():
    read, slept = _answers(_view(merge_state="UNKNOWN"))
    assert prland.settled(read, False, slept.append)["merge_state"] == "UNKNOWN"
    assert sum(slept) == prland.SETTLE
