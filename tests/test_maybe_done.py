"""A task someone may already have built: ask once about merged outside work that covers its files.

Covers `outside.candidates` and `needs.maybe_done_items`: a merged pull request from outside the plan
that changes at least half of an open task's `code::` anchors is asked about once, in plain words,
only to whoever holds the task (to both people when it is free), and it never ticks anything off by
itself. Open pull requests, pushed branches and wide changes (more than 40 files, or one long-lived
branch merged into another) are never asked about, even when they change those files. Covers
`outside.answer`: Yes ticks the task off with the pull request's link as evidence,
Partly keeps it open and adds the link to its text, and No records the pair so it is not asked
again; all three go into the shared plan through `service.apply`. Covers the race where two people
answer at once: the first answer stands and the second is told what it was, and an answer from a
stale list cannot tick off a task someone else has taken since. Covers the needs cache asking
again after a failed outside scan once its short wait has passed. Real temporary git
repositories and a fake `gh`; no test touches the network.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

import pytest

from plangraph import journal, localnotes, needs, outside, overlays, service, settings, shared
from plangraph.model import sha
from tests import two_people as bench
from tests.two_people import two_people  # noqa: F401  (fixture re-export)

REL = "Shared/app.md"
NOW = 1794240000                       # a fixed clock, so the 14-day window is deterministic
GITHUB = "https://github.com/alice-labs/app"
PULL = "https://github.com/alice-labs/app/pull/"

PLAN = """---
type: plan
workspace: worktrees:main
repo: {repo}
---
# Two people

## Checkout form
id:: checkout
status:: next
{extra}code:: src/a.py, src/b.py, src/c.py, src/d.py
Build the checkout form.

## Three files
id:: three-files
status:: next
code:: lib/x.py, lib/y.py, lib/z.py

## Area
code:: pkg/

### Child task
id:: child-task
status:: next

## Done thing
id:: done-thing
status:: done
code:: src/e.py

## Notes only
id:: notes
status:: next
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


def pr(num: int, title: str, head: str, *, state: str = "OPEN", merged: str | None = None,
       files: list[str] | None = None, who: str = "bo", created: str | None = None,
       closed: str | None = None) -> dict:
    return {"number": num, "title": title, "url": f"{PULL}{num}",
            "author": {"login": who}, "headRefName": head, "baseRefName": "main",
            "files": [{"path": f} for f in (files or [])], "state": state, "mergedAt": merged,
            "createdAt": created, "closedAt": closed}


def merged(num: int, title: str, files: list[str], *, who: str = "bo", days: float = 1) -> dict:
    return pr(num, title, f"feat/from-{who}-{num}", state="MERGED", merged=iso(days), files=files, who=who)


def push_branch(repo, branch: str, files: dict[str, str], message: str, *, who: str = "bo",
                days: float = 1) -> None:
    """A branch pushed to origin by someone working outside the plan, back on main afterwards."""
    git(repo, "checkout", "-q", "-b", branch, "main")
    for path, text in files.items():
        p = Path(repo) / path
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", message, who=who, when=iso(days))
    git(repo, "push", "-q", "origin", branch)
    git(repo, "checkout", "-q", "main")


def remote_plan(lab) -> str:
    """The plan text on the shared repository's plan branch."""
    return git(lab.origin, "show", f"{shared.BRANCH}:{shared.FILE}") + "\n"


def maybe_items() -> list[dict]:
    return [i for i in needs.needs() if i["kind"] == "maybe_done"]


