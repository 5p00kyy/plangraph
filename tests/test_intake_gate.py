"""Intake gate: the draft is checked and critiqued before it reaches the owner (Phase 3b).

After `draft_plan` stores its proposal, `review_draft` dry-applies the proposal's ops into
an in-memory plan (ops.Editor's texts, the same dry apply proposals._dry_run uses) and runs
analysis.analyse on it; warnings and errors are counted by check name. When any watch-set
check (intake.GATE_CHECKS) fires, one repair round goes back to the spec writer with those
findings and the result supersedes the proposal; a draft that is still dirty afterwards is
stored anyway with its remaining findings listed on the proposal, never silently dropped.
Then one critic pass (critique.run) runs and its findings' ids are recorded on the
proposal; a critic that cannot run (missing profile) leaves the checked proposal in place
and reports the critic's error. `draft_plan` runs both steps by default; critic=False
skips only the critic.
"""
import json
import re
import subprocess
import sys

import pytest


def _purge_foreign_site_packages() -> None:
    # The accept line can run under a PYTHONPATH that leaks another Python
    # version's site-packages (shared terminal env between agent and worker).
    # Foreign-version packages (e.g. a 3.14-native pydantic_core) then shadow
    # the venv's on sys.path and the mcp import dies with an ABI ImportError.
    # Purge entries whose site-packages belong to a different interpreter
    # (same pattern as test_intake.py).
    own = f"python{sys.version_info[0]}.{sys.version_info[1]}"
    for entry in list(sys.path):
        if "site-packages" not in entry:
            continue
        m = re.search(r"python\d+\.\d+", entry)
        if m and m.group(0) != own:
            sys.path.remove(entry)


_purge_foreign_site_packages()

from plangraph import intake, journal, model, overlays, proposals, registry, service, suggest  # noqa: E402

PLAN = "Drafts/Gated.md"
GOAL = ("Add a replay mode to the game: play back the last 30 s of a run\n"
        "frame by frame from the HUD, without changing the physics.")

# a clean draft (gate-watch set stays quiet: no-code-map is a map warning, not a gate check)
GOOD_OPS = [
    {"op": "add", "parent": "root", "title": "Replay: stored frames or sampled state?",
     "fields": {"id": "replay-source", "kind": "decision", "size": "S", "owner": "you",
                "option": ["store the full state each frame - exact replay, more memory",
                           "sample positions at 60 Hz - cheap, drifts over 30 s"]},
     "desc": "How much state does replay capture, and where does it live?"},
    {"op": "add", "parent": "root", "title": "Record and play back", "fields": {"id": "replay"}},
    {"op": "add", "parent": "replay", "title": "Record frames during a run",
     "fields": {"id": "record-frames", "kind": "task", "size": "S", "needs": ["replay-source"],
                "code": ["game/state.js", "tests/replay.test.js"], "new": ["tests/replay.test.js"],
                "accept": ["run: node --test tests/replay.test.js"]},
     "desc": "record_frame(state) appends to a ring buffer of the last 30 s."},
]
# the repair round's replies carry the decision too: a full corrected ops list, the way the
# repair prompt asks for it. The task names every accept file in code:: and its needs::, so the
# only problem in DIRTY_OPS is the prose accept line (prose-accept)
DECISION = {
    "op": "add", "parent": "root", "title": "Replay: stored frames or sampled state?",
    "fields": {"id": "replay-source", "kind": "decision", "size": "S", "owner": "you",
               "option": ["store the full state each frame - exact replay, more memory",
                          "sample positions at 60 Hz - cheap, drifts over 30 s"]},
    "desc": "How much state does replay capture, and where does it live?",
}
# same task, but its only accept line is prose: prose-accept fires on the draft
DIRTY_OPS = [
    DECISION,
    {"op": "add", "parent": "root", "title": "Record frames during a run",
     "fields": {"id": "record-frames", "kind": "task", "size": "S", "needs": ["replay-source"],
                "code": ["game/state.js", "tests/replay.test.js"], "new": ["tests/replay.test.js"],
                "accept": ["the replay plays back correctly"]}},
]
# the repair round's reply: the same task with a typed accept line - the finding is cleared
FIXED_OPS = [
    DECISION,
    {"op": "add", "parent": "root", "title": "Record frames during a run",
     "fields": {"id": "record-frames", "kind": "task", "size": "S", "needs": ["replay-source"],
                "code": ["game/state.js", "tests/replay.test.js"], "new": ["tests/replay.test.js"],
                "accept": ["run: node --test tests/replay.test.js"]}},
]
# the critic's findings over the goal-only plan: a decision (no needs:: on a decision) and a
# desc on the goal node
CRITIC_OPS = [
    {"op": "add", "parent": "root", "title": "Bound the replay buffer's memory",
     "fields": {"id": "buffer-bound", "kind": "decision", "size": "S", "owner": "you",
                "option": ["cap at 30 s of full state - the goal's horizon, simple",
                           "a smaller ring, drop oldest first - less memory, the tail is lost"]},
     "desc": "How large should the replay buffer be?"},
    {"op": "desc", "node": "root", "text": "Replay the last 30 s of a run from the HUD."},
]


