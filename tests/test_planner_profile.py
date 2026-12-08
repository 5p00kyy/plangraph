"""Drafts from the planner profile: the `hermes` CLI is never run here. The runner is faked, the profile is a
folder in a temp Hermes home, and the plan is a copy of the demo fixture."""
import json
import shutil
import subprocess
from pathlib import Path

import pytest

FIX = Path(__file__).parent / "fixtures" / "vault"
P = "Projects/Demo/Plan.md"

ORIG = {}
GOOD = [{"op": "add", "parent": "build", "title": "Docs page", "reason": "the demo needs docs",
         "fields": {"id": "docs-page", "kind": "task", "size": "S", "needs": ["api"], "code": ["docs/page.md"],
                    "new": ["docs/page.md"],
                    "accept": ["file: docs/page.md"]}, "desc": "Write docs/page.md."}]


class Fake:
    """A runner: replies in order, remembers every prompt it was handed."""

    def __init__(self, *replies):
        self.replies, self.prompts, self.profiles = list(replies), [], []

    def __call__(self, profile, query_file, timeout):
        self.profiles.append(profile)
        self.prompts.append(Path(query_file).read_text())
        r = self.replies.pop(0)
        if isinstance(r, Exception):
            raise r
        return r if isinstance(r, str) else json.dumps(r)


@pytest.fixture()
def env(tmp_path, monkeypatch):
    home = tmp_path / "hermes"
    (home / "profiles" / "planner").mkdir(parents=True)
    (home / "profiles" / "planner" / "config.yaml").write_text("model: {default: big-model, provider: cloud}\n")
    (home / "profiles" / "other").mkdir(parents=True)
    (home / "profiles" / "other" / "config.yaml").write_text("model: {default: big-model, provider: cloud}\n")
    v = tmp_path / "vault"
    shutil.copytree(FIX, v)
    from plangraph import overlays, registry, service, suggest
    monkeypatch.setattr(registry, "HERMES", home)
    monkeypatch.setattr(overlays, "HERMES", home)
    monkeypatch.setattr(service, "VAULT", v)
    ORIG["run_hermes"] = suggest._run_hermes
    # the real runner must never be reached from a test
    monkeypatch.setattr(suggest, "_run_hermes", lambda *a, **k: pytest.fail("the real hermes runner was called"))
    real_run = subprocess.run

    def guarded(cmd, *a, **k):
        if cmd and cmd[0] == "hermes":
            pytest.fail("the hermes command was run")
        return real_run(cmd, *a, **k)
    monkeypatch.setattr(subprocess, "run", guarded)
    return v


def _unchanged(v, before):
    assert (v / P).read_text() == before


def test_good_draft_returns_ops_diff_and_writes_nothing(env):
    from plangraph import suggest
    before = (env / P).read_text()
    fake = Fake(GOOD)
    d = suggest.draft(P, "add docs", runner=fake)
    assert d["ok"] and d["ops"] == GOOD and d["problems"] == [] and d["attempts"] == 1
    assert "+### Docs page" in d["diff"] and d["raw"] == json.dumps(GOOD)
    assert fake.profiles == ["planner"]
    _unchanged(env, before)
    assert not list(env.rglob(".pg-*.tmp"))


def test_prompt_has_plan_schema_rules_and_repo_files(env, tmp_path):
    from plangraph import suggest
    repo = tmp_path / "repo"
    (repo / "src").mkdir(parents=True)
    (repo / "src" / "api.py").write_text('"""The HTTP api."""\ndef serve():\n    pass\n')
    (repo / "README.md").write_text("# Demo\n")
    for args in (["init", "-q"], ["add", "-A"], ["-c", "user.email=a@b", "-c", "user.name=t", "commit", "-qm", "x"]):
        subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)
    plan = (env / P)
    plan.write_text(plan.read_text().replace("project: Demo", f"project: Demo\nrepo: {repo}"))
    fake = Fake(GOOD)
    suggest.draft(P, "add the api docs", runner=fake)
    p = fake.prompts[0]
    assert "# Demo plan" in p and "### API" in p                       # the plan
    assert "src/api.py" in p and "README.md" in p                      # git ls-files
    assert "src/api.py: The HTTP api.; defines serve" in p             # one-line note for a likely file
    assert "OPS (JSON objects" in p and "Never set `status`" in p      # schema and rules
    assert "REQUEST:\nadd the api docs" in p


def test_plan_planner_meta_names_the_profile(env):
    from plangraph import suggest
    f = env / P
    f.write_text(f.read_text().replace("project: Demo", "project: Demo\nplanner: other"))
    fake = Fake(GOOD)
    assert suggest.draft(P, "x", runner=fake)["profile"] == "other"
    assert fake.profiles == ["other"]


