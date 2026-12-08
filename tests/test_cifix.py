"""The CI watcher (`plangraph ci-watch`): a newly failed GitHub run on an integration branch becomes one fix card.

`gh` and `hermes kanban` are faked: no network, no real board. What is pinned:
- which plans are watched (worktrees: base, repo, board, assignee; opt-out; superseded);
- the judging rules (newer than the arming time, once per run id, not when a newer run is green, not a PR run);
- dry run writes nothing, `--go` refuses to run unarmed, arming changes nothing else;
- one card per branch while the last one is open, a card-creation failure is retried next pass, and the card is
  held (blocked) with an idempotency key built from the run id;
- the failure text is cut to the failing step of the job log and the runner's cleanup is not in it.
"""
import json
import subprocess
import time

import pytest

from plangraph import cifix, dispatch

SLUG = "o/app"
T = {"plan": "Projects/App/Plan.md", "repo": "/nonexistent", "branch": "app/integration", "board": "app-board",
     "assignee": "builder"}

JOB_LOG = """2026-12-02T19:21:39.7Z Current runner version: '2.338.2'
2026-12-02T19:22:01.7Z ##[group]Run pnpm install
2026-12-02T19:22:01.7Z pnpm install --frozen-lockfile
2026-12-02T19:22:01.7Z ##[endgroup]
2026-12-02T19:22:02.1Z $ eslint .
2026-12-02T19:22:29.8Z
2026-12-02T19:22:29.8Z /home/runner/work/app/app/components/Upload.tsx
2026-12-02T19:22:29.8Z ##[error]  20:55  error  `'` can be escaped  react/no-unescaped-entities
2026-12-02T19:22:29.8Z ✖ 1 problem (1 error, 0 warnings)
2026-12-02T19:22:30.0Z ##[error]Process completed with exit code 1.
2026-12-02T19:22:30.1Z Post job cleanup.
2026-12-02T19:22:30.2Z [command]/usr/bin/git version
"""


def run(rid, concl="failure", at="2026-12-03T10:00:00Z", event="push", status="completed", sha="a" * 40):
    return {"databaseId": rid, "conclusion": concl, "status": status, "headSha": sha, "headBranch": "app/integration",
            "createdAt": at, "workflowName": "CI", "url": f"https://github.com/{SLUG}/actions/runs/{rid}",
            "displayTitle": "Nav tests", "event": event}


ARMED = cifix._epoch("2026-12-03T00:00:00Z")


# ---- fakes -------------------------------------------------------------------------------------

class World:
    """What `gh` and `hermes kanban` answer, and what was asked of them."""

    def __init__(self, monkeypatch):
        self.runs = []
        self.created = []
        self.card_status = {}
        self.create_fails = False
        monkeypatch.setattr(cifix, "slug_of", lambda repo: SLUG)
        monkeypatch.setattr(cifix, "list_runs", lambda slug, branch, limit=15: list(self.runs))
        monkeypatch.setattr(cifix, "failure_of", lambda slug, rid: {"job": "checks", "step": "Lint",
                                                                    "excerpt": "20:55 error no-unescaped-entities"})
        monkeypatch.setattr(dispatch, "_hermes", self.hermes)

    def hermes(self, *args, input=None, timeout=60):
        if "create" in args:
            if self.create_fails:
                return subprocess.CompletedProcess(args, 1, "", "board is locked")
            self.created.append({"args": list(args), "body": input})
            return subprocess.CompletedProcess(args, 0, json.dumps({"id": f"t_{len(self.created):08x}"}), "")
        if "show" in args:
            st = self.card_status.get(args[args.index("show") + 1], "blocked")
            return subprocess.CompletedProcess(args, 0, json.dumps({"task": {"status": st}}), "")
        raise AssertionError(args)


@pytest.fixture()
def w(monkeypatch, tmp_path):
    world = World(monkeypatch)
    world.state = tmp_path / "state" / "ci-watch.json"
    return world


def go(w, **kw):
    return cifix.watch(only=[T], state_path=w.state, **kw)


def arm(w, at=ARMED):
    return cifix.watch(arm=True, only=[T], state_path=w.state, now=at)


# ---- which plans are watched -----------------------------------------------------------------

