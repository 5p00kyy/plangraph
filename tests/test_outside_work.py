"""See work in a shared plan's repository that no task of the plan made.

Covers `outside.scan`: open pull requests, pull requests merged in the last 14 days and branches
pushed in the last 14 days, the exclusion of branches a task of the plan names (recorded by
`dispatch.branch_of`, the `<type>/<task id>` name with its numeric suffix, or a node's
`branch::`), open tasks whose `code::` anchors a change falls under (including anchors inherited
from a section), the wide cases (more than 40 files, and one long-lived branch merged into another)
which touch nothing, the five-minute cache, a failing `gh`, and a branch pushed by the other
person since this machine last fetched. Real temporary git repositories and a fake `gh`; no test
touches the network.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
from datetime import datetime, timezone
from pathlib import Path

import pytest

from plangraph import dispatch, journal, localnotes, outside, service, shared

REL = "Shared/app.md"
NOW = 1794240000                       # a fixed clock, so the 14-day window is deterministic
GITHUB = "https://github.com/alice-labs/app"

PLAN = """---
type: plan
workspace: worktrees:main
repo: {repo}
---
# Two people

## Payment page
id:: payment-page
status:: next
code:: src/a.py

## Docs refresh
id:: docs-refresh
status:: next
code:: docs/

## Done thing
id:: done-thing
status:: done
code:: src/b.py

## Fix the landing lock
id:: landing-lock
type:: fix
status:: next
code:: tests/test_a.py

## Area
code:: src/pkg/

### A child task
id:: child-task
status:: next

## Explicit branch
id:: explicit-task
status:: next
branch:: hotfix/urgent
"""

PLAIN = """---
type: plan
---
# Plain plan