def plan_text(repo, extra: str = "") -> str:
    return PLAN.format(repo=str(repo), extra=extra)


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
    outside._FAILED.clear()
    service._VIEW_CACHE.clear()
    needs._NEEDS_CACHE.clear()
    monkeypatch.setattr(outside, "_now", lambda: NOW)
    settings.save({"github.name": "alice"})

    origin = tmp_path / "origin.git"
    git(tmp_path, "init", "-q", "--bare", "--initial-branch=main", str(origin))

    seed = tmp_path / "seed"
    seed.mkdir()
    git(seed, "init", "-q", "-b", "main")
    for path in ("src/a.py", "src/b.py", "src/c.py", "src/d.py", "src/e.py",
                 "lib/x.py", "lib/y.py", "lib/z.py", "pkg/x.py", "docs/guide.md"):
        p = seed / path
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("x = 1\n")
    git(seed, "add", "-A")
    git(seed, "commit", "-qm", "Start the repository", when=iso(1))
    git(seed, "push", "-q", str(origin), "main:main")

    alice = tmp_path / "alice"
    git(tmp_path, "clone", "-q", str(origin), str(alice))
    text = plan_text(alice)
    git(seed, "checkout", "-q", "-b", "plan")
    (seed / "PLAN.md").write_text(text)
    git(seed, "add", "PLAN.md")
    git(seed, "commit", "-qm", "Add the plan", when=iso(0.1))
    git(seed, "push", "-q", str(origin), "plan:plan")
    git(seed, "checkout", "-q", "main")

    (vault / "Shared").mkdir(parents=True)
    (vault / REL).write_text(text)
    shared._update(REL, url=GITHUB, clone=str(alice), seen=sha(text))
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
            rows = [p for p in rows
                    if p.get("state") == "OPEN"
                    or ((p.get("closedAt") or p.get("mergedAt") or "")[:10] >= day)]
        elif search:
            raise AssertionError(f"fake gh does not know the search {search!r}")
        rows.sort(key=lambda p: p.get("createdAt") or "", reverse=True)
        return subprocess.CompletedProcess(args, 0, json.dumps(rows[:limit]), "")

    monkeypatch.setattr(outside, "_gh", fake_gh)
    return lab


# ------------------------------------------------------------------- the question
def test_a_merged_change_covering_half_a_task_asks_once_in_plain_words(lab):
    lab.gh_data = [
        merged(5, "Payment page", ["src/a.py", "src/b.py", "src/c.py"]),        # 3 of 4: ask
        pr(6, "Still open", "feat/open", state="OPEN",
           files=["src/a.py", "src/b.py", "src/c.py", "src/d.py"]),            # not merged yet: no ask
        merged(7, "One of four", ["src/d.py"]),                                # 1 of 4: no ask
        merged(8, "One of three", ["lib/x.py"]),                               # 1 of 3: no ask
        merged(9, "Package work", ["pkg/x.py"]),                               # inherited anchor: ask
        merged(10, "Done already", ["src/e.py"]),                              # finished task: no ask
    ]

    cands = outside.candidates(REL)
    assert [(c["node"], c["url"]) for c in cands] == [("checkout", f"{PULL}5"), ("child-task", f"{PULL}9")]
    first = cands[0]
    assert first["title"] == "Checkout form" and first["who"] == "bo" and first["pr_title"] == "Payment page"
    assert first["covered"] == ["src/a.py", "src/b.py", "src/c.py"] and first["total"] == 4
    assert cands[1]["covered"] == ["pkg"] and cands[1]["total"] == 1

    items = {i["node"]: i for i in maybe_items()}
    assert set(items) == {"checkout", "child-task"}
    got = items["checkout"]
    assert got["reason"] == ("bo merged Payment page, which changes the files Checkout form was going to. "
                             "Is Checkout form done?")
    assert got["plan"] == REL and got["title"] == "Checkout form" and got["plan_title"] == "Two people"
    assert got["url"] == f"#/plan/{REL}/checkout"
    assert got["pr_url"] == f"{PULL}5" and got["pr_title"] == "Payment page" and got["pr_who"] == "bo"
    assert got["choices"] == ["yes", "partly", "no"]
    assert isinstance(got["since"], float) and got["since"] > 0
    assert items["child-task"]["reason"] == ("bo merged Package work, which changes the files Child task "
                                             "was going to. Is Child task done?")

    # reading the list never ticks anything off by itself
    plan = service.load_plan(service.VAULT, REL)
    assert plan.nodes["checkout"].status == "next" and plan.nodes["child-task"].status == "next"
    assert "status:: done" not in remote_plan(lab).split("## Checkout form", 1)[1].split("## Three files", 1)[0]