@pytest.fixture()
def repo(tmp_path):
    r = tmp_path / "repo"
    (r / "game").mkdir(parents=True)
    (r / "game" / "state.js").write_text("// game state\n")
    (r / "game" / "hud.js").write_text("// HUD\n")
    (r / "AGENTS.md").write_text("Test repo. Test with `node --test`.\n")
    subprocess.run(["git", "init", "-q", str(r)], check=True)
    subprocess.run(["git", "add", "-A"], cwd=r, check=True)
    return r


@pytest.fixture()
def env(tmp_path, monkeypatch):
    monkeypatch.setattr(service, "VAULT", tmp_path)
    monkeypatch.setenv("PLANGRAPH_JOURNAL_DIR", str(tmp_path / "journal"))
    journal.last_error = None
    # a fake HERMES home with NO profiles: the default critic profile is missing, so a critic
    # pass fails cleanly before any model call
    home = tmp_path / "hermes"
    (home / "profiles").mkdir(parents=True)
    monkeypatch.setattr(registry, "HERMES", home)
    monkeypatch.setattr(overlays, "HERMES", home)
    # the drafts below expect the no-code-map warning a machine with graphify gives; without the optional
    # tool it is only info (tests/test_map_fresh.py covers that), so the lookup is pinned here
    monkeypatch.setattr(overlays, "graphify_installed", lambda: True)
    return tmp_path


def add_profile(home, name):
    (home / "profiles" / name).mkdir(parents=True)
    (home / "profiles" / name / "config.yaml").write_text("model:\n  default: test-model\n")


def runner_seq(*replies):
    """A runner returning the given replies in order (the last one repeats), recording each call."""
    calls = []

    def run(profile, qfile, timeout):
        calls.append({"profile": profile, "text": qfile.read_text(encoding="utf-8")})
        return replies[min(len(calls) - 1, len(replies) - 1)]

    return run, calls


def make_plan(repo, autosend="false"):
    service.create_plan(PLAN, "Gated replay", goal=GOAL, repo=str(repo))
    service.apply(PLAN, [{"op": "meta", "field": "autosend", "value": autosend},
                         {"op": "meta", "field": "spec_writer", "value": "main"}], actor="cli")
    return model.load_plan(service.VAULT, PLAN)


def store_draft(ops, plan, raw=None):
    """Store ops as an open draft proposal, the way the intake gate expects to find them."""
    return proposals.create(PLAN, ops, reason="the intake draft", actor="spec-writer",
                            source="draft", base=plan.file_hashes(), request=GOAL,
                            profile="main", raw=raw or json.dumps(ops))