def test_targets_are_worktree_plans_with_a_board_and_an_assignee(tmp_path):
    repo = str(tmp_path)
    base = {"repo": repo, "workspace": "worktrees:app/integration", "board": "b", "assignee": "builder"}
    rows = [("A.md", base),
            ("B.md", {**base, "workspace": "dir:/x"}),                        # no integration branch
            ("C.md", {**base, "board": ""}),                                 # nowhere to put a card
            ("D.md", {**base, "ci_watch": "off"}),                           # opted out
            ("E.md", {**base, "superseded_by": "A.md"}),                     # retired plan
            ("F.md", {**base, "repo": str(tmp_path / "gone")}),              # repo not on this machine
            ("G.md", {**base, "board": "other"})]                            # same repo+branch as A: watched once
    got = cifix.targets(rows)
    assert [(t["plan"], t["board"], t["branch"]) for t in got] == [("A.md", "b", "app/integration")]


def test_slug_comes_from_the_origin_url():
    assert cifix._SLUG.search("git@github.com:5p00kyy/plangraph.git").group(1) == "5p00kyy/plangraph"
    assert cifix._SLUG.search("https://github.com/5p00kyy/demo-site").group(1) == "5p00kyy/demo-site"
    assert cifix._SLUG.search("git@gitlab.com:a/b.git") is None


# ---- judging ---------------------------------------------------------------------------------

def test_judge_only_acts_on_new_completed_red_runs():
    runs = [run(5, "failure", "2026-12-03T12:00:00Z"),
            run(4, "", "2026-12-03T11:00:00Z", status="in_progress"),
            run(3, "failure", "2026-12-02T11:00:00Z"),                       # before the arming time
            run(2, "success", "2026-12-03T09:00:00Z")]
    assert [(r["databaseId"], why) for r, why in cifix.judge(runs, "b", ARMED, {})] == [(5, "")]
    assert cifix.judge(runs, "b", ARMED, {"5": {"card": "t_1"}}) == []        # handled once, ever


def test_judge_skips_a_red_run_that_a_newer_green_run_already_fixed():
    runs = [run(7, "success", "2026-12-03T13:00:00Z"), run(6, "failure", "2026-12-03T12:00:00Z")]
    (r, why), = cifix.judge(runs, "b", ARMED, {})
    assert r["databaseId"] == 6 and "already fixed" in why


def test_judge_skips_runs_that_are_not_a_push():
    (r, why), = cifix.judge([run(8, event="pull_request")], "b", ARMED, {})
    assert "pull_request" in why


def test_judge_run_id_looks_at_one_historical_run_and_ignores_the_cutoff():
    runs = [run(7, "success", "2026-12-03T13:00:00Z"), run(6, "failure", "2020-01-01T00:00:00Z")]
    assert [(r["databaseId"], why) for r, why in cifix.judge(runs, "b", ARMED, {}, only_run="6")] == [(6, "")]
    assert cifix.judge(runs, "b", ARMED, {}, only_run="7") == []              # a green run is not a failure
    assert cifix.judge(runs, "b", ARMED, {}, only_run="99") == []


# ---- the pass --------------------------------------------------------------------------------

def test_dry_run_makes_no_card_and_writes_no_state(w):
    arm(w)
    before = w.state.read_text()
    w.runs = [run(10)]
    res = go(w)
    assert [a["did"] for a in res["actions"]] == ["would create a card"] and "CI is red on" in res["actions"][0]["body"]
    assert w.created == [] and w.state.read_text() == before


def test_go_refuses_to_run_unarmed_and_writes_nothing(w):
    w.runs = [run(10)]
    res = go(w, go=True)
    assert res["errors"] and "--arm" in res["errors"][0] and w.created == [] and not w.state.exists()


def test_arming_records_the_cutoff_and_creates_nothing(w):
    w.runs = [run(10)]
    res = arm(w, at=1000.0)
    assert res["just_armed"] and w.created == [] and cifix.load_state(w.state)["armed_at"] == 1000.0


def test_a_run_from_before_the_arming_is_never_acted_on(w):
    arm(w, at=time.time())                                   # armed now: the Dec 3 failure predates it
    w.runs = [run(10, at="2026-12-03T10:00:00Z")]
    assert go(w, go=True)["actions"] == [] and w.created == []


