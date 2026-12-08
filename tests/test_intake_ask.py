"""Intake v2, ask side: questions first, then a draft shaped by kind, notes and answers.

`intake.questions` is one planner call returning 3-5 questions with suggested answers (an unreadable reply is an
empty list, never an error). `draft_plan` folds `kind`, vault `notes` (capped, vault-only) and `answers` into the
prompt and keeps them on the proposal as `intake`. `GET /api/new/repos` lists git repos. Intake plans keep
`autosend: false` and get no autonomy key. The model runner is always injected: no model is called.
"""
import json
import subprocess

import pytest
from fastapi.testclient import TestClient

from plangraph import api, intake, journal, service

PLAN = "Projects/Plan Offsite.md"
GOAL = "move the home network to the new house this weekend: new subnet maybe, tailscale, adguard DNS, check backups"

OPS = [
    {"op": "add", "parent": "root", "title": "Keep the old subnet?", "fields": {
        "id": "subnet", "kind": "decision", "size": "S", "owner": "you",
        "option": ["keep the old subnet - nothing to re-address, clashes if both sites are up",
                   "new subnet - clean, every static address changes"]},
     "desc": "Which subnet does the new house use?"},
    {"op": "add", "parent": "root", "title": "Network up", "fields": {"id": "network"}},
    {"op": "add", "parent": "network", "title": "Plug in the router and check the link", "fields": {
        "id": "router", "kind": "task", "size": "S", "needs": ["subnet"],
        "accept": ["you: every device gets an address and the internet works"]},
     "desc": "Owner plugs in the router; laptop on wifi loads a page."},
]



@pytest.fixture(autouse=True)
def _only_reviewer(monkeypatch):
    """Pin the Hermes profiles these tests see: only reviewer exists, so the resolved intake
    profile is the same on every machine (the host's real ~/.hermes must not decide it)."""
    monkeypatch.setattr(intake, "_exists", lambda name: name == "reviewer")

@pytest.fixture()
def env(tmp_path, monkeypatch):
    monkeypatch.setattr(service, "VAULT", tmp_path)
    monkeypatch.setenv("PLANGRAPH_JOURNAL_DIR", str(tmp_path / "journal"))
    journal.last_error = None
    return tmp_path


def runner(*replies):
    """A runner returning the replies in order (the last one repeats), recording each prompt."""
    calls, it = [], iter(replies)
    last = {"v": replies[-1]}

    def run(profile, qfile, timeout):
        calls.append({"profile": profile, "text": qfile.read_text(encoding="utf-8")})
        try:
            last["v"] = next(it)
        except StopIteration:
            pass
        return last["v"]

    return run, calls


def qjson(n=4):
    return json.dumps({"questions": [{"q": f"Question {i}?", "suggestions": ["yes", "no"]} for i in range(1, n + 1)]})


# ------------------------------------------------------------------------------------------- questions --
def test_questions_returns_ids_and_suggestions_from_one_planner_call():
    run, calls = runner(qjson(4))
    qs = intake.questions(GOAL, "project", runner=run)
    assert [q["id"] for q in qs] == ["q1", "q2", "q3", "q4"]
    assert qs[0] == {"id": "q1", "q": "Question 1?", "suggestions": ["yes", "no"]}
    assert len(calls) == 1 and calls[0]["profile"] == "reviewer"
    assert GOAL in calls[0]["text"] and "KIND: project" in calls[0]["text"]


def test_questions_tolerates_fences_think_blocks_and_prose():
    reply = "<think>hmm</think>Sure!\n```json\n" + qjson(3) + "\n```\nHope that helps."
    qs = intake.questions(GOAL, runner=runner(reply)[0])
    assert len(qs) == 3


def test_questions_caps_at_five_and_four_suggestions():
    reply = json.dumps({"questions": [{"q": f"Q{i}?", "suggestions": list("abcdefg")} for i in range(9)]})
    qs = intake.questions(GOAL, runner=runner(reply)[0])
    assert len(qs) == 5 and all(len(q["suggestions"]) == 4 for q in qs)


@pytest.mark.parametrize("reply", ["I would ask about the budget.", "", "[]", "{not json", '{"questions": []}',
                                   json.dumps({"questions": [{"q": "only one?", "suggestions": []}]})])
def test_an_unparseable_or_thin_reply_is_no_questions_never_an_error(reply):
    assert intake.questions(GOAL, runner=runner(reply)[0]) == []


