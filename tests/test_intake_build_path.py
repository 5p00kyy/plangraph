"""The build path of a fresh install: intake is one reply (no tools, bounded turns), writes the repo's `test:`
line, and `plangraph check` / the doctor warn when a plan with code tasks has none."""
import json
import subprocess

import pytest

from plangraph import analysis, intake, journal, registry, service, suggest
from plangraph.model import load_plan

PLAN = "Drafts/Hello.md"
OPS = [
    {"op": "add", "parent": "root", "title": "Greeting wording?", "fields": {
        "id": "wording", "kind": "decision", "size": "S", "owner": "you",
        "option": ["bye <name> - short", "goodbye, <name> - friendly"]}, "desc": "Which wording?"},
    {"op": "add", "parent": "root", "title": "Greetings", "fields": {"id": "greet"}},
    {"op": "add", "parent": "greet", "title": "Add farewell", "fields": {
        "id": "farewell", "kind": "task", "size": "S", "needs": ["wording"], "code": ["hello.py", "tests/test_hello.py"],
        "accept": ["run: python3 -m unittest discover -s tests"]}, "desc": "farewell(name) returns 'bye <name>'."},
]


@pytest.fixture()
def env(tmp_path, monkeypatch):
    monkeypatch.setattr(service, "VAULT", tmp_path / "vault")
    (tmp_path / "vault").mkdir()
    monkeypatch.setenv("PLANGRAPH_JOURNAL_DIR", str(tmp_path / "journal"))
    monkeypatch.setattr(intake, "_exists", lambda name: name == "reviewer")
    journal.last_error = None
    return tmp_path


def _repo(tmp_path, kind):
    r = tmp_path / f"repo-{kind}"
    (r / "tests").mkdir(parents=True)
    (r / "hello.py").write_text("def hello():\n    return 'hi'\n")
    if kind == "unittest":
        (r / "tests" / "test_hello.py").write_text("import unittest\n\n\nclass T(unittest.TestCase):\n    pass\n")
    elif kind == "pytest":
        (r / "tests" / "test_hello.py").write_text("import pytest\n\n\ndef test_a():\n    assert True\n")
    subprocess.run(["git", "init", "-q", str(r)], check=True)
    return r


@pytest.mark.parametrize("kind,want", [("unittest", "python3 -m unittest discover -s tests"),
                                       ("pytest", "python3 -m pytest -q"), ("none", "")])
def test_intake_writes_the_repos_test_command(env, kind, want):
    repo = _repo(env, kind)
    assert intake.test_command(str(repo)) == want
    d = intake.draft_plan(PLAN, "add a farewell function", lambda p, q, t: json.dumps(OPS), repo=str(repo), kind="software",
                          critic=False)
    assert d["proposal"] is not None, d["error"] or d["problems"]
    plan = load_plan(service.VAULT, PLAN)
    assert str(plan.meta.get("test") or "") == want


def test_node_repo_uses_npm_test(env):
    r = env / "node"
    r.mkdir()
    (r / "package.json").write_text(json.dumps({"scripts": {"test": "node --test"}}))
    assert intake.test_command(str(r)) == "npm test"


def test_intake_prompt_says_no_tools_and_the_survey_is_done(env):
    prompt = intake.build_prompt(load_plan_stub(env), "a goal")
    assert prompt.count(suggest.NO_TOOLS_LINE) >= 2 and "do not explore" in prompt
    assert prompt.rstrip().endswith(suggest.NO_TOOLS_LINE)
    assert "task that adds tests to an existing test file lists that test file in `code`" in intake.instruction("software")


def load_plan_stub(env):
    service.create_plan(PLAN, "Hello", goal="a goal")
    return load_plan(service.VAULT, PLAN)


def test_the_real_intake_call_is_bounded_and_has_no_tools(env, monkeypatch):
    seen = {}

    def fake_run(cmd, **kw):
        seen["cmd"], seen["timeout"] = cmd, kw.get("timeout")
        return subprocess.CompletedProcess(cmd, 0, stdout="[]", stderr="")
    monkeypatch.setattr(suggest.subprocess, "run", fake_run)
    monkeypatch.setattr(registry, "require_hermes", lambda: None)
    monkeypatch.setattr(registry, "load_profile", lambda n: object())
    q = env / "q.md"
    q.write_text("x")
    suggest._run_hermes("planner", q, 77)
    cmd = seen["cmd"]
    assert cmd[cmd.index("--max-turns") + 1] == str(suggest.MAX_TURNS) and int(suggest.MAX_TURNS) <= 5
    assert cmd[cmd.index("-t") + 1] == suggest.NO_TOOLS and seen["timeout"] == 77


def test_a_silent_planner_fails_with_a_plain_message(env, monkeypatch):
    def slow(cmd, **kw):
        raise subprocess.TimeoutExpired(cmd, kw["timeout"])
    monkeypatch.setattr(suggest.subprocess, "run", slow)
    monkeypatch.setattr(registry, "require_hermes", lambda: None)
    monkeypatch.setattr(registry, "load_profile", lambda n: object())
    q = env / "q.md"
    q.write_text("x")
    with pytest.raises(suggest.PlannerError) as e:
        suggest._run_hermes("planner", q, 120)
    assert "did not answer within 120 s" in str(e.value) and "by hand" in str(e.value)