def test_clean_draft_is_checked_and_critic_by_default(env, repo):
    add_profile(env / "hermes", "reviewer")  # the intake critic profile, so the critic can run
    run, calls = runner_seq(json.dumps(GOOD_OPS), json.dumps(CRITIC_OPS))
    d = intake.draft_plan(PLAN, GOAL, run, repo=str(repo), profile="main")
    assert d["ok"] and d["error"] == ""
    p = d["proposal"]
    assert p["status"] == "open" and p["actor"] == "spec-writer" and p["source"] == "draft"
    # no watch-set check fired: no repair round
    assert d["gate"]["repaired"] is False and d["gate"]["findings"] == []
    # the critic's changes are FOLDED INTO the one draft: one open proposal, the draft's ops plus the critic's
    assert d["gate"]["critic"]["ok"] and d["gate"]["critic"]["profile"] == "reviewer"
    assert p["ops"] == GOOD_OPS + CRITIC_OPS
    assert p["critic_findings"] == ["buffer-bound", "root"] and p["critic_by"] == "reviewer"
    assert [x["id"] for x in proposals.list_proposals(PLAN)] == [p["id"]]
    assert p["supersedes"] and proposals.get(PLAN, p["supersedes"])["status"] == "dropped"
    # one spec-writer call plus one critic call; the gate never wrote the plan file
    assert [x["profile"] for x in calls] == ["main", "reviewer"]
    assert (env / PLAN).read_text(encoding="utf-8").startswith("---")


def test_a_critic_that_cannot_run_leaves_the_checked_draft_in_place(env, repo):
    # no profiles at all: planner is missing, so the critic fails cleanly before any model call
    run, calls = runner_seq(json.dumps(GOOD_OPS))
    d = intake.draft_plan(PLAN, GOAL, run, repo=str(repo), profile="main")
    assert d["ok"] and d["proposal"]["ops"] == GOOD_OPS and d["proposal"]["critic_findings"] == []
    g = d["gate"]
    assert g["ok"] and "no Hermes profile 'planner'" in g["critic_error"]
    assert [x["profile"] for x in calls] == ["main"]
    assert len(proposals.list_proposals(PLAN)) == 1


def test_critic_changes_that_do_not_apply_leave_the_draft_unchanged_and_say_why(env, repo):
    add_profile(env / "hermes", "reviewer")
    bad = [{"op": "set", "node": "no-such-node", "field": "size", "value": "S"}]
    run, _ = runner_seq(json.dumps(GOOD_OPS), json.dumps(bad))
    d = intake.draft_plan(PLAN, GOAL, run, repo=str(repo), profile="main")
    assert d["ok"] and d["proposal"]["ops"] == GOOD_OPS
    assert "did not apply" in d["gate"]["critic_error"]
    assert len(proposals.list_proposals(PLAN)) == 1


def test_a_critic_with_nothing_to_change_adds_no_second_proposal(env, repo):
    add_profile(env / "hermes", "reviewer")
    run, _ = runner_seq(json.dumps(GOOD_OPS), "[]")
    d = intake.draft_plan(PLAN, GOAL, run, repo=str(repo), profile="main")
    assert d["ok"] and d["proposal"]["ops"] == GOOD_OPS and d["proposal"]["critic_findings"] == []
    assert len(proposals.list_proposals(PLAN)) == 1


def test_the_critic_reads_the_draft_not_the_empty_plan(env, repo):
    add_profile(env / "hermes", "reviewer")
    run, calls = runner_seq(json.dumps(GOOD_OPS), "[]")
    intake.draft_plan(PLAN, GOAL, run, repo=str(repo), profile="main")
    assert "Record frames during a run" in calls[1]["text"]


def test_draft_plan_critic_false_skips_only_the_critic(env, repo):
    add_profile(env / "hermes", "reviewer")  # the critic would have run if it were not skipped
    run, calls = runner_seq(json.dumps(GOOD_OPS))
    d = intake.draft_plan(PLAN, GOAL, run, repo=str(repo), profile="main", critic=False)
    assert d["ok"] and d["gate"]["ok"]
    assert d["gate"]["critic"] is None and d["gate"]["critic_error"] == ""
    assert d["proposal"]["status"] == "open"
    assert d["proposal"]["check_counts"] == {"no-code-map": {"warnings": 1, "errors": 0}}
    assert d["proposal"]["critic_findings"] == []
    assert len(calls) == 1 and calls[0]["profile"] == "main"