def test_a_planner_that_cannot_be_asked_is_no_questions():
    from plangraph import suggest

    def down(profile, qfile, timeout):
        raise suggest.PlannerError("planner is down")

    assert intake.questions(GOAL, runner=down) == []


def test_questions_refuse_an_empty_goal():
    with pytest.raises(ValueError):
        intake.questions("   ")


# --------------------------------------------------------------------------------------------- notes ----
def test_notes_are_read_from_the_vault_and_capped(env):
    (env / "Notes").mkdir()
    (env / "Notes" / "a.md").write_text("A" * 9000)
    (env / "Notes" / "b.md").write_text("short note about the rack")
    text, used = intake.read_notes(["Notes/a.md", "Notes/b.md"])
    assert used == ["Notes/a.md", "Notes/b.md"]
    assert len(text) <= intake.NOTES_BUDGET + 200
    assert "short note about the rack" in text and "[... note cut here]" in text


@pytest.mark.parametrize("bad", ["../outside.md", "/etc/passwd", "Notes/a.txt", "Notes/missing.md"])
def test_notes_outside_the_vault_or_not_markdown_are_refused(env, bad):
    (env / "Notes").mkdir()
    (env / "Notes" / "a.txt").write_text("x")
    (env.parent / "outside.md").write_text("secret")
    with pytest.raises(ValueError):
        intake.read_notes([bad])


def test_a_symlink_out_of_the_vault_is_refused(env, tmp_path_factory):
    out = tmp_path_factory.mktemp("elsewhere") / "x.md"
    out.write_text("secret")
    (env / "link.md").symlink_to(out)
    with pytest.raises(ValueError):
        intake.read_notes(["link.md"])


# --------------------------------------------------------------------------------------- draft prompt ---
def test_kind_answers_and_notes_reach_the_prompt_and_the_proposal(env):
    (env / "Notes").mkdir()
    (env / "Notes" / "net.md").write_text("The shelf has 3 spare cables.")
    run, calls = runner(json.dumps(OPS))
    answers = [{"q": "When is the move?", "a": "this Saturday"}, {"q": "skipped", "a": "  "}, "junk"]
    d = intake.draft_plan(PLAN, GOAL, run, kind="project", notes=["Notes/net.md"], answers=answers, critic=False)
    assert d["ok"], d["error"]
    prompt = calls[0]["text"]
    assert "KIND: project" in prompt and "no `code` line is needed" in prompt and "rollback" in prompt
    assert "When is the move? -> this Saturday" in prompt and "skipped" not in prompt
    assert "The shelf has 3 spare cables." in prompt
    assert "runnable" not in prompt.split("INSTRUCTION")[-1]          # software wording is not in a project's rules
    stored = d["proposal"]["intake"]
    assert stored["kind"] == "project" and stored["notes"] == ["Notes/net.md"]
    assert stored["answers"] == [{"q": "When is the move?", "a": "this Saturday"}]


def test_research_tasks_are_allowed_in_software_and_non_code_drafts_and_code_anchors_stay():
    sw, pr = intake.instruction("software"), intake.instruction("project")
    assert "`kind: \"research\"`" in sw and "`kind: \"research\"`" in pr
    assert "`finding` line" in sw and "`finding` line" in pr and "real `code` anchors" in sw
    assert intake.instruction("research")            # still accepted for old clients


def test_questions_for_new_code_and_non_code_do_not_ask_about_repos_or_tests():
    run, calls = runner(qjson(3))
    intake.questions(GOAL, "project", runner=run)
    assert "Do not ask about repos, code, tests" in calls[0]["text"]
    run, calls = runner(qjson(3))
    intake.questions(GOAL, "software", runner=run)
    assert "no repo yet" in calls[0]["text"] and "existing codebase" in calls[0]["text"]
    run, calls = runner(qjson(3))
    intake.questions(GOAL, "software", repo="/nonexistent/repo", runner=run)
    assert "no repo yet" not in calls[0]["text"]


def test_each_kind_has_its_own_instruction():
    sw, pr, rs = (intake.instruction(k) for k in ("software", "project", "research"))
    assert "real files" in sw and "findings note" in rs and "no `code` line is needed" in pr
    assert len({sw, pr, rs}) == 3
    assert intake.instruction("") == intake.INSTRUCTION
    with pytest.raises(ValueError):
        intake.instruction("hobby")