def test_a_wide_merged_change_is_never_asked_about_even_when_it_covers_the_files(lab):
    many = ["src/a.py", "src/b.py", "src/c.py"] + [f"docs/b{i}.md" for i in range(outside.MAX_FILES)]
    assert len(many) > outside.MAX_FILES
    lab.gh_data = [merged(5, "Release everything", many)]

    listed = outside.scan(REL)
    assert [(x["kind"], x.get("wide"), x["touches"]) for x in listed] == [("merged", True, [])]
    assert outside.candidates(REL) == []                                     # wide: no question
    assert maybe_items() == []


def test_a_pushed_branch_from_outside_the_plan_is_never_asked_about(lab):
    push_branch(lab.alice, "spike/bo-checkout",
                {"src/a.py": "A = 2\n", "src/b.py": "B = 2\n", "src/c.py": "C = 2\n"},
                "Try the checkout another way", who="bo", days=1)

    listed = outside.scan(REL)
    assert [(x["kind"], x["touches"]) for x in listed] == [("branch", ["checkout"])]
    assert outside.candidates(REL) == []                                     # not merged: no question
    assert maybe_items() == []


def test_it_goes_to_whoever_holds_the_task_and_to_both_when_it_is_free(lab):
    lab.gh_data = [merged(5, "Payment page", ["src/a.py", "src/b.py"])]        # exactly half of 4: ask

    assert set(i["node"] for i in maybe_items()) == {"checkout"}              # free: alice sees it
    settings.save({"github.name": "bo"})
    assert set(i["node"] for i in maybe_items()) == {"checkout"}              # free: bo sees it too

    (lab.vault / REL).write_text(plan_text(lab.alice, extra="taken:: alice\n"))
    people_plan = service.load_plan(service.VAULT, REL)
    assert people_plan.nodes["checkout"].f("taken") == "alice"

    settings.save({"github.name": "alice"})
    assert set(i["node"] for i in maybe_items()) == {"checkout"}              # alice holds it: asked
    settings.save({"github.name": "bo"})
    assert maybe_items() == []                                                # bo does not get alice's question


# ------------------------------------------------------------------- the three answers
def test_answering_yes_ticks_it_off_with_the_link_as_evidence(lab):
    lab.gh_data = [merged(5, "Payment page", ["src/a.py", "src/b.py", "src/c.py"])]

    res = outside.answer(REL, "checkout", f"{PULL}5", "Yes")
    assert res == {"node": "checkout", "title": "Checkout form", "url": f"{PULL}5",
                   "answer": "yes", "answered": "alice", "status": "done"}

    remote = remote_plan(lab)
    section = remote.split("## Checkout form", 1)[1].split("## Three files", 1)[0]
    assert "status:: done" in section
    assert "Build the checkout form." in section                              # the task's own text stays
    assert f"Done in {PULL}5 (bo merged Payment page)." in section
    assert f"maybe_done:: yes {PULL}5 alice" in section

    plan = service.load_plan(service.VAULT, REL)
    node = plan.nodes["checkout"]
    assert node.status == "done"
    assert outside.answers(node) == {f"{PULL}5": "yes"}
    assert outside.candidates(REL) == []
    assert maybe_items() == []