def test_missing_profile_is_plain_words_and_runs_nothing(env):
    from plangraph import suggest
    f = env / P
    f.write_text(f.read_text().replace("project: Demo", "project: Demo\nplanner: nobody"))
    fake = Fake(GOOD)
    d = suggest.draft(P, "x", runner=fake)
    assert not d["ok"] and fake.prompts == []
    assert "'nobody'" in d["error"] and "plangraph hermes setup" in d["error"]


def test_hermes_not_installed_says_so(env, monkeypatch):
    from plangraph import registry, suggest
    def gone(profile, qf, t):
        raise registry.HermesMissing()
    d = suggest.draft(P, "x", runner=gone)
    assert not d["ok"] and "Hermes Agent" in d["error"]


def test_prose_around_and_fences_are_tolerated(env):
    from plangraph import suggest
    raw = "Sure! Here you go:\n```json\n" + json.dumps(GOOD) + "\n```\nHope that helps."
    d = suggest.draft(P, "x", runner=Fake(raw))
    assert d["ok"] and d["ops"] == GOOD and d["attempts"] == 1


def test_unparseable_then_repaired(env):
    from plangraph import suggest
    fake = Fake("I think you should add a docs page.", GOOD)
    d = suggest.draft(P, "x", runner=fake)
    assert d["ok"] and d["attempts"] == 2 and d["problems"] == []
    assert "IT HAS THESE PROBLEMS" in fake.prompts[1] and "could not read" in fake.prompts[1]
    assert "I think you should add" in fake.prompts[1]           # its own answer goes back


def test_apply_error_fed_back_once_then_gives_up_with_problems(env):
    from plangraph import suggest
    bad = [{"op": "add", "parent": "no-such-node", "title": "X", "fields": {"id": "x", "needs": ["api"]}}]
    fake = Fake(bad, bad)
    d = suggest.draft(P, "x", runner=fake)
    assert len(fake.prompts) == 2 and d["attempts"] == 2          # exactly one repair round
    assert not d["ok"] and d["problems"] and "no-such-node" in d["problems"][0]
    assert "no-such-node" in fake.prompts[1] and d["raw"]


def test_status_edits_are_rejected(env):
    from plangraph import suggest
    for op in ({"op": "status", "node": "api", "value": "done"},
               {"op": "set", "node": "api", "field": "status", "value": "done"},
               {"op": "remove", "node": "ui"},
               {"op": "rename", "node": "ui", "title": "Y"}):
        d = suggest.draft(P, "x", runner=Fake([op], [op]))
        assert not d["ok"] and d["ops"] == [op]
        assert any("drafts never" in p or "may not use" in p for p in d["problems"]), op


def test_new_task_with_status_field_rejected(env):
    from plangraph import suggest
    op = json.loads(json.dumps(GOOD))
    op[0]["fields"]["status"] = "done"
    d = suggest.draft(P, "x", runner=Fake(op, op))
    assert any("status::" in p for p in d["problems"])


def test_edits_to_done_nodes_rejected(env):
    from plangraph import suggest
    for op in ({"op": "desc", "node": "design", "text": "changed"},
               {"op": "set", "node": "design", "field": "size", "value": "S"},
               {"op": "link", "from": "design", "to": "api"},
               {"op": "add", "parent": "design", "title": "T", "fields": {"id": "t", "needs": ["api"]}}):
        d = suggest.draft(P, "x", runner=Fake([op], [op]))
        assert not d["ok"], op
        assert any("'design', which is already done" in p for p in d["problems"]), (op, d["problems"])


def test_file_overlap_with_open_task_is_screened_and_repaired(env):
    from plangraph import suggest
    clash = json.loads(json.dumps(GOOD))
    clash[0]["fields"]["code"] = ["src/api.py"]               # the open API task owns it; docs-page does not need ui/shared
    clash[0]["fields"]["needs"] = ["design"]
    fake = Fake(clash, GOOD)
    d = suggest.draft(P, "x", runner=fake)
    assert d["ok"] and d["attempts"] == 2 and d["ops"] == GOOD
    assert "both edit src/api.py" in fake.prompts[1] and "'api'" in fake.prompts[1]


def test_overlap_left_after_repair_is_reported_not_hidden(env):
    from plangraph import suggest
    clash = json.loads(json.dumps(GOOD))
    clash[0]["fields"].update(code=["src/api.py"], needs=["design"])
    d = suggest.draft(P, "x", runner=Fake(clash, clash))
    assert d["ok"] and any("both edit src/api.py" in p for p in d["problems"])


def test_needs_the_other_task_is_not_an_overlap(env):
    from plangraph import suggest
    ok = json.loads(json.dumps(GOOD))
    ok[0]["fields"].update(code=["src/api.py"], needs=["api", "shared-model"])
    d = suggest.draft(P, "x", runner=Fake(ok))
    assert d["ok"] and d["problems"] == []