def test_a_bad_note_or_kind_is_refused_before_the_plan_file_exists(env):
    called = []
    run = lambda *a: called.append(1) or "[]"  # noqa: E731
    with pytest.raises(ValueError):
        intake.draft_plan(PLAN, GOAL, run, notes=["../nope.md"])
    with pytest.raises(ValueError):
        intake.draft_plan(PLAN, GOAL, run, kind="hobby")
    assert not called and not (env / PLAN).exists()


def test_intake_plans_stay_safe_autosend_false(env):
    run, _ = runner(json.dumps(OPS))
    d = intake.draft_plan(PLAN, GOAL, run, kind="project", critic=False)
    assert d["ok"]
    head = (env / PLAN).read_text().split("---")[1]
    assert "autosend: false" in head        # nothing is sent until the owner switches it on; Settings' defaults are tested in test_new_plan_defaults


# ---------------------------------------------------------------------------------------------- api -----
@pytest.fixture()
def client(env):
    with api._JOBS_LOCK:
        api._JOBS.clear()
    return TestClient(api.app, client=("127.0.0.1", 50000))


def test_api_questions_returns_the_questions(client, monkeypatch):
    seen = {}

    def fake(goal, kind="", repo="", notes=None, runner=None, profile="", answers=None, context_exclude=None, include_projects=False):
        seen.update(goal=goal, kind=kind, repo=repo, notes=notes)
        return {"questions": [{"id": "q1", "q": "Q?", "suggestions": ["a"]}], "context": []}

    monkeypatch.setattr(intake, "questions_with_context", fake)
    r = client.post("/api/new/questions", json={"goal": "g", "kind": "research", "repo": "/x", "notes": ["a.md"]})
    assert r.status_code == 200 and r.json() == {"questions": [{"id": "q1", "q": "Q?", "suggestions": ["a"]}], "context": [], "title": ""}
    assert seen == {"goal": "g", "kind": "research", "repo": "/x", "notes": ["a.md"]}


def test_api_questions_with_an_unreadable_reply_is_200_and_empty(client, monkeypatch):
    from plangraph import suggest
    monkeypatch.setattr(suggest, "_run_hermes", lambda profile, qfile, timeout: "no json here")
    r = client.post("/api/new/questions", json={"goal": "g"})
    assert r.status_code == 200 and r.json() == {"questions": [], "context": [], "title": "G"}


def test_api_questions_validates_input(client):
    assert client.post("/api/new/questions", json={}).status_code == 400
    assert client.post("/api/new/questions", json={"goal": "g", "kind": "hobby"}).status_code == 400
    assert client.post("/api/new/questions", json={"goal": "g", "notes": ["../x.md"]}).status_code == 400
    assert client.post("/api/new/questions", json={"goal": "g", "notes": "a.md"}).status_code == 400


def test_api_new_passes_the_new_fields_and_refuses_a_bad_note(client, monkeypatch):
    calls = []
    monkeypatch.setattr(intake, "draft_plan", lambda *a, **kw: calls.append(kw) or {"ok": False, "proposal": None, "error": "stop"})
    r = client.post("/api/new", json={"path": PLAN, "goal": "g", "kind": "project", "notes": [],
                                      "answers": [{"q": "q", "a": "a"}, {"q": "", "a": "x"}]})
    assert r.status_code == 200
    import time
    for _ in range(100):
        if calls:
            break
        time.sleep(0.02)
    assert calls[0]["kind"] == "project" and calls[0]["answers"] == [{"q": "q", "a": "a"}]
    bad = client.post("/api/new", json={"path": "Projects/Other.md", "goal": "g", "notes": ["../secret.md"]})
    assert bad.status_code == 400
    assert client.post("/api/new", json={"path": "Projects/Other.md", "goal": "g", "kind": "hobby"}).status_code == 400


def _git_repo(d, when):
    d.mkdir(parents=True)
    subprocess.run(["git", "init", "-q", str(d)], check=True)
    (d / "f").write_text("x")
    subprocess.run(["git", "-C", str(d), "add", "-A"], check=True)
    env = {"GIT_AUTHOR_DATE": when, "GIT_COMMITTER_DATE": when, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t",
           "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t", "PATH": "/usr/bin:/bin"}
    subprocess.run(["git", "-C", str(d), "commit", "-q", "-m", "c"], check=True, env=env)