def test_answering_partly_keeps_it_open_and_adds_the_link_to_its_text(lab):
    lab.gh_data = [merged(5, "Payment page", ["src/a.py", "src/b.py", "src/c.py"])]

    res = outside.answer(REL, "checkout", f"{PULL}5", "partly")
    assert res["answer"] == "partly" and res["status"] == "next"

    plan = service.load_plan(service.VAULT, REL)
    node = plan.nodes["checkout"]
    assert node.status == "next"
    assert node.desc == f"Build the checkout form.\n\nPartly done in {PULL}5 (bo merged Payment page)."
    assert outside.answers(node) == {f"{PULL}5": "partly"}
    assert f"maybe_done:: partly {PULL}5 alice" in remote_plan(lab)
    assert outside.candidates(REL) == []
    assert maybe_items() == []


def test_answering_no_asks_no_more_about_that_pair(lab):
    lab.gh_data = [merged(5, "Payment page", ["src/a.py", "src/b.py", "src/c.py"])]

    res = outside.answer(REL, "checkout", f"{PULL}5", "no")
    assert res["answer"] == "no" and res["status"] == "next"
    plan = service.load_plan(service.VAULT, REL)
    node = plan.nodes["checkout"]
    assert node.status == "next" and node.desc == "Build the checkout form."
    assert outside.answers(node) == {f"{PULL}5": "no"}
    remote = remote_plan(lab)
    assert f"maybe_done:: no {PULL}5 alice" in remote
    assert "Done in" not in remote.split("## Checkout form", 1)[1].split("## Three files", 1)[0]
    assert maybe_items() == [] and outside.candidates(REL) == []

    with pytest.raises(outside.AlreadyAnswered) as exc:
        outside.answer(REL, "checkout", f"{PULL}5", "yes")
    assert "alice already answered for Checkout form: No. That answer stands." == str(exc.value)
    assert remote_plan(lab) == remote                    # the standing answer was not overwritten


def test_each_pull_request_is_asked_and_answered_on_its_own(lab):
    lab.gh_data = [
        merged(5, "Payment page", ["src/a.py", "src/b.py", "src/c.py"]),        # 3 of 4
        merged(11, "Second go", ["src/a.py", "src/b.py"]),                     # 2 of 4
    ]
    assert [c["url"] for c in outside.candidates(REL)] == [f"{PULL}5", f"{PULL}11"]

    outside.answer(REL, "checkout", f"{PULL}5", "no")
    assert [c["url"] for c in outside.candidates(REL)] == [f"{PULL}11"]
    items = maybe_items()
    assert [(i["node"], i["pr_url"]) for i in items] == [("checkout", f"{PULL}11")]
    assert items[0]["reason"] == ("bo merged Second go, which changes the files Checkout form was going "
                                  "to. Is Checkout form done?")

    outside.answer(REL, "checkout", f"{PULL}11", "yes")
    plan = service.load_plan(service.VAULT, REL)
    node = plan.nodes["checkout"]
    assert node.status == "done"
    assert outside.answers(node) == {f"{PULL}5": "no", f"{PULL}11": "yes"}
    remote = remote_plan(lab)
    assert f"maybe_done:: no {PULL}5 alice, yes {PULL}11 alice" in remote
    section = remote.split("## Checkout form", 1)[1].split("## Three files", 1)[0]
    assert f"Done in {PULL}11 (bo merged Second go)." in section
    assert outside.candidates(REL) == [] and maybe_items() == []


def test_an_answer_must_be_for_a_merged_pull_request_that_covers_the_task(lab):
    lab.gh_data = [merged(5, "Payment page", ["src/a.py", "src/b.py", "src/c.py"]),
                   pr(6, "Still open", "feat/open", state="OPEN",
                      files=["src/a.py", "src/b.py", "src/c.py", "src/d.py"])]
    before = remote_plan(lab)

    with pytest.raises(ValueError, match="Answer Yes, Partly or No"):
        outside.answer(REL, "checkout", f"{PULL}5", "maybe")
    with pytest.raises(ValueError, match="not a merged pull request"):
        outside.answer(REL, "checkout", f"{PULL}6", "yes")                  # still open, not merged
    with pytest.raises(ValueError, match="not a merged pull request"):
        outside.answer(REL, "checkout", f"{PULL}99", "yes")                 # no such pull request
    with pytest.raises(ValueError, match="not in the plan"):
        outside.answer(REL, "no-such-task", f"{PULL}5", "yes")
    with pytest.raises(ValueError, match="not a merged pull request"):
        outside.answer(REL, "three-files", f"{PULL}5", "yes")               # covers none of its files
    assert remote_plan(lab) == before