def _plan_text(test=""):
    return (f"---\ntype: plan\nrepo: {{repo}}\n{test}---\n# P\n\n## Ship\nid:: ship\nkind:: task\ncode:: hello.py\n"
            "accept:: run: true\n")


def test_check_warns_when_code_tasks_have_no_test_line(env):
    repo = _repo(env, "unittest")
    (service.VAULT / "A.md").write_text(_plan_text().replace("{repo}", str(repo)))
    out = analysis.analyse(load_plan(service.VAULT, "A.md"))
    codes = [c["code"] for c in out.checks]
    assert "no-test-line" in codes
    msg = next(c["msg"] for c in out.checks if c["code"] == "no-test-line")
    assert "tamper_undeclared_edit" in msg and "test:" in msg
    (service.VAULT / "B.md").write_text(_plan_text("test: python3 -m unittest discover -s tests\n").replace("{repo}", str(repo)))
    assert "no-test-line" not in [c["code"] for c in analysis.analyse(load_plan(service.VAULT, "B.md")).checks]
    (service.VAULT / "C.md").write_text(_plan_text("example: true\n").replace("{repo}", str(repo)))
    assert "no-test-line" not in [c["code"] for c in analysis.analyse(load_plan(service.VAULT, "C.md")).checks]


# ---- the two stages: a bounded survey, then a draft with no tools ----------------------------------------------
def _draft(env, repo, survey_runner, kind="software"):
    seen = []

    def draft_runner(p, q, t):
        seen.append(q.read_text(encoding="utf-8"))
        return json.dumps(OPS)
    d = intake.draft_plan(PLAN, "add a farewell function", draft_runner, repo=str(repo), kind=kind, critic=False,
                          survey_runner=survey_runner)
    return d, seen


def test_survey_notes_reach_the_draft_prompt_and_the_draft_has_no_tools(env):
    repo = _repo(env, "unittest")
    calls = []

    def sv(p, q, t):
        calls.append((p, q.read_text(encoding="utf-8"), t))
        return "hello.py defines hello()\nTEST COMMAND: python3 -m unittest discover -s tests\nUNKNOWN: which wording?"
    d, seen = _draft(env, repo, sv)
    assert d["ok"] and d["survey"]["ok"] and d["survey"]["ran"]
    assert "hello.py defines hello()" in seen[0] and "SURVEY NOTES" in seen[0]
    assert "decision" in seen[0] and "vertical slices" in seen[0]          # the method's shape rules
    p, q, t = calls[0]
    assert "Do NOT read plangraph's own source" in q and str(repo) in q and "Read only" in q
    assert t == int(intake._settings.get("limits.intake_survey_timeout"))


def test_a_failed_survey_drafts_from_the_goal_alone_and_says_so(env):
    repo = _repo(env, "unittest")

    def sv(p, q, t):
        raise suggest.PlannerError("The planner 'planner' did not answer within 180 s.")
    d, seen = _draft(env, repo, sv)
    assert d["ok"] and d["survey"]["ok"] is False and "did not answer" in d["survey"]["error"]
    assert "SURVEY NOTES" not in seen[0]


def test_a_survey_that_changed_the_repo_is_not_trusted(env):
    repo = _repo(env, "unittest")

    def sv(p, q, t):
        (repo / "stray.txt").write_text("x")
        return "notes"
    d, seen = _draft(env, repo, sv)
    assert d["ok"] and d["survey"]["ok"] is False and "changed files" in d["survey"]["error"]
    assert "SURVEY NOTES" not in seen[0]


def test_the_survey_call_is_tool_limited_but_bounded(env, monkeypatch):
    seen = {}

    def fake_run(cmd, **kw):
        seen["cmd"], seen["cwd"], seen["timeout"] = cmd, kw.get("cwd"), kw.get("timeout")
        return subprocess.CompletedProcess(cmd, 0, stdout="notes", stderr="")
    monkeypatch.setattr(suggest.subprocess, "run", fake_run)
    monkeypatch.setattr(registry, "require_hermes", lambda: None)
    monkeypatch.setattr(registry, "load_profile", lambda n: object())
    q = env / "q.md"
    q.write_text("x")
    suggest._run_survey("planner", q, 90, cwd=str(env))
    c = seen["cmd"]
    assert c[c.index("-t") + 1] == suggest.SURVEY_TOOLS and "terminal" not in suggest.SURVEY_TOOLS
    assert 8 <= int(c[c.index("--max-turns") + 1]) <= 12 and seen["cwd"] == str(env) and seen["timeout"] == 90


def test_a_draft_with_a_warning_gets_one_repair_call_and_the_better_result_wins(env):
    repo = _repo(env, "unittest")
    bad = [dict(o) for o in OPS]
    bad[2] = {**OPS[2], "fields": {**OPS[2]["fields"], "accept": []}}       # a task with no accept line
    replies = iter([json.dumps(bad), json.dumps(OPS)])
    seen = []

    def run(p, q, t):
        seen.append(q.read_text(encoding="utf-8"))
        return next(replies)
    d = intake.draft_plan(PLAN, "add a farewell function", run, repo=str(repo), kind="software", critic=False)
    assert d["ok"] and d["attempts"] == 2 and len(seen) == 2 and "accept" in seen[1].lower()
    assert not d["problems"]