def test_repos_lists_git_repos_newest_first_and_caps_at_40(client, tmp_path, monkeypatch):
    root = tmp_path / "projects"
    _git_repo(root / "old", "2020-01-01T00:00:00")
    _git_repo(root / "new", "2026-11-01T00:00:00")
    (root / "plain").mkdir()
    (root / ".hidden").mkdir()
    (root / "empty").mkdir()
    subprocess.run(["git", "init", "-q", str(root / "empty")], check=True)     # no commits: skipped
    monkeypatch.setenv("PLANGRAPH_REPOS_ROOT", str(root))
    r = client.get("/api/new/repos")
    assert r.status_code == 200
    got = r.json()
    assert [x["name"] for x in got] == ["new", "old"]
    assert set(got[0]) == {"name", "path", "last_commit_age"} and got[0]["path"] == str(root / "new")
    assert "ago" in got[1]["last_commit_age"]
    assert len(intake.list_repos(limit=1, root=root)) == 1


def test_repos_is_empty_when_the_root_is_missing(client, tmp_path, monkeypatch):
    monkeypatch.setenv("PLANGRAPH_REPOS_ROOT", str(tmp_path / "nope"))
    assert client.get("/api/new/repos").json() == []


# ------------------------------------------------------------------------------------------- follow-up ---
def test_followup_round_asks_at_most_three_and_carries_the_answers():
    reply = json.dumps({"questions": [{"q": f"F{i}?", "suggestions": ["a"]} for i in range(6)]})
    run, calls = runner(reply)
    qs = intake.questions(GOAL, "project", runner=run, answers=[{"q": "When?", "a": "soon, maybe"}])
    assert [q["id"] for q in qs] == ["f1", "f2", "f3"]
    assert "follow-up" in calls[0]["text"] and "When? -> soon, maybe" in calls[0]["text"]


@pytest.mark.parametrize("reply", ['{"questions": []}', "[]", "all clear", ""])
def test_followup_with_nothing_unclear_is_an_empty_list(reply):
    assert intake.questions(GOAL, runner=runner(reply)[0], answers=[{"q": "q", "a": "a"}]) == []


def test_followup_may_be_a_single_question():
    one = json.dumps({"questions": [{"q": "Which weekend?", "suggestions": ["this", "next"]}]})
    assert len(intake.questions(GOAL, runner=runner(one)[0], answers=[{"q": "q", "a": "a"}])) == 1


def test_blank_answers_mean_a_first_round_not_a_followup():
    run, calls = runner(qjson(3))
    assert len(intake.questions(GOAL, runner=run, answers=[{"q": "q", "a": " "}])) == 3
    assert "follow-up" not in calls[0]["text"]


def test_api_questions_passes_answers_through(client, monkeypatch):
    seen = {}
    monkeypatch.setattr(intake, "questions_with_context", lambda *a, **kw: seen.update(args=a) or {"questions": [], "context": []})
    r = client.post("/api/new/questions", json={"goal": "g", "answers": [{"q": "q", "a": "a"}, {"q": "x", "a": ""}]})
    assert r.json() == {"questions": [], "context": [], "title": ""} and seen["args"][-3] == [{"q": "q", "a": "a"}]


# ---------------------------------------------------------------------- the gate depends on the kind ---
HUMAN_OPS = [
    {"op": "add", "parent": "root", "title": "Which day is the clean?", "fields": {
        "id": "day", "kind": "decision", "size": "S", "owner": "you", "option": ["Friday - tight", "Saturday - safer"]},
     "desc": "Which day does the final clean happen?"},
    {"op": "add", "parent": "root", "title": "Get the deposit back", "fields": {"id": "deposit"}},
    {"op": "add", "parent": "deposit", "title": "Book the final clean", "fields": {
        "id": "clean", "kind": "task", "size": "S", "owner": "you", "needs": ["day"], "accept": ["you: deposit refund received"]},
     "desc": "Phone the cleaner and book Friday."},
]


def _gate(env, kind, replies):
    run, calls = runner(*replies)
    d = intake.draft_plan("Projects/H.md", "get my deposit back", run, kind=kind, critic=False)
    return d, calls


def test_project_gate_does_not_repair_plain_you_accept_lines(env):
    d, calls = _gate(env, "project", [json.dumps(HUMAN_OPS)])
    assert d["ok"] and d["gate"]["repaired"] is False
    assert len(calls) == 1                                    # no repair round was asked for
    assert d["gate"]["findings"] == [] and "prose-accept" not in d["gate"]["check_counts"]
    assert d["problems"] == []


def test_research_gate_ignores_code_shaped_checks_too():
    assert not {"prose-accept", "ui-unseen", "repo-elsewhere", "spans-components"} & set(intake.gate_checks("research"))
    assert not {"prose-accept", "ui-unseen", "repo-elsewhere", "spans-components"} & set(intake.gate_checks("project"))
    assert {"too-big", "research-unused", "unknown-value"} <= set(intake.gate_checks("project"))