def test_a_dirty_draft_gets_one_repair_round_and_is_superseded(env, repo):
    plan = make_plan(repo)
    p = store_draft(DIRTY_OPS, plan)
    run, calls = runner_seq(json.dumps(FIXED_OPS))
    g = intake.review_draft(PLAN, p["id"], run, critic=False)
    assert g["ok"] and g["repaired"] and g["superseded"] == p["id"]
    # the finding was sent back to the spec writer, once
    assert len(calls) == 1 and calls[0]["profile"] == "main"
    assert "prose-accept" in calls[0]["text"] and "Fix every problem" in calls[0]["text"]
    # the clean repair supersedes the original draft
    newp = g["proposal"]
    assert newp["id"] != p["id"] and newp["supersedes"] == p["id"]
    assert newp["status"] == "open" and newp["ops"] == FIXED_OPS and newp["problems"] == []
    assert newp["check_counts"] == {"no-code-map": {"warnings": 1, "errors": 0}}
    assert newp["critic_findings"] == [] and newp["needs_override"] is False
    assert g["check_counts"] == newp["check_counts"] and g["findings"] == []
    # the original is dropped, not deleted
    old = proposals.get(PLAN, p["id"])
    assert old["status"] == "dropped" and "superseded" in old["drop_reason"]


def test_a_dirty_draft_gets_repaired_through_the_default_runner(env, repo, monkeypatch):
    # plangraph new passes runner=None (cli.py), so the repair round must go through
    # suggest._run_hermes - the default runner - not an injected one.
    plan = make_plan(repo)
    p = store_draft(DIRTY_OPS, plan)
    run, calls = runner_seq(json.dumps(FIXED_OPS))
    monkeypatch.setattr(suggest, "_run_hermes", run)
    g = intake.review_draft(PLAN, p["id"], None, critic=False)
    assert g["ok"] and g["repaired"] and g["superseded"] == p["id"]
    # exactly one repair round, through the default runner, with the finding and the fix ask
    assert len(calls) == 1 and calls[0]["profile"] == "main"
    assert "prose-accept" in calls[0]["text"] and "Fix every problem" in calls[0]["text"]
    # the clean repair supersedes the original draft
    newp = g["proposal"]
    assert newp["id"] != p["id"] and newp["supersedes"] == p["id"] and newp["status"] == "open"
    assert newp["ops"] == FIXED_OPS and newp["problems"] == []
    assert newp["check_counts"] == {"no-code-map": {"warnings": 1, "errors": 0}}
    assert proposals.get(PLAN, p["id"])["status"] == "dropped"


def test_a_still_dirty_repair_is_stored_anyway_with_its_findings(env, repo):
    plan = make_plan(repo, autosend="maybe")  # unknown frontmatter value: unknown-value on the baseline
    p = store_draft(FIXED_OPS, plan)
    run, calls = runner_seq(json.dumps(FIXED_OPS))  # the repair round fixes nothing
    g = intake.review_draft(PLAN, p["id"], run, critic=False)
    assert g["ok"] and g["repaired"] and g["superseded"] == p["id"] and len(calls) == 1
    # the finding still fires after the repair round
    assert g["findings"] and all("unknown-value" in f for f in g["findings"])
    # stored anyway, never silently dropped: the remaining findings are listed on the proposal
    newp = g["proposal"]
    assert newp["status"] == "open" and newp["supersedes"] == p["id"]
    assert newp["problems"] == g["findings"] and newp["needs_override"] is True
    assert newp["check_counts"]["unknown-value"]["errors"] == 1
    assert proposals.get(PLAN, p["id"])["status"] == "dropped"