def test_empty_needs_is_flagged(env):
    from plangraph import suggest
    nn = json.loads(json.dumps(GOOD))
    del nn[0]["fields"]["needs"]
    nn[0]["parent"] = "root"
    fake = Fake(nn, GOOD)
    d = suggest.draft(P, "x", runner=fake)
    assert "empty needs::" in fake.prompts[1] and "'docs-page'" in fake.prompts[1]
    assert d["ok"] and d["ops"] == GOOD


def test_empty_list_means_nothing_to_add(env):
    from plangraph import suggest
    d = suggest.draft(P, "x", runner=Fake("[]"))
    assert d["ok"] and d["ops"] == [] and d["problems"] == [] and d["diff"] == ""


def test_planner_failure_is_an_error_not_a_crash(env):
    from plangraph import suggest
    d = suggest.draft(P, "x", runner=Fake(suggest.PlannerError("The planner 'planner' did not answer within 5 s.")))
    assert not d["ok"] and "did not answer" in d["error"]


def test_suggest_split_keeps_the_public_shape(env):
    from plangraph import suggest
    split = [{"op": "split", "node": "api", "reason": "two halves", "children": [
        {"title": "Routes", "fields": {"id": "routes", "size": "S", "code": ["src/routes.py"], "accept": ["run: pytest -q tests/test_routes.py"]}, "desc": "d"},
        {"title": "Errors", "fields": {"id": "errors", "size": "S", "needs": ["routes"], "code": ["src/errors.py"], "accept": ["run: pytest -q tests/test_err.py"]}, "desc": "d"}]}]
    r = suggest.suggest_split(P, "api", runner=Fake(split))
    assert r["ok"] and r["verdict"] == "split" and r["reason"] == "two halves"
    assert [c["title"] for c in r["children"]] == ["Routes", "Errors"] and r["ops"] == split
    assert r["preview"]["diff"] and r["model"] == "planner"
    with pytest.raises(KeyError):
        suggest.suggest_split(P, "nope", runner=Fake())
    bad = suggest.suggest_split(P, "api", runner=Fake("no", "still no"))
    assert not bad["ok"] and bad["error"] and bad["raw"] == "still no"


def test_suggest_place_writes_nothing(env):
    from plangraph import suggest
    before = (env / P).read_text()
    fake = Fake(GOOD)
    d = suggest.suggest_place(P, "we need a docs page", runner=fake)
    assert d["ok"] and "IDEA:\nwe need a docs page" in fake.prompts[0]
    _unchanged(env, before)


def test_real_runner_command_line(env, monkeypatch):
    """The one place the command is built: `hermes -p <profile> chat --query-file <file>`, stdin closed."""
    from plangraph import suggest
    seen = {}

    class R:
        returncode, stdout, stderr = 0, "[]", ""

    def fake_run(cmd, **kw):
        seen["cmd"], seen["kw"] = cmd, kw
        seen["text"] = Path(cmd[-1]).read_text()
        return R()
    import plangraph.suggest as s
    monkeypatch.setattr(s.subprocess, "run", fake_run)   # replaces the guard for this test; nothing real runs
    monkeypatch.setattr(s.registry, "require_hermes", lambda: None)
    monkeypatch.setattr(s, "_run_hermes", ORIG["run_hermes"])
    out = suggest._ask("planner", "hello", None)
    assert out == "[]" and seen["cmd"][:7] == ["hermes", "-p", "planner", "chat", "--oneshot", "-Q", "-t"]
    assert seen["cmd"][7] == s.NO_TOOLS and "--max-turns" in seen["cmd"]
    assert seen["text"] == "hello" and seen["kw"]["stdin"] == subprocess.DEVNULL and seen["kw"]["timeout"] > 0


def test_think_and_fence_wrapped_answer_drafts_on_the_first_attempt(env):
    from plangraph import suggest
    raw = "<think>plan [1] then [{\"op\": \"nope\"}]</think>\nSure:\n```json\n" + json.dumps(GOOD) + "\n```\nDone."
    d = suggest.draft(P, "add docs", runner=Fake(raw))
    assert d["ok"] and d["ops"] == GOOD and d["attempts"] == 1


def test_unreadable_answer_is_quoted_and_fed_back_for_the_repair_round(env):
    from plangraph import suggest
    fake = Fake("I would add a docs page after the api task.", GOOD)
    d = suggest.draft(P, "add docs", runner=fake)
    assert d["ok"] and d["attempts"] == 2
    assert "begins: 'I would add a docs page" in fake.prompts[1]   # the parse error, with the answer start, went back
    d = suggest.draft(P, "add docs", runner=Fake("still only prose here", "more prose, no list"))
    assert not d["ok"] and "still only prose here" in d["error"] or "more prose, no list" in d["error"]