def test_software_gate_still_watches_every_code_check():
    assert intake.gate_checks("software") == intake.GATE_CHECKS == intake.gate_checks("")
    assert "prose-accept" in intake.gate_checks("software")


def test_a_software_draft_with_prose_accept_is_still_sent_back(env):
    prose = [dict(o) for o in HUMAN_OPS]
    prose[2] = {**prose[2], "fields": {**prose[2]["fields"], "accept": ["the refund arrives"]}}
    d, calls = _gate(env, "software", [json.dumps(prose), json.dumps(HUMAN_OPS)])
    # the draft loop itself (suggest._check) sends it back for the prose accept line, as before
    assert len(calls) == 2 and "prose-accept" in calls[1]["text"] and d["ok"]


def test_the_project_critic_is_told_a_you_line_is_a_valid_check(env, monkeypatch):
    from plangraph import critique
    prompts = []
    monkeypatch.setattr(critique, "build_prompt", lambda plan, path, kind="", in_memory=False: prompts.append(kind) or "p")
    monkeypatch.setattr(critique, "_ask", lambda *a, **kw: ("[]", ""))
    from plangraph import registry
    monkeypatch.setattr(registry, "load_profile", lambda name: object())
    run, _ = runner(json.dumps(HUMAN_OPS))
    intake.draft_plan("Projects/H.md", "get my deposit back", run, kind="project")
    assert prompts == ["project"]
    from plangraph import model
    plan = model.load_plan(env, "Projects/H.md")
    monkeypatch.undo()
    assert "not a defect" in critique.build_prompt(plan, "Projects/H.md", "project")
    assert "not a defect" not in critique.build_prompt(plan, "Projects/H.md", "software")


# ------------------------------------------------------------- profiles, timeout, stub, proving command ---
def test_every_intake_call_uses_reviewer_and_the_short_timeout(env):
    seen = []

    def run(profile, qfile, timeout):
        seen.append((profile, timeout))
        return qjson(3) if "IDEAS" in qfile.read_text() else json.dumps(OPS)

    intake.questions(GOAL, runner=run)
    intake.draft_plan(PLAN, GOAL, run, critic=False)
    assert seen and all(p == "reviewer" and t == intake.INTAKE_TIMEOUT == 900 for p, t in seen)


def test_the_planner_picker_names_the_slower_local_profile(env):
    run, calls = runner(qjson(3))
    intake.questions(GOAL, runner=run, profile="planner")
    assert calls[0]["profile"] == "planner"
    assert intake._bad_profile("planner") == "" and intake._bad_profile("") == ""
    assert "must be one of" in intake._bad_profile("critic-bot")


def test_api_rejects_a_profile_outside_the_picker(client):
    assert client.post("/api/new/questions", json={"goal": "g", "planner": "critic-bot"}).status_code == 400
    assert client.post("/api/new", json={"path": "P/X.md", "goal": "g", "planner": "gpt"}).status_code == 400


def test_a_failed_draft_removes_its_empty_stub_so_retry_works(env):
    run, _ = runner("I have only questions for you.")
    d = intake.draft_plan(PLAN, GOAL, run, critic=False)
    assert not d["ok"] and d["stub_removed"] is True
    assert not (env / PLAN).exists() and not (env / PLAN).parent.exists()
    run2, _ = runner(json.dumps(OPS))
    assert intake.draft_plan(PLAN, GOAL, run2, critic=False)["ok"]               # same name, no "already exists"


def test_a_planner_that_cannot_be_asked_also_leaves_no_stub(env):
    from plangraph import suggest

    def down(profile, qfile, timeout):
        raise suggest.PlannerError("The planner 'reviewer' did not answer within 240 s.")

    d = intake.draft_plan(PLAN, GOAL, down, critic=False)
    assert "240 s" in d["error"] and d["stub_removed"] and not (env / PLAN).exists()