def test_a_repair_round_that_comes_back_unusable_keeps_the_draft_listed(env, repo):
    plan = make_plan(repo)
    p = store_draft(DIRTY_OPS, plan)
    run, calls = runner_seq("not a JSON list of ops")
    g = intake.review_draft(PLAN, p["id"], run, critic=False)
    assert g["ok"]
    assert g["repaired"] is False and g["superseded"] == "" and len(calls) == 1
    assert g["findings"] and all("prose-accept" in f for f in g["findings"])
    # the original draft is still open, stored with its remaining findings listed
    assert g["proposal"]["id"] == p["id"] and g["proposal"]["status"] == "open"
    assert g["proposal"]["problems"] == g["findings"]
    assert [x["id"] for x in proposals.list_proposals(PLAN, status="open")] == [p["id"]]


def test_reviewing_a_closed_proposal_reports_an_error(env, repo):
    plan = make_plan(repo)
    p = store_draft(DIRTY_OPS, plan)
    proposals.drop(PLAN, p["id"], reason="superseded by hand", actor="cli")
    g = intake.review_draft(PLAN, p["id"], runner_seq("[]")[0])
    assert g["ok"] is False and g["proposal"] is None
    assert "already dropped" in g["error"]


# ---------------------------------------------------------------- the critic's op shape
# A recorded reviewer reply from a real draft: the right edits with other key names. The apply used to die on
# "an op is missing the field or node 'from'" and the draft was shown as "Checked: clean".
RECORDED_BAD_CRITIC = json.dumps([
    {"op": "link", "node": "record-frames", "needs": "replay-source"},
    {"op": "set", "id": "record-frames", "field": "size", "value": "M"},
    {"op": "desc", "node": "record-frames", "description": "record_frame(state) appends to a ring buffer."},
    {"op": "set", "node": "record-frames", "fields": {"owner": "you"}},
])


def test_normalize_op_shape_maps_the_recorded_critic_keys():
    got = intake.normalize_op_shape(json.loads(RECORDED_BAD_CRITIC))
    assert got[0] == {"op": "link", "from": "record-frames", "to": "replay-source"}
    assert got[1] == {"op": "set", "id": "record-frames", "field": "size", "value": "M", "node": "record-frames"}
    assert got[2]["op"] == "desc" and got[2]["text"].startswith("record_frame")
    assert got[3] == {"op": "set", "node": "record-frames", "field": "owner", "value": "you"}
    # a list of targets becomes one link each; junk is left alone, never raised
    assert intake.normalize_op_shape([{"op": "link", "from": "a", "to": ["b", "c"]}, "junk", {"op": "add"}]) == [
        {"op": "link", "from": "a", "to": "b"}, {"op": "link", "from": "a", "to": "c"}, "junk", {"op": "add"}]


def test_a_critic_with_the_wrong_key_names_now_has_its_edits_applied(env, repo):
    add_profile(env / "hermes", "reviewer")
    run, _ = runner_seq(json.dumps(GOOD_OPS), RECORDED_BAD_CRITIC)
    d = intake.draft_plan(PLAN, GOAL, run, repo=str(repo), profile="main")
    g = d["gate"]
    assert d["ok"] and g["critic_error"] == "", g["critic_error"]
    p = d["proposal"]
    assert p["critic_findings"] == ["record-frames"] and p["critic_unapplied"] == 0 and p["critic_error"] == ""
    assert len(p["ops"]) > len(GOOD_OPS)
    assert len(proposals.list_proposals(PLAN)) == 1


def test_critic_edits_that_still_cannot_apply_are_counted_and_the_good_ones_kept(env, repo):
    add_profile(env / "hermes", "reviewer")
    mixed = [{"op": "set", "node": "record-frames", "field": "size", "value": "M"},
             {"op": "set", "node": "no-such-node", "field": "size", "value": "S"},
             {"op": "wibble", "node": "record-frames"}]
    run, _ = runner_seq(json.dumps(GOOD_OPS), json.dumps(mixed))
    d = intake.draft_plan(PLAN, GOAL, run, repo=str(repo), profile="main")
    p = d["proposal"]
    assert d["ok"] and p["critic_unapplied"] == 2 and "2 of 3" in p["critic_error"]
    assert len(p["ops"]) == len(GOOD_OPS) + 1 and p["critic_findings"] == ["record-frames"]


