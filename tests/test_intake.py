"""Intake: a goal paragraph becomes a drafted plan (Phase 3b).

`plangraph new <vault-path> --goal ...` creates the plan with service.create_plan
(`autosend: false` frontmatter, plus `repo_host:`/`spec_writer:` when given) and asks
the plan's spec writer for its whole body: a JSON list of `add` ops. The ops become a
proposal (actor `spec-writer`); intake never writes plan nodes itself. A plan path
that already exists is refused before any model call, and a reply with no parseable
ops leaves the plan file with its goal and no proposal (exit 1).
"""
import json
import re
import subprocess
import sys

import pytest



@pytest.fixture(autouse=True)
def _only_reviewer(monkeypatch):
    """Pin the Hermes profiles these tests see: only reviewer exists, so the resolved intake
    profile is the same on every machine (the host's real ~/.hermes must not decide it)."""
    monkeypatch.setattr(intake, "_exists", lambda name: name == "reviewer")

def _purge_foreign_site_packages() -> None:
    # The accept line can run under a PYTHONPATH that leaks another Python
    # version's site-packages (shared terminal env between agent and worker).
    # Foreign-version packages (e.g. a 3.14-native pydantic_core) then shadow
    # the venv's on sys.path and `from plangraph import cli` dies with an ABI
    # ImportError. Purge entries whose site-packages belong to a different
    # interpreter (same pattern as test_cli_accept.py).
    own = f"python{sys.version_info[0]}.{sys.version_info[1]}"
    for entry in list(sys.path):
        if "site-packages" not in entry:
            continue
        m = re.search(r"python\d+\.\d+", entry)
        if m and m.group(0) != own:
            sys.path.remove(entry)


_purge_foreign_site_packages()

from plangraph import cli, intake, journal, model, service, suggest  # noqa: E402

PLAN = "Drafts/Intake.md"
GOAL = ("Add a replay mode to the game: play back the last 30 s of a run\n"
        "frame by frame from the HUD, without changing the physics.")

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
    {"op": "add", "parent": "replay", "title": "Play the last 30 s back from the HUD",
     "fields": {"id": "playback", "kind": "task", "size": "M",
                "needs": ["replay-source", "record-frames"],
                "code": ["game/hud.js"], "accept": ["run: node --test tests/replay.test.js"]},
     "desc": "playback_mode steps the recorded frames from the HUD key."},
]
# same, but record-frames has an empty needs:: - the screen flags it, so the repair round must run
BAD_OPS = [
    {**op, "fields": {**op.get("fields", {}), **({"needs": []} if op.get("fields", {}).get("id") == "record-frames" else {})}}
    for op in GOOD_OPS
]


@pytest.fixture()
def env(tmp_path, monkeypatch):
    monkeypatch.setattr(service, "VAULT", tmp_path)
    monkeypatch.setenv("PLANGRAPH_JOURNAL_DIR", str(tmp_path / "journal"))
    journal.last_error = None
    return tmp_path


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


def runner(reply):
    """A runner returning `reply` on every call, recording each (profile, prompt)."""
    calls = []

    def run(profile, qfile, timeout):
        calls.append({"profile": profile, "text": qfile.read_text(encoding="utf-8")})
        return reply

    return run, calls


def runner_seq(*replies):
    """A runner returning the given replies in order, recording each (profile, prompt)."""
    calls = []
    it = iter(replies)

    def run(profile, qfile, timeout):
        calls.append({"profile": profile, "text": qfile.read_text(encoding="utf-8")})
        return next(it)

    return run, calls


def test_new_creates_the_plan_and_drafts_a_proposal(env, repo):
    run, calls = runner(json.dumps(GOOD_OPS))
    d = intake.draft_plan(PLAN, GOAL, run, repo=str(repo), profile="main", critic=False)
    assert d["ok"] and d["error"] == ""
    assert d["profile"] == "main" and d["attempts"] == 1
    assert d["ops"] == GOOD_OPS
    p = d["proposal"]
    assert p["status"] == "open" and p["actor"] == "spec-writer" and p["source"] == "draft"
    assert p["plan"] == PLAN and p["request"] == GOAL and p["ops"] == GOOD_OPS
    assert p["base"] == model.load_plan(env, PLAN).file_hashes()
    # the plan file has the required frontmatter and its goal, but no drafted nodes yet
    text = (env / PLAN).read_text()
    assert "type: plan" in text and f"repo: {repo}" in text
    assert "autosend: false" in text and "spec_writer: main" in text
    assert GOAL.splitlines()[0] in text
    assert "## " not in text  # intake never writes plan nodes
    assert len(calls) == 1 and calls[0]["profile"] == "main"