def test_a_new_red_run_makes_one_held_card_with_an_idempotency_key(w):
    arm(w)
    w.runs = [run(10)]
    res = go(w, go=True)
    assert [a["did"] for a in res["actions"]] == ["created"] and len(w.created) == 1
    args = w.created[0]["args"]
    assert args[:3] == ["--board", "app-board", "create"] and "--assignee" in args and "builder" in args
    assert args[args.index("--idempotency-key") + 1] == f"plangraph-ci:{SLUG}:10"
    assert args[args.index("--initial-status") + 1] == "blocked"        # held until someone releases it
    assert "checks" in args[3] and "Lint" in args[3] and "aaaaaaa" in args[3]
    assert "https://github.com/o/app/actions/runs/10" in w.created[0]["body"]
    assert cifix.load_state(w.state)["handled"]["10"]["card"] == "t_00000001"


def test_release_creates_the_card_ready_to_run(w):
    arm(w)
    w.runs = [run(10)]
    go(w, go=True, release=True)
    assert "--initial-status" not in w.created[0]["args"]


def test_the_same_run_is_never_carded_twice(w):
    arm(w)
    w.runs = [run(10)]
    go(w, go=True)
    again = go(w, go=True)
    assert again["actions"] == [] and len(w.created) == 1


def test_one_open_card_per_branch_then_the_next_failure_after_it_is_done(w):
    arm(w)
    w.runs = [run(10, at="2026-12-03T10:00:00Z")]
    go(w, go=True)
    w.runs = [run(11, at="2026-12-03T11:00:00Z"), run(10, at="2026-12-03T10:00:00Z")]
    res = go(w, go=True)                                                   # card for run 10 still blocked
    assert [(a["run"], a["did"]) for a in res["actions"]] == [("11", "skipped")] and "still open" in res["actions"][0]["why"]
    assert len(w.created) == 1
    w.card_status["t_00000001"] = "done"
    w.runs = [run(12, at="2026-12-03T12:00:00Z")] + w.runs
    res = go(w, go=True)
    assert [(a["run"], a["did"]) for a in res["actions"]] == [("12", "created")] and len(w.created) == 2


def test_a_failed_card_creation_is_reported_and_tried_again_next_pass(w):
    arm(w)
    w.runs = [run(10)]
    w.create_fails = True
    res = go(w, go=True)
    assert res["actions"] == [] and "board is locked" in res["errors"][0]
    assert "10" not in cifix.load_state(w.state)["handled"]
    w.create_fails = False
    assert [a["did"] for a in go(w, go=True)["actions"]] == ["created"]


def test_a_gh_failure_is_an_error_not_a_crash(w, monkeypatch):
    arm(w)

    def boom(*a, **k):
        raise RuntimeError("gh: HTTP 401")
    monkeypatch.setattr(cifix, "list_runs", boom)
    res = go(w, go=True)
    assert res["errors"] == [f"{SLUG}@app/integration: gh: HTTP 401"] and w.created == []


def test_run_id_is_a_dry_run_only(w):
    arm(w)
    w.runs = [run(6, at="2020-01-01T00:00:00Z")]
    assert [a["did"] for a in go(w, run_id="6")["actions"]] == ["would create a card"]
    res = go(w, go=True, run_id="6")
    assert res["errors"] and w.created == []


def test_render_says_what_happened(w):
    arm(w)
    w.runs = [run(10)]
    out = cifix.render(go(w, go=True), True)
    assert "live" in out and "run 10" in out and "created t_00000001" in out and "[checks / Lint]" in out
    assert "no new red runs" in cifix.render(go(w, go=True), True)


# ---- the failure text --------------------------------------------------------------------------

def test_step_log_is_the_failing_step_without_runner_cleanup():
    out = cifix.step_log(JOB_LOG, "Lint")
    assert "Upload.tsx" in out and "no-unescaped-entities" in out and "exit code 1" in out
    assert "Post job cleanup" not in out and "git version" not in out and "runner version" not in out
    assert "##[" not in out and "2026-12-02T" not in out


def test_step_log_without_an_error_marker_is_the_trimmed_whole_log():
    assert "plain" in cifix.step_log("2026-12-02T19:21:39.7Z plain text\n", "x")


def test_card_body_names_the_run_the_repo_and_the_rules():
    body = cifix.card_body(T, SLUG, run(10), {"job": "checks", "step": "Lint", "excerpt": "boom"})
    for needle in ("actions/runs/10", "Failing job: checks", "step: Lint", "boom", "Fixture data only", T["repo"]):
        assert needle in body
    assert "back office" not in body.lower()