## One task
id:: one
status:: next
code:: src/a.py
"""


def iso(days_ago: float) -> str:
    return datetime.fromtimestamp(NOW - days_ago * 86400.0, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%S+00:00")


def git(cwd, *args: str, who: str = "alice", when: str | None = None) -> str:
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env["GIT_CONFIG_NOSYSTEM"] = "1"
    env["GIT_CONFIG_GLOBAL"] = os.devnull
    if when:
        env["GIT_AUTHOR_DATE"] = when
        env["GIT_COMMITTER_DATE"] = when
    cmd = ["git", "-C", str(cwd), "-c", f"user.name={who}", "-c", f"user.email={who}@example.com",
           "-c", "commit.gpgsign=false", *args]
    r = subprocess.run(cmd, capture_output=True, text=True, env=env, timeout=120)
    assert r.returncode == 0, (cmd, r.stderr, r.stdout)
    return r.stdout.strip()


def commit_branch(repo, branch: str, files: dict[str, str], message: str, who: str = "bo",
                  when: str | None = None, base: str = "main") -> None:
    git(repo, "checkout", "-q", "-b", branch, base)
    for path, text in files.items():
        p = Path(repo) / path
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", message, who=who, when=when)
    git(repo, "push", "-q", "origin", branch)
    git(repo, "checkout", "-q", base)


def pr(num: int, title: str, head: str, *, base: str = "main", state: str = "OPEN",
       merged: str | None = None, files: list[str] | None = None, who: str = "bo",
       created: str | None = None, closed: str | None = None) -> dict:
    return {"number": num, "title": title, "url": f"https://github.com/alice-labs/app/pull/{num}",
            "author": {"login": who}, "headRefName": head, "baseRefName": base,
            "files": [{"path": f} for f in (files or [])], "state": state, "mergedAt": merged,
            "createdAt": created, "closedAt": closed}


@pytest.fixture
def lab(tmp_path, monkeypatch):
    vault = tmp_path / "vault"
    vault.mkdir()
    monkeypatch.setenv("PLANGRAPH_VAULT", str(vault))
    monkeypatch.setenv("PLANGRAPH_JOURNAL_DIR", str(tmp_path / "journal"))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setattr(service, "VAULT", vault)
    shared._STATE_CACHE.clear()
    journal._ENTRY_CACHE.clear()
    outside._CACHE.clear()
    monkeypatch.setattr(outside, "_now", lambda: NOW)

    origin = tmp_path / "origin.git"
    git(tmp_path, "init", "-q", "--bare", "--initial-branch=main", str(origin))

    seed = tmp_path / "seed"
    seed.mkdir()
    git(seed, "init", "-q", "-b", "main")
    for path, text in {"src/a.py": "A = 1\n", "src/b.py": "B = 1\n", "docs/guide.md": "# Guide\n",
                       "src/pkg/x.py": "X = 1\n", "tests/test_a.py": "def test_a(): pass\n",
                       "README.md": "# App\n"}.items():
        p = seed / path
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)
    git(seed, "add", "-A")
    git(seed, "commit", "-qm", "Start the repository", when=iso(1))
    git(seed, "push", "-q", str(origin), "main:main")

    alice = tmp_path / "alice"
    git(tmp_path, "clone", "-q", str(origin), str(alice))
    plan_text = PLAN.format(repo=str(alice))
    git(seed, "checkout", "-q", "-b", "plan")
    (seed / "PLAN.md").write_text(plan_text)
    git(seed, "add", "PLAN.md")
    git(seed, "commit", "-qm", "Add the plan", when=iso(0.1))
    git(seed, "push", "-q", str(origin), "plan:plan")
    git(seed, "checkout", "-q", "main")

    (vault / "Shared").mkdir(parents=True)
    (vault / REL).write_text(plan_text)
    shared._update(REL, url=GITHUB, clone=str(alice), seen="x")
    localnotes.set_meta(REL, "repo", str(alice))

    lab = type("Lab", (), {})()
    lab.tmp, lab.vault, lab.origin, lab.alice, lab.seed = tmp_path, vault, origin, alice, seed
    lab.gh_calls, lab.gh_data, lab.gh_fail = [], [], ""

    def fake_gh(*args, timeout=60):
        lab.gh_calls.append(list(args))
        if lab.gh_fail:
            return subprocess.CompletedProcess(args, 1, "", lab.gh_fail)
        state = args[args.index("--state") + 1] if "--state" in args else "open"
        limit = int(args[args.index("--limit") + 1]) if "--limit" in args else 30
        search = args[args.index("--search") + 1] if "--search" in args else ""
        rows = list(lab.gh_data)
        if state != "all":
            want = {"open": "OPEN", "closed": "CLOSED", "merged": "MERGED"}[state]
            rows = [p for p in rows if p.get("state") == want]
        m = re.fullmatch(r"-closed:<(\d{4}-\d{2}-\d{2})", search.strip())
        if m:
            day = m.group(1)
            # GitHub search: open pull requests have no closed date, so they always match
            # `-closed:<day`; a closed one matches when it closed on or after that day.
            rows = [p for p in rows
                    if p.get("state") == "OPEN"
                    or ((p.get("closedAt") or p.get("mergedAt") or "")[:10] >= day)]
        elif search:
            raise AssertionError(f"fake gh does not know the search {search!r}")
        rows.sort(key=lambda p: p.get("createdAt") or "", reverse=True)   # newest creation first
        return subprocess.CompletedProcess(args, 0, json.dumps(rows[:limit]), "")

    monkeypatch.setattr(outside, "_gh", fake_gh)
    return lab


# ---------------------------------------------------------------- the main listing
def test_open_merged_and_branch_work_is_listed_with_what_it_touches(lab):
    journal.card_dispatched(REL, "payment-page", "t_1", branch="custom/from-journal")
    journal._ENTRY_CACHE.clear()
    lab.gh_data = [
        pr(1, "Add checkout", "feat/checkout-rework",
           files=["src/a.py", "docs/guide.md", "src/b.py", "src/pkg/x.py"]),
        pr(2, "Tidy the readme", "chore/readme", state="MERGED", merged=iso(3), files=["README.md"]),
        pr(3, "Old fix", "fix/old", state="MERGED", merged=iso(20), files=["src/a.py"]),
        pr(4, "Dropped idea", "feat/dropped", state="CLOSED", files=["src/a.py"]),
        pr(5, "Task pull request", "feat/payment-page", files=["src/a.py"]),
        pr(6, "Task pull request again", "feat/payment-page-2", files=["src/a.py"]),
        pr(7, "Recorded branch pull request", "custom/from-journal", files=["src/a.py"]),
        pr(8, "Explicit branch pull request", "hotfix/urgent", files=["src/a.py"]),
    ]
    commit_branch(lab.alice, "spike/cache", {"src/a.py": "A = 2\n"}, "Try a cache", who="bo", when=iso(1))
    commit_branch(lab.alice, "old-work", {"src/b.py": "B = 2\n"}, "Old work", who="bo", when=iso(20))
    commit_branch(lab.alice, "feat/payment-page", {"src/a.py": "A = 3\n"}, "Payment task",
                  who="alice", when=iso(0.5))
    commit_branch(lab.alice, "feat/checkout-rework", {"src/a.py": "A = 4\n"}, "Checkout rework",
                  who="bo", when=iso(0.2))
    commit_branch(lab.alice, "custom/from-journal", {"src/a.py": "A = 5\n"}, "Journal branch",
                  who="bo", when=iso(0.3))
    commit_branch(lab.alice, "hotfix/urgent", {"src/a.py": "A = 6\n"}, "Urgent branch",
                  who="bo", when=iso(0.4))

    got = outside.scan(REL)
    assert [x["kind"] for x in got] == ["pr", "merged", "branch"]
    assert got[0] == {
        "kind": "pr", "who": "bo", "title": "Add checkout",
        "url": "https://github.com/alice-labs/app/pull/1",
        "files": ["src/a.py", "docs/guide.md", "src/b.py", "src/pkg/x.py"],
        "touches": ["payment-page", "docs-refresh", "child-task"],
    }
    assert got[1] == {
        "kind": "merged", "who": "bo", "title": "Tidy the readme",
        "url": "https://github.com/alice-labs/app/pull/2",
        "files": ["README.md"], "touches": [],
    }
    assert got[2] == {
        "kind": "branch", "who": "bo", "title": "Try a cache",
        "url": "https://github.com/alice-labs/app/tree/spike/cache",
        "files": ["src/a.py"], "touches": ["payment-page"],
    }
    assert len(lab.gh_calls) == 1
    args = lab.gh_calls[0]
    assert args[:2] == ["pr", "list"] and "--json" in args
    assert "--repo" in args and args[args.index("--repo") + 1] == "alice-labs/app"
    assert args[args.index("--state") + 1] == "all"
    assert args[args.index("--search") + 1].startswith("-closed:<")


def test_plan_and_base_branches_are_not_outside_work(lab):
    lab.gh_data = []
    assert outside.scan(REL) == []


def test_open_and_recently_merged_prs_are_not_pushed_out_by_closed_ones(lab):
    old_closed = [pr(n, f"Closed long ago {n}", f"feat/closed-old-{n}", state="CLOSED",
                     closed=iso(30), created=iso(0.1), files=["README.md"]) for n in range(2, 82)]
    new_closed = [pr(n, f"Closed lately {n}", f"feat/closed-new-{n}", state="CLOSED",
                     closed=iso(2), created=iso(0.2), files=["README.md"]) for n in range(82, 202)]
    going = [pr(1, "Still open", "feat/still-open", created=iso(40), files=["src/a.py"]),
             pr(202, "Merged from long ago", "feat/old-but-merged", state="MERGED",
                merged=iso(2), closed=iso(2), created=iso(45), files=["docs/guide.md"])]
    lab.gh_data = going + old_closed + new_closed    # newest-first order is the fake gh's job

    got = outside.scan(REL)
    assert [x["title"] for x in got] == ["Still open", "Merged from long ago"]
    assert [x["kind"] for x in got] == ["pr", "merged"]
    assert got[0]["touches"] == ["payment-page"]
    assert got[1]["touches"] == ["docs-refresh"]

    args = lab.gh_calls[0]
    assert int(args[args.index("--limit") + 1]) > 120   # past the 120 recently closed ones


def test_a_plan_without_workspace_lands_on_the_remote_default_branch(lab):
    no_workspace = PLAN.format(repo=str(lab.alice)).replace("workspace: worktrees:main\n", "")
    assert "workspace:" not in no_workspace
    (lab.vault / REL).write_text(no_workspace)
    commit_branch(lab.alice, "spike/bo", {"src/a.py": "A = 7\n"}, "Bo spike", who="bo",
                  when=iso(1))
    commit_branch(lab.alice, "spike/mine", {"docs/guide.md": "# Mine\n"}, "Mine", who="alice",
                  when=iso(0.8))
    git(lab.alice, "checkout", "-q", "spike/mine")       # this machine's clone is on a feature branch
    lab.gh_data = []

    got = outside.scan(REL)
    by_title = {x["title"]: x for x in got}
    assert set(by_title) == {"Bo spike", "Mine"}         # neither main nor spike/mine's hiding
    assert by_title["Bo spike"]["kind"] == "branch"
    assert by_title["Bo spike"]["files"] == ["src/a.py"]
    assert by_title["Bo spike"]["touches"] == ["payment-page"]
    assert by_title["Mine"]["files"] == ["docs/guide.md"]
    assert by_title["Mine"]["touches"] == ["docs-refresh"]


# ------------------------------------------------------------------ wide entries
def test_more_than_40_files_is_wide_and_touches_nothing(lab):
    files41 = [f"docs/f{i:02d}.md" for i in range(41)]
    files40 = [f"docs/g{i:02d}.md" for i in range(40)]
    lab.gh_data = [
        pr(1, "Huge docs change", "feat/huge", files=files41),
        pr(2, "Normal docs change", "feat/normal", files=files40),
    ]
    got = outside.scan(REL)
    assert got[0]["wide"] is True and got[0]["touches"] == []
    assert len(got[0]["files"]) == 41
    assert "wide" not in got[1] and got[1]["touches"] == ["docs-refresh"]
    assert len(got[1]["files"]) == 40

    commit_branch(lab.alice, "feat/wide-branch",
                  {f"docs/b{i}.md": "x\n" for i in range(41)}, "Wide branch", who="bo", when=iso(1))
    lab.gh_data = []
    outside._CACHE.clear()
    got = outside.scan(REL)
    branch = next(x for x in got if x["kind"] == "branch")
    assert branch["title"] == "Wide branch"
    assert branch["wide"] is True and branch["touches"] == []
    assert len(branch["files"]) == 41


def test_a_merge_between_long_lived_branches_is_wide(lab):
    lab.gh_data = [
        pr(1, "Release 1.2", "release/1.2", base="main", files=["src/a.py"]),
        pr(2, "Develop into main", "develop", base="main", files=["src/a.py"]),
        pr(3, "A feature", "feat/other", base="main", files=["src/a.py"]),
        # the release pull request that touches every file, so it would touch every task
        pr(4, "Release 2.0", "release/2.0", base="main",
           files=[f"docs/r{i:03d}.md" for i in range(400)]),
    ]
    got = outside.scan(REL)
    assert got[0]["wide"] is True and got[0]["touches"] == []
    assert got[1]["wide"] is True and got[1]["touches"] == []
    assert "wide" not in got[2] and got[2]["touches"] == ["payment-page"]
    assert got[3]["wide"] is True and got[3]["touches"] == []
    assert len(got[3]["files"]) == 400


# ------------------------------------------------------------------------ cache
def test_the_answer_is_kept_for_five_minutes(lab, monkeypatch):
    clock = [NOW]
    monkeypatch.setattr(outside, "_now", lambda: clock[0])
    lab.gh_data = [pr(1, "First title", "feat/one", files=["src/a.py"])]
    first = outside.scan(REL)
    assert first[0]["title"] == "First title"
    assert len(lab.gh_calls) == 1

    lab.gh_data = [pr(1, "Second title", "feat/two", files=["src/a.py"])]
    assert outside.scan(REL)[0]["title"] == "First title"
    clock[0] = NOW + 299
    assert outside.scan(REL)[0]["title"] == "First title"
    assert len(lab.gh_calls) == 1
    clock[0] = NOW + 301
    assert outside.scan(REL)[0]["title"] == "Second title"
    assert len(lab.gh_calls) == 2


# ------------------------------------------------------------------- failure and fetch
def test_a_failing_gh_raises_and_is_not_cached(lab):
    lab.gh_fail = "HTTP 500: no token"
    with pytest.raises(RuntimeError, match="no token"):
        outside.scan(REL)
    assert len(lab.gh_calls) == 1
    lab.gh_fail = ""
    lab.gh_data = [pr(1, "Later", "feat/later", files=["src/a.py"])]
    assert outside.scan(REL)[0]["title"] == "Later"
    assert len(lab.gh_calls) == 2


def test_a_branch_pushed_by_the_other_person_since_the_last_fetch_is_found(lab):
    bo = lab.tmp / "bo"
    git(lab.tmp, "clone", "-q", str(lab.origin), str(bo))
    commit_branch(bo, "feat/from-bo", {"src/a.py": "A = 9\n"}, "From bo", who="bo", when=iso(0.5))
    r = subprocess.run(["git", "-C", str(lab.alice), "rev-parse", "--verify", "-q",
                        "refs/remotes/origin/feat/from-bo"], capture_output=True, text=True)
    assert r.returncode != 0          # this machine has not fetched the branch yet
    lab.gh_data = []
    got = outside.scan(REL)
    assert [x["kind"] for x in got] == ["branch"]
    assert got[0]["who"] == "bo" and got[0]["title"] == "From bo"
    assert got[0]["touches"] == ["payment-page"]
    assert got[0]["url"] == "https://github.com/alice-labs/app/tree/feat/from-bo"


# ------------------------------------------------------------------- a plan not shared
def test_a_plan_that_is_not_shared_runs_no_git_or_gh(lab, monkeypatch):
    vault = lab.vault
    (vault / "P").mkdir(parents=True)
    (vault / "P" / "Plain.md").write_text(PLAIN)

    def bomb(*a, **k):
        raise AssertionError("a non-shared plan must not run git or gh")

    monkeypatch.setattr(outside, "_gh", bomb)
    monkeypatch.setattr(outside, "_git", bomb)
    assert outside.scan("P/Plain.md") == []


# ------------------------------------------------- a pull request titled like the task
def test_a_pull_request_titled_like_the_task_is_the_tasks_work_and_still_asked_about(lab):
    lab.gh_data = [
        pr(1, "Payment page", "time-up", state="MERGED", merged=iso(1), closed=iso(1), created=iso(2),
           files=["README.md"], who="bo"),
        pr(2, "  payment PAGE ", "quick-fix", files=["src/a.py"], who="bo"),
    ]
    commit_branch(lab.alice, "time-up", {"README.md": "# App again\n"}, "Payment page",
                  who="bo", when=iso(1))

    assert outside.scan(REL) == []             # the pull request and its branch are the task's work

    cands = outside.candidates(REL)
    assert [(c["node"], c["url"]) for c in cands] == [
        ("payment-page", "https://github.com/alice-labs/app/pull/1")]
    assert cands[0]["pr_title"] == "Payment page" and cands[0]["covered"] == [] and cands[0]["total"] == 1


def test_a_title_two_tasks_share_does_not_make_the_pull_request_any_tasks_work(lab):
    text = PLAN.format(repo=str(lab.alice)) + "\n\n## Payment page\nid:: payment-page-2\nstatus:: next\ncode:: docs/\n"
    (lab.vault / REL).write_text(text)
    lab.gh_data = [pr(1, "Payment page", "time-up", state="MERGED", merged=iso(1), closed=iso(1),
                      created=iso(2), files=["src/a.py"])]

    got = outside.scan(REL)
    assert [(x["kind"], x["title"]) for x in got] == [("merged", "Payment page")]


def test_a_title_that_only_contains_the_tasks_title_stays_outside_work(lab):
    lab.gh_data = [
        pr(1, "Payment page tweaks", "feat/page-tweaks", files=["src/a.py"]),
        pr(2, "Rework the payment page", "feat/page-rework", files=["src/a.py"]),
    ]
    got = outside.scan(REL)
    assert [x["title"] for x in got] == ["Payment page tweaks", "Rework the payment page"]


def test_a_title_match_asks_about_a_task_with_no_code_anchors(lab):
    lab.gh_data = [pr(1, "Explicit branch", "manual", state="MERGED", merged=iso(1), closed=iso(1),
                      created=iso(2), files=["README.md"])]
    assert outside.scan(REL) == []

    cands = outside.candidates(REL)
    assert [(c["node"], c["url"], c["covered"], c["total"]) for c in cands] == [
        ("explicit-task", GITHUB + "/pull/1", [], 0)]


def test_a_title_match_on_the_tasks_own_branch_still_asks_about_the_task(lab):
    lab.gh_data = [
        pr(1, "Payment page", "feat/payment-page", state="MERGED", merged=iso(1), closed=iso(1),
           created=iso(2), files=["README.md"]),
        pr(2, "Payment page", "docs/docs-refresh", state="MERGED", merged=iso(1), closed=iso(1),
           created=iso(3), files=["README.md"]),          # another task's branch: its work, not this
    ]
    commit_branch(lab.alice, "feat/payment-page", {"README.md": "# App again\n"}, "Payment page",
                  who="bo", when=iso(1))
    assert outside.scan(REL) == []

    cands = outside.candidates(REL)
    assert [(c["node"], c["url"]) for c in cands] == [("payment-page", GITHUB + "/pull/1")]
    assert cands[0]["covered"] == [] and cands[0]["total"] == 1


def test_a_decision_sharing_the_tasks_title_is_not_asked_about(lab):
    text = (PLAN.format(repo=str(lab.alice))
            + "\n\n## Payment page\nid:: payment-decision\nkind:: decision\nstatus:: next\ncode:: src/a.py\n")
    (lab.vault / REL).write_text(text)
    lab.gh_data = [pr(1, "Payment page", "manual", state="MERGED", merged=iso(1), closed=iso(1),
                      created=iso(2), files=["README.md"])]
    assert outside.scan(REL) == []

    assert [(c["node"], c["url"]) for c in outside.candidates(REL)] == [
        ("payment-page", GITHUB + "/pull/1")]


def test_a_finished_task_titled_like_the_pull_request_is_not_asked_about(lab):
    text = PLAN.format(repo=str(lab.alice)).replace(
        "## Payment page\nid:: payment-page\nstatus:: next\n",
        "## Payment page\nid:: payment-page\nstatus:: done\n")
    (lab.vault / REL).write_text(text)
    lab.gh_data = [pr(1, "Payment page", "manual", state="MERGED", merged=iso(1), closed=iso(1),
                      created=iso(2), files=["README.md"])]
    assert outside.scan(REL) == []
    assert outside.candidates(REL) == []


def test_an_answered_title_match_is_not_asked_about_again(lab):
    url = GITHUB + "/pull/1"
    text = PLAN.format(repo=str(lab.alice)).replace(
        "code:: src/a.py\n", f"code:: src/a.py\nmaybe_done:: no {url} bo\n", 1)
    (lab.vault / REL).write_text(text)
    lab.gh_data = [pr(1, "Payment page", "manual", state="MERGED", merged=iso(1), closed=iso(1),
                      created=iso(2), files=["README.md"])]
    assert outside.scan(REL) == []
    assert outside.candidates(REL) == []