def test_spec_writer_defaults_to_reviewer(env, repo):
    run, calls = runner(json.dumps(GOOD_OPS))
    intake.draft_plan(PLAN, GOAL, run, repo=str(repo))
    assert calls[0]["profile"] == "reviewer"
    plan = model.load_plan(env, PLAN)
    assert intake.spec_writer(plan) == "reviewer"
    plan.meta = {"planner": "cheap"}  # no spec_writer: the planner frontmatter wins
    assert intake.spec_writer(plan) == "cheap"
    plan.meta = {"planner": "cheap", "spec_writer": "main"}  # and spec_writer wins over it
    assert intake.spec_writer(plan) == "main"


def test_new_refuses_an_existing_path_before_any_model_call(env):
    (env / "Drafts").mkdir()
    (env / PLAN).write_text("---\ntype: plan\n---\n# Old\n")
    called = []

    def run(profile, qfile, timeout):
        called.append(1)
        return "[]"

    with pytest.raises(FileExistsError):
        intake.draft_plan(PLAN, GOAL, run)
    assert not called
    assert (env / PLAN).read_text() == "---\ntype: plan\n---\n# Old\n"


def test_a_reply_with_no_parseable_ops_leaves_the_goal_and_no_proposal(env, repo):
    run, calls = runner("I think we should explore replays more before committing to a design.")
    d = intake.draft_plan(PLAN, GOAL, run, repo=str(repo))
    assert not d["ok"] and d["proposal"] is None
    assert d["attempts"] == 2 and len(calls) == 2
    assert any("no JSON list" in p for p in d["problems"])
    # nothing was drafted, so the empty stub is removed (Retry with the same name must not say "already exists")
    assert d["stub_removed"] is True and not (env / PLAN).exists()


def test_repair_round_feeds_back_the_apply_problems(env, repo):
    run, calls = runner_seq(json.dumps(BAD_OPS), json.dumps(GOOD_OPS))
    d = intake.draft_plan(PLAN, GOAL, run, repo=str(repo), critic=False)
    assert d["ok"] and d["attempts"] == 2 and d["problems"] == []
    # the second prompt carries the first answer and the screen problem it caused
    assert json.dumps(BAD_OPS) in calls[1]["text"]
    assert "YOUR PREVIOUS ANSWER" in calls[1]["text"]
    assert "empty needs" in calls[1]["text"]


def test_a_runner_error_returns_plainly_without_a_proposal(env, repo):
    def run(profile, qfile, timeout):
        raise suggest.PlannerError("the planner is down")

    d = intake.draft_plan(PLAN, GOAL, run, repo=str(repo))
    assert not d["ok"] and d["proposal"] is None and d["attempts"] == 0
    assert "the planner is down" in d["error"]


def test_build_prompt_carries_skill_files_goal_and_instruction(env, repo):
    run, _ = runner(json.dumps(GOOD_OPS))
    intake.draft_plan(PLAN, GOAL, run, repo=str(repo))
    plan = model.load_plan(env, PLAN)
    prompt = intake.build_prompt(plan, GOAL)
    assert "Turn a goal into a plan" in prompt            # the skill text, read from the repo
    assert "plangraph-planner" in prompt
    assert GOAL in prompt
    assert "game/state.js" in prompt and "game/hud.js" in prompt  # the repo's file list (no map yet)
    assert "SURVEY PACK" not in prompt
    assert "JSON list of `add` ops" in prompt
    assert 'parent: "root"' in prompt
    assert "option" in prompt and "kind" in prompt


def test_build_prompt_uses_the_survey_pack_when_the_plan_has_a_map(env, repo):
    run, _ = runner(json.dumps(GOOD_OPS))
    intake.draft_plan(PLAN, GOAL, run, repo=str(repo))
    (env / "Drafts" / "System.md").write_text(
        f"---\ntype: system\nrepo: {repo}\n---\n# System\n\n## Engine\nid:: engine\ncode:: game/*.js\n")
    plan = model.load_plan(env, PLAN)
    prompt = intake.build_prompt(plan, GOAL)
    assert "SURVEY PACK" in prompt