# ------------------------------------------------------------------- the race
def test_the_second_person_is_told_what_the_standing_answer_was(lab):
    """bo still has the plan as it was before alice answered, so his answer meets the record through
    the guard on the freshly pulled text, not on his stale copy."""
    lab.gh_data = [merged(5, "Payment page", ["src/a.py", "src/b.py", "src/c.py"])]
    old_text = (lab.vault / REL).read_text()

    outside.answer(REL, "checkout", f"{PULL}5", "yes")                       # alice
    after_alice = remote_plan(lab)

    settings.save({"github.name": "bo"})
    (lab.vault / REL).write_text(old_text)
    shared._update(REL, seen=sha(old_text))
    with pytest.raises(outside.AlreadyAnswered) as exc:
        outside.answer(REL, "checkout", f"{PULL}5", "no")
    assert str(exc.value) == "alice already answered for Checkout form: Yes. That answer stands."
    assert remote_plan(lab) == after_alice                                   # nothing was overwritten
    assert (lab.vault / REL).read_text() == after_alice                      # bo's copy pulled the record


# ------------------------------------------------------------------- not breaking the list
def test_an_answer_from_a_stale_list_cannot_tick_off_a_task_someone_else_took(lab):
    """The question goes to both while the task is free. If alice takes it before bo answers from
    his old list, bo's Yes must not tick off alice's task."""
    from plangraph import taking
    lab.gh_data = [merged(5, "Payment page", ["src/a.py", "src/b.py", "src/c.py"])]
    settings.save({"github.name": "alice"})
    assert taking.take(REL, "checkout")["taken"] == "alice"

    settings.save({"github.name": "bo"})
    before = remote_plan(lab)
    with pytest.raises(ValueError, match="Checkout form is held by alice now"):
        outside.answer(REL, "checkout", f"{PULL}5", "yes")
    assert remote_plan(lab) == before                                        # nothing was ticked off
    plan = service.load_plan(service.VAULT, REL)
    node = plan.nodes["checkout"]
    assert node.status == "next"
    assert outside.answers(node) == {}

    settings.save({"github.name": "alice"})                                  # the holder answers for it
    res = outside.answer(REL, "checkout", f"{PULL}5", "no")
    assert res["answer"] == "no" and res["answered"] == "alice" and res["status"] == "next"


def test_a_broken_github_leaves_the_other_needs_items_alone(lab):
    lab.gh_data = [merged(5, "Payment page", ["src/a.py", "src/b.py", "src/c.py"])]
    lab.gh_fail = "HTTP 500: no token"

    assert maybe_items() == []                                               # the list still answers
    with pytest.raises(RuntimeError, match="no token"):
        outside.candidates(REL)


def test_the_needs_cache_asks_again_once_the_kept_outside_answer_ages_out(lab, monkeypatch):
    clock = [NOW]
    monkeypatch.setattr(outside, "_now", lambda: clock[0])
    monkeypatch.setattr(service, "CACHE_VIEWS", True)
    lab.gh_data = [merged(5, "Payment page", ["src/a.py", "src/b.py", "src/c.py"])]

    assert [i["node"] for i in maybe_items()] == ["checkout"]
    assert len(lab.gh_calls) == 1
    assert [i["node"] for i in maybe_items()] == ["checkout"]
    assert len(lab.gh_calls) == 1                                            # warm: no second gh call

    lab.gh_data = []                                                         # the pull requests changed
    clock[0] = NOW + outside.TTL + 1
    assert maybe_items() == []                                               # the aged-out scan asks again
    assert len(lab.gh_calls) == 2


