"""Settings > Plans and Roles are written into every NEW plan's frontmatter (and only new ones)."""
import json
import subprocess

import pytest

from plangraph import cli, intake, model, service, settings


@pytest.fixture()
def env(tmp_path, monkeypatch):
    v = tmp_path / "vault"
    v.mkdir()
    monkeypatch.setattr(service, "VAULT", v)
    monkeypatch.setenv("PLANGRAPH_JOURNAL_DIR", str(tmp_path / "journal"))
    monkeypatch.setenv("PLANGRAPH_CONFIG", str(tmp_path / "config.yaml"))
    r = tmp_path / "repo"
    r.mkdir()
    for a in (("init", "-q", "-b", "main"), ("-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "--allow-empty", "-m", "x")):
        subprocess.run(["git", "-C", str(r), *a], check=True)
    return type("E", (), {"vault": v, "repo": r})()


OPS = [{"op": "add", "parent": "root", "title": "Shape?", "fields": {"id": "shape", "kind": "decision", "size": "S", "owner": "you",
                                                                     "option": ["one page - small", "two pages - more"]}, "desc": "Which?"},
       {"op": "add", "parent": "root", "title": "Do it", "fields": {"id": "do-it", "kind": "task", "size": "S", "needs": ["shape"],
                                                                     "code": ["a.py"], "accept": ["run: true"]}}]


def meta(env, rel):
    return model.load_plan(env.vault, rel).meta


def test_defaults_reach_a_plan_made_by_intake(env):
    d = intake.draft_plan("P/I.md", "build a thing", lambda *a: json.dumps(OPS), repo=str(env.repo), critic=False)
    assert d["ok"], (d["error"], d["problems"])
    m = meta(env, "P/I.md")
    assert (m["autonomy"], m["flow"], m["board"]) == ("auto", "lane", "default")
    assert (m["assignee"], m["reviewer"], m["parallel"], m["max_rounds"], m.get("ci_check")) == ("builder", "reviewer", "1", "2", None)
    assert m["workspace"] == "worktrees:main" and m["commit_on_accept"] == "true" and m["autosend"] == "false"


def test_project_checks_are_off_by_default_and_written_only_when_asked(env):
    assert "ci_check" not in settings.plan_defaults(str(env.repo))
    settings.save({"plans.ci_check": "auto"})
    assert settings.plan_defaults(str(env.repo))["ci_check"] == "auto"


def test_defaults_reach_a_plan_made_by_plangraph_new(env, monkeypatch, capsys):
    monkeypatch.setattr(intake, "_exists", lambda n: True)
    monkeypatch.setattr("plangraph.suggest._run_hermes", lambda p, f, t: json.dumps(OPS))
    assert cli.main(["new", "P/N.md", "--goal", "build a thing", "--repo", str(env.repo)]) == 0
    m = meta(env, "P/N.md")
    assert m["autonomy"] == "auto" and m["flow"] == "lane" and m["workspace"] == "worktrees:main"


def test_changed_settings_flow_into_new_plans_only(env):
    service.create_plan("P/Old.md", "Old")
    settings.save({"plans.autonomy": "shadow", "plans.flow": "old", "plans.parallel": 3, "roles.reviewer": "rev2",
                   "roles.reviewer_light": "lite", "plans.board": "b1"})
    service.create_plan("P/New.md", "New", repo=str(env.repo))
    n, o = meta(env, "P/New.md"), meta(env, "P/Old.md")
    assert (n["autonomy"], n["flow"], n["parallel"], n["reviewer"], n["reviewer_light"], n["board"]) == ("shadow", "old", "3", "rev2", "lite", "b1")
    assert o["autonomy"] == "auto" and o["reviewer"] == "reviewer"      # written before; never rewritten


def test_no_repo_means_no_worktree_workspace(env):
    service.create_plan("P/R.md", "Research")
    assert "workspace" not in meta(env, "P/R.md") and "commit_on_accept" not in meta(env, "P/R.md")


def test_the_example_plan_is_not_given_defaults(env):
    """first-plan.md is a tutorial copied in whole: no repo, nothing to build, so it stays as written."""
    text = (settings.Path(settings.__file__).parent / "examples" / "first-plan.md").read_text()
    assert "autonomy" not in text.split("---")[1]


def test_a_new_lane_plan_dispatches_into_a_git_worktree_not_scratch(env, monkeypatch, tmp_path):
    """The stranger's run: Settings' defaults make the plan lane + worktrees, so each task gets its own worktree."""
    from plangraph import dispatch, overlays, registry
    home = tmp_path / "hermes"
    for prof in ("builder", "reviewer"):
        (home / "profiles" / prof).mkdir(parents=True)
        (home / "profiles" / prof / "config.yaml").write_text("model: {default: m, provider: lan}\n")
    (home / "config.yaml").write_text("model: {default: m, provider: lan}\n")
    monkeypatch.setattr(registry, "HERMES", home)
    monkeypatch.setattr(overlays, "HERMES", home)
    monkeypatch.setenv("GIT_AUTHOR_NAME", "t"); monkeypatch.setenv("GIT_AUTHOR_EMAIL", "t@t")
    monkeypatch.setenv("GIT_COMMITTER_NAME", "t"); monkeypatch.setenv("GIT_COMMITTER_EMAIL", "t@t")
    calls = []

    def fake(*args, timeout=60, input=None):
        calls.append(list(args))
        return type("R", (), {"returncode": 0, "stdout": json.dumps({"id": f"t_{len(calls):08x}"}), "stderr": ""})()

    monkeypatch.setattr(dispatch, "_hermes", fake)
    service.create_plan("P/W.md", "W", repo=str(env.repo))
    service.apply("P/W.md", [{"op": "add", "parent": "root", "title": "Mine",
                              "fields": {"id": "mine", "kind": "task", "size": "S", "code": ["a.py"], "accept": ["run: true"]}}])
    r = dispatch.dispatch("P/W.md", "default", "builder", dry_run=False, hold=True)
    assert not r["errors"] and len(r["created"]) == 1
    args = calls[0]
    ws = args[args.index("--workspace") + 1]
    assert ws.startswith("dir:") and ws != "scratch" and "/.plangraph-worktrees/" in ws
    wt = model.load_plan(env.vault, "P/W.md").nodes["mine"].f("worktree").strip()
    assert wt and subprocess.run(["git", "-C", wt, "rev-parse", "--is-inside-work-tree"], capture_output=True, text=True).stdout.strip() == "true"
    assert "--flow" not in args and any("plangraph:P/W.md:mine" in a for a in args)