def test_a_critic_whose_edits_all_fail_says_so_on_the_proposal_and_never_clean(env, repo):
    add_profile(env / "hermes", "reviewer")
    bad = [{"op": "set", "node": "no-such-node", "field": "size", "value": "S"}]
    run, _ = runner_seq(json.dumps(GOOD_OPS), json.dumps(bad))
    d = intake.draft_plan(PLAN, GOAL, run, repo=str(repo), profile="main")
    p = d["proposal"]
    assert p["ops"] == GOOD_OPS and p["critic_unapplied"] == 1 and "did not apply" in p["critic_error"]


def test_a_self_dependency_among_the_critics_ops_drops_only_that_op(env, repo):
    add_profile(env / "hermes", "reviewer")
    mixed = [{"op": "set", "node": "record-frames", "field": "size", "value": "M"},
             {"op": "link", "from": "record-frames", "to": "record-frames"},
             {"op": "link", "from": "replay", "to": "record-frames"},
             {"op": "desc", "node": "record-frames", "text": "Ring buffer of the last 30 s."},
             {"op": "set", "node": "record-frames", "field": "owner", "value": "you"}]
    run, _ = runner_seq(json.dumps(GOOD_OPS), json.dumps(mixed))
    d = intake.draft_plan(PLAN, GOAL, run, repo=str(repo), profile="main")
    p = d["proposal"]
    assert d["ok"], d
    assert p["critic_unapplied"] == 2, p["critic_error"]
    assert "2 of 5" in p["critic_error"] and "yourself" in p["critic_error"]
    assert len(p["ops"]) == len(GOOD_OPS) + 3
    assert not any(o.get("op") == "link" and o.get("from") == o.get("to") for o in p["ops"])


def test_a_malformed_critic_op_that_raises_is_dropped_not_fatal(env, repo):
    add_profile(env / "hermes", "reviewer")
    mixed = [{"op": "set", "node": "record-frames", "field": "size", "value": "M"},
             {"op": "wibble"},
             {"op": "link", "from": "record-frames"},
             {"op": "desc", "node": "record-frames", "text": "Ring buffer of the last 30 s."}]
    run, _ = runner_seq(json.dumps(GOOD_OPS), json.dumps(mixed))
    d = intake.draft_plan(PLAN, GOAL, run, repo=str(repo), profile="main")
    p = d["proposal"]
    assert d["ok"], d
    assert p["critic_unapplied"] == 2 and "2 of 4" in p["critic_error"] and "kept" in p["critic_error"]
    assert len(p["ops"]) == len(GOOD_OPS) + 2 and p["critic_findings"] == ["record-frames"]


def test_ops_that_apply_alone_but_not_together_keep_the_ones_that_do(env, repo, monkeypatch):
    add_profile(env / "hermes", "reviewer")
    ops = [{"op": "set", "node": "record-frames", "field": "size", "value": "M"},
           {"op": "desc", "node": "record-frames", "text": "first"},
           {"op": "set", "node": "record-frames", "field": "owner", "value": "you"}]
    real = intake._checked_plan

    def picky(rel, o):                     # the set as a whole refuses the `desc` op
        if any(isinstance(x, dict) and x.get("text") == "first" for x in o) and len(o) > len(GOOD_OPS):
            raise intake.OpError("these do not fit together")
        return real(rel, o)
    run, _ = runner_seq(json.dumps(GOOD_OPS), json.dumps(ops))
    monkeypatch.setattr(intake, "_checked_plan", picky)
    d = intake.draft_plan(PLAN, GOAL, run, repo=str(repo), profile="main")
    p = d["proposal"]
    assert d["ok"] and p["critic_unapplied"] == 1 and "do not fit together" in p["critic_error"]
    assert not any(o.get("text") == "first" for o in p["ops"]) and len(p["ops"]) == len(GOOD_OPS) + 2