def test_a_crash_inside_the_draft_removes_the_stub_and_still_raises(env, monkeypatch):
    monkeypatch.setattr(intake, "build_prompt", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom")))
    with pytest.raises(RuntimeError):
        intake.draft_plan(PLAN, GOAL, runner("[]")[0])
    assert not (env / PLAN).exists()


def test_the_stub_is_kept_when_it_already_holds_a_draft(env):
    run, _ = runner(json.dumps(OPS))
    d = intake.draft_plan(PLAN, GOAL, run, critic=False)
    assert d["ok"] and intake.remove_stub(PLAN) is False and (env / PLAN).exists()


def test_title_and_body_inside_fields_are_lifted_to_the_op(env):
    # what the live model did: {"op": "add", "parent": ..., "fields": {"id", "title", "body", ...}} with no top-level title
    odd = [{"op": "add", "parent": "root", "fields": {"id": "d1", "title": "Keep the subnet?", "kind": "decision", "size": "S",
                                                      "owner": "you", "body": "Which subnet?", "option": ["keep - simple", "new - clean"]}},
           {"op": "add", "parent": "root", "fields": {"id": "net", "title": "Network"}},
           {"op": "add", "parent": "net", "fields": {"id": "router", "title": "Plug in the router", "kind": "task", "size": "S",
                                                     "needs": ["d1"], "accept": ["you: every device has internet"]}}]
    fixed = intake.normalize_ops(odd)
    assert fixed[0]["title"] == "Keep the subnet?" and fixed[0]["desc"] == "Which subnet?" and "title" not in fixed[0]["fields"]
    d = intake.draft_plan(PLAN, GOAL, runner(json.dumps(odd))[0], critic=False)
    assert d["ok"], d["error"]
    assert intake.normalize_ops(None) == [] and intake.normalize_ops([{"op": "set"}]) == [{"op": "set"}]


def _repo(tmp_path, files):
    r = tmp_path / "repo"
    r.mkdir()
    for name, text in files.items():
        (r / name).parent.mkdir(parents=True, exist_ok=True)
        (r / name).write_text(text)
    return r


def test_a_unittest_repo_is_told_so(env, tmp_path):
    r = _repo(tmp_path, {"tests/test_beat.py": "import unittest\nclass T(unittest.TestCase):\n    pass\n", "README.md": "# pulse\n"})
    run, calls = runner(json.dumps(OPS))
    intake.draft_plan(PLAN, GOAL, run, repo=str(r), critic=False)
    text = calls[0]["text"]
    assert "HOW THIS REPO PROVES CODE" in text and "unittest, NOT pytest" in text


def test_the_repos_own_test_line_beats_guessing(env, tmp_path):
    r = _repo(tmp_path, {"AGENTS.md": "Run `python -m unittest discover` before you commit.\n", "tests/test_x.py": "import pytest\n"})
    plan = service.create_plan(PLAN, "t", goal="g", repo=str(r)) and __import__("plangraph.model", fromlist=["x"]).load_plan(env, PLAN)
    cmds = intake.proving_commands(plan, str(r))
    assert any("AGENTS.md" in c and "unittest discover" in c for c in cmds)


def test_pytest_and_npm_repos_are_detected_and_no_repo_adds_nothing(env, tmp_path):
    from plangraph import model
    service.create_plan(PLAN, "t", goal="g")
    plan = model.load_plan(env, PLAN)
    assert intake.proving_commands(plan, None) == []
    py = _repo(tmp_path, {"tests/test_a.py": "import pytest\n"})
    assert any("tests use pytest" in c for c in intake.proving_commands(plan, str(py)))
    js = tmp_path / "js"
    js.mkdir()
    (js / "package.json").write_text('{"scripts": {"test": "node --test"}}')
    assert any("npm test" in c for c in intake.proving_commands(plan, str(js)))


def test_the_owners_plan_name_is_the_plan_title(env):
    run, _ = runner(json.dumps(OPS))
    intake.draft_plan(PLAN, GOAL, run, critic=False, title="Move the home network")
    assert (env / PLAN).read_text().split("---")[2].lstrip().startswith("# Move the home network")


def test_a_project_first_step_may_wait_on_nothing_but_a_software_task_may_not(env):
    first = [{"op": "add", "parent": "root", "title": "Phase", "fields": {"id": "ph"}},
             {"op": "add", "parent": "ph", "title": "Write down the router settings", "fields": {
                 "id": "note", "kind": "task", "size": "S", "owner": "you", "accept": ["you: a note with the settings exists"]}}]
    run, calls = runner(json.dumps(first))
    d = intake.draft_plan("Projects/First.md", GOAL, run, kind="project", critic=False)
    assert d["ok"] and len(calls) == 1, d["error"]                   # no repair round for a missing needs::
    run2, calls2 = runner(json.dumps(first))
    d2 = intake.draft_plan("Projects/Second.md", GOAL, run2, kind="software", critic=False)
    assert len(calls2) == 2 and "empty needs" in calls2[1]["text"]    # software still insists