def test_a_failed_outside_scan_is_asked_again_after_a_bounded_time_with_the_cache_on(lab, monkeypatch):
    """A failed scan leaves no kept answer. In the server the needs cache used to keep the empty
    answer for good, because nothing about it changed until a file did; now the failure is held for
    a short time and then the question comes back on its own."""
    clock = [NOW]
    monkeypatch.setattr(outside, "_now", lambda: clock[0])
    monkeypatch.setattr(service, "CACHE_VIEWS", True)
    # hold the view key still (no file, board or clone change) so only the failed scan's retry can
    # bring the entry back; a seconds-old clone would otherwise rewrite its git index per build
    monkeypatch.setattr(service, "_view_key", lambda *a, **k: ("held",))
    monkeypatch.setattr(overlays, "kanban_dbs", lambda: [])
    lab.gh_data = [merged(5, "Payment page", ["src/a.py", "src/b.py", "src/c.py"])]
    lab.gh_fail = "HTTP 500: no token"

    assert maybe_items() == []                                               # the scan failed: nothing yet
    assert len(lab.gh_calls) == 1
    assert maybe_items() == []                                               # warm: not asked again at once
    assert len(lab.gh_calls) == 1

    lab.gh_fail = ""                                                         # GitHub is back, no file moved
    clock[0] = NOW + 10
    assert maybe_items() == []                                               # still inside the short retry window
    assert len(lab.gh_calls) == 1

    clock[0] = NOW + outside.FAIL_TTL + 1
    assert [i["node"] for i in maybe_items()] == ["checkout"]                # the question comes back
    assert len(lab.gh_calls) == 2
    assert [i["node"] for i in maybe_items()] == ["checkout"]                # and is cached as usual
    assert len(lab.gh_calls) == 2


def test_a_plan_that_is_not_shared_asks_nothing(lab, monkeypatch):
    plain = lab.vault / "P" / "Plain.md"
    plain.parent.mkdir(parents=True)
    plain.write_text("# Plain plan\n\n## One task\nid:: one\nstatus:: next\ncode:: src/z.py\n")

    def bomb(*a, **k):
        raise AssertionError("a non-shared plan must not run git or gh")

    monkeypatch.setattr(outside, "_gh", bomb)
    monkeypatch.setattr(outside, "_git", bomb)
    assert outside.candidates("P/Plain.md") == []
    assert maybe_items() == []


# ------------------------------------------------------- two machines answering at once
RACE_PLAN = """---
type: plan
---
# Two people

## Checkout form
id:: checkout
status:: next
code:: src/a.py, src/b.py, src/c.py, src/d.py
"""


def _git(cwd: Path, *args: str, env: dict[str, str] | None = None) -> str:
    r = subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=True, env=env, timeout=120)
    assert r.returncode == 0, f"git {' '.join(args)} failed in {cwd}:\n{r.stderr}"
    return r.stdout.strip()


def _seed_plan(origin: Path, tmp_path: Path, text: str) -> None:
    import time
    home = tmp_path / "seed-home"
    home.mkdir(exist_ok=True)
    env = bench._setup_env(home)
    seed = tmp_path / f"plan-seed-{time.time_ns()}"
    _git(tmp_path, "clone", "-q", str(origin), str(seed), env=env)
    _git(seed, "checkout", "-q", "--orphan", shared.BRANCH, env=env)
    _git(seed, "rm", "-qrf", ".", env=env)
    (seed / shared.FILE).write_text(text, encoding="utf-8")
    _git(seed, "add", shared.FILE, env=env)
    _git(seed, "-c", "user.name=seed", "-c", "user.email=seed@example.com",
         "commit", "-qm", "Start the plan", env=env)
    _git(seed, "push", "-q", "origin", f"{shared.BRANCH}:{shared.BRANCH}", env=env)