def test_journal_records_the_draft(env, repo):
    run, _ = runner_seq("not json at all", json.dumps(GOOD_OPS))
    d = intake.draft_plan(PLAN, GOAL, run, repo=str(repo), critic=False)
    assert d["ok"]
    entries = journal.read_entries(PLAN, kinds=["plan.drafted"])
    assert len(entries) == 1
    e = entries[0]
    assert e["actor"] == "spec-writer"
    assert e["profile"] == "reviewer" and e["attempts"] == 2 and e["ops"] == len(GOOD_OPS)
    assert isinstance(e["seconds"], (int, float)) and e["seconds"] >= 0


def test_cli_new_prints_the_proposal_and_the_review_command(env, repo, capsys, monkeypatch):
    run, calls = runner(json.dumps(GOOD_OPS))
    monkeypatch.setattr(suggest, "_run_hermes", run)
    code = cli.main(["new", PLAN, "--goal", GOAL, "--repo", str(repo), "--repo-host", "remote-box",
                     "--project", "Replay", "--profile", "main"])
    out = capsys.readouterr().out
    assert code == 0 and calls and calls[0]["profile"] == "main"
    lines = out.splitlines()
    assert lines[0].startswith(f"drafted {PLAN}: proposal ")
    pid = lines[0].split("proposal ")[1].split(" ")[0]
    assert f"Review it: plangraph proposal {PLAN} {pid}" in out
    # the plan's short summary comes before the accept hint
    sline = next(l for l in lines if l.startswith("The draft has "))
    assert re.fullmatch(r"The draft has \d+ sections? and \d+ tasks?, (none|\d+) of them yours\.", sline), sline
    assert lines.index(sline) < lines.index(f"Accept it: plangraph proposal {PLAN} {pid} --accept")
    assert lines[-1] == f"Accept it: plangraph proposal {PLAN} {pid} --accept"     # the output ends with how to accept
    # the printed review command works and shows the draft for acceptance
    code2 = cli.main(["proposal", PLAN, pid])
    out2 = capsys.readouterr().out
    assert code2 == 0 and pid in out2
    assert f"Accept with: plangraph proposal {PLAN} {pid}" in out2
    # the plan file has every frontmatter the card names
    text = (env / PLAN).read_text()
    assert ("repo_host: remote-box" in text and "project: Replay" in text
            and "autosend: false" in text and "spec_writer: main" in text)
    p = service.proposal_get(PLAN, pid)
    assert (p["status"], p["actor"], p["source"], p["request"]) == ("open", "spec-writer", "draft", GOAL)


def test_cli_new_exit_1_when_no_proposal(env, repo, capsys, monkeypatch):
    run, _ = runner("no plan, sorry - I only have questions")
    monkeypatch.setattr(suggest, "_run_hermes", run)
    code = cli.main(["new", PLAN, "--goal", GOAL, "--repo", str(repo)])
    out = capsys.readouterr().out
    assert code == 1
    assert out.startswith("ERROR:")
    assert "not kept" in out and "no proposal" in out and "attempt(s)" in out
    assert not (env / PLAN).exists()


def test_cli_new_help_names_the_default_profile(capsys):
    with pytest.raises(SystemExit):
        cli.main(["new", "--help"])
    out = capsys.readouterr().out
    assert "reviewer" in out and "--new-repo" in out and "--title" in out


# ---------------------------------------------------------------------------------- new repo, title --
def test_create_repo_makes_a_git_repo_with_a_readme_and_one_commit(tmp_path):
    got = intake.create_repo("plant-cli", "Plant CLI", root=tmp_path)
    d = tmp_path / "plant-cli"
    assert got == {"path": str(d), "created": True, "reused": False}
    assert (d / ".git").exists() and (d / "README.md").read_text().startswith("# Plant CLI")
    log = subprocess.run(["git", "-C", str(d), "log", "--format=%s"], capture_output=True, text=True).stdout.split()
    assert len(log) == 3 and " ".join(log) == "plangraph: new project"
    # a second try reuses the scaffold it made; a real folder is a clash
    assert intake.create_repo("plant-cli", root=tmp_path)["reused"] is True
    (tmp_path / "other").mkdir()
    with pytest.raises(intake.RepoError, match="already exists"):
        intake.create_repo("other", root=tmp_path)


def test_new_repo_names_are_validated(tmp_path):
    for bad in ("", "has space", "a/b", "../x", ".hidden", "x.lock"):
        with pytest.raises(intake.RepoError):
            intake.new_repo_path(bad, tmp_path) if bad != "a/b" else intake.new_repo_path(str(tmp_path / "a" / "b"), tmp_path)
    assert intake.new_repo_path(str(tmp_path / "fine"), tmp_path) == tmp_path.resolve() / "fine"