def _open(person, origin: Path, text: str) -> None:
    person.run(
        "from plangraph import shared\n"
        f"shared.register({REL!r}, {str(origin)!r})\n"
        f"shared._update({REL!r}, url={GITHUB!r})\n"
    )
    p = person.vault / REL
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")


def _answer_script(name: str, choice: str) -> str:
    row = pr(5, "Payment page", "feat/payment", state="MERGED", merged=iso(1), who="bo",
             files=["src/a.py", "src/b.py", "src/c.py"], created=iso(3), closed=iso(1))
    rows = json.dumps([row])
    url5 = PULL + "5"
    return (
        "import json, subprocess\n"
        "from plangraph import settings, outside\n"
        f"settings.save({{'github.name': {name!r}}})\n"
        f"outside._gh = lambda *a, timeout=60: subprocess.CompletedProcess(a, 0, {rows!r}, '')\n"
        f"outside._now = lambda: {NOW}\n"
        "outside._CACHE.clear()\n"
        "try:\n"
        f"    r = outside.answer({REL!r}, 'checkout', {url5!r}, {choice!r})\n"
        "    print('RESULT ' + json.dumps({'ok': True, 'answer': r['answer'], 'status': r['status']}))\n"
        "except outside.AlreadyAnswered as e:\n"
        "    print('RESULT ' + json.dumps({'ok': False, 'error': str(e)}))\n"
    )


def test_two_people_answer_at_once_and_the_first_answer_stands(two_people, tmp_path):  # noqa: F811
    alice, bo, origin = two_people
    _seed_plan(origin, tmp_path, RACE_PLAN)
    _open(alice, origin, RACE_PLAN)
    _open(bo, origin, RACE_PLAN)
    choices = {"alice": "yes", "bo": "no"}

    def run(person):
        return person.run(_answer_script(person.name, choices[person.name]))

    with ThreadPoolExecutor(max_workers=2) as pool:
        fa, fb = pool.submit(run, alice), pool.submit(run, bo)
        outs = {"alice": fa.result(), "bo": fb.result()}
    results = {who: json.loads(out.split("RESULT ", 1)[1].splitlines()[0]) for who, out in outs.items()}

    winners = [who for who, r in results.items() if r["ok"]]
    losers = [who for who, r in results.items() if not r["ok"]]
    assert len(winners) == 1 and len(losers) == 1, results
    win, lose = winners[0], losers[0]
    word = {"yes": "Yes", "no": "No", "partly": "Partly"}[choices[win]]
    assert results[lose]["error"] == f"{win} already answered for Checkout form: {word}. That answer stands."

    remote = _git(origin, "show", f"{shared.BRANCH}:{shared.FILE}") + "\n"
    assert remote.count("maybe_done:: ") == 1
    assert f"maybe_done:: {choices[win]} {PULL}5 {win}" in remote
    if choices[win] == "yes":
        assert "status:: done" in remote and f"Done in {PULL}5 (bo merged Payment page)." in remote
        assert results[win]["status"] == "done"
    else:
        assert "status:: done" not in remote and "Done in" not in remote
        assert results[win]["status"] == "next"


def test_a_pull_request_matched_by_title_alone_does_not_claim_the_files_changed(monkeypatch):
    found = {"node": "form", "title": "Checkout form", "url": "https://example.com/pull/4", "pr_title": "Checkout form",
             "who": "bo", "covered": [], "total": 1}
    monkeypatch.setattr(needs.outside, "candidates", lambda rel: [found])
    view = {"title": "Shop", "root": "shop", "nodes": [{"id": "form", "title": "Checkout form", "file": "x", "children": []}]}
    got = needs.maybe_done_items("Shared/shop.md", view)
    assert got[0]["reason"] == "bo merged Checkout form, which has this task's title. Is Checkout form done?"