def test_repo_state_says_whether_a_typed_path_can_be_created(tmp_path):
    (tmp_path / "there").mkdir()
    assert intake.repo_state(str(tmp_path / "there"), tmp_path)["exists"] is True
    st = intake.repo_state("fresh", tmp_path)
    assert st["creatable"] and not st["exists"] and st["path"] == str(tmp_path.resolve() / "fresh")
    assert not intake.repo_state("bad name", tmp_path)["creatable"]


def test_draft_plan_new_repo_creates_the_repo_and_points_the_plan_at_it(env, tmp_path, monkeypatch):
    root = tmp_path / "projects"
    root.mkdir()
    monkeypatch.setenv("PLANGRAPH_REPOS_ROOT", str(root))
    run, calls = runner(json.dumps(GOOD_OPS))
    d = intake.draft_plan(PLAN, GOAL, run, repo="replay-tool", new_repo=True, profile="main", critic=False)
    assert d["ok"] and (root / "replay-tool" / ".git").exists()
    assert f"repo: {root.resolve() / 'replay-tool'}" in (env / PLAN).read_text()
    assert "scaffolds the project" in calls[0]["text"]


def test_draft_plan_new_repo_refuses_a_clash_before_anything_is_made(env, tmp_path, monkeypatch):
    root = tmp_path / "projects"
    (root / "taken").mkdir(parents=True)
    monkeypatch.setenv("PLANGRAPH_REPOS_ROOT", str(root))
    run, calls = runner(json.dumps(GOOD_OPS))
    with pytest.raises(intake.RepoError):
        intake.draft_plan(PLAN, GOAL, run, repo="taken", new_repo=True, profile="main", critic=False)
    assert not calls and not (env / PLAN).exists()


def test_a_failed_draft_removes_the_repo_it_just_made(env, tmp_path, monkeypatch):
    root = tmp_path / "projects"
    root.mkdir()
    monkeypatch.setenv("PLANGRAPH_REPOS_ROOT", str(root))
    run, _ = runner("no plan, sorry - I only have questions")
    d = intake.draft_plan(PLAN, GOAL, run, repo="replay-tool", new_repo=True, profile="main", critic=False)
    assert not d["ok"] and not (root / "replay-tool").exists() and not (env / PLAN).exists()


def test_repo_missing_finding_is_worded_for_a_repo_meant_to_be_created():
    line = intake._finding_line({"code": "repo-missing", "severity": "warn", "node": None, "msg": "repo: /x is a local path that does not exist on this machine"})
    assert "does not exist yet" in line and "New repo" in line


def test_fallback_title_cuts_at_a_clause_and_drops_dangling_words():
    f = intake.fallback_title
    assert f("A tiny CLI that tracks my plant watering, with reminders and sqlite") == "Tiny CLI"
    assert f("Build a plan for my weekend camping trip for") == "Plan for my weekend camping trip"
    assert f("I want to plan a weekend camping trip for the family of five") == "Weekend camping trip for the family"
    assert f("Plant watering reminders: a CLI") == "Plant watering reminders"
    assert f("   \n  ") == "" and f("my the of") == ""
    assert not f("Write a script to move the files to").endswith((" to", " the"))


def test_the_questions_reply_can_carry_a_title(env):
    reply = json.dumps({"title": "Plant watering CLI for", "questions": [
        {"q": "One?", "suggestions": ["a", "b"]}, {"q": "Two?", "suggestions": ["a", "b"]}]})
    run, _ = runner(reply)
    got = intake.questions_with_context("a tiny CLI that tracks my plant watering", runner=run)
    assert got["title"] == "Plant watering CLI"
    run2, _ = runner(json.dumps([{"q": "One?", "suggestions": ["a"]}, {"q": "Two?", "suggestions": ["a"]}]))
    assert intake.questions_with_context("a tiny CLI that tracks my plant watering, daily", runner=run2)["title"] == "Tiny CLI"


def test_the_drafter_prompt_keeps_environment_checks_off_the_chain_root(env, repo):
    plan_text = intake.build_prompt(model.load_plan(env, service.create_plan(PLAN, "X", goal=GOAL) and PLAN), GOAL, {"kind": "software", "repo": ""})
    assert "environment check" in plan_text and "never the root of the build chain" in plan_text
    assert "scaffolds" in plan_text
