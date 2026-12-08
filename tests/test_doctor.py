"""`plangraph hermes doctor`: what is missing before a plan can run, in plain words, with a fix for each.
Everything runs against a fake Hermes home under tmp_path; no real profile, board or gateway is read."""
import json
import os
import shutil
from pathlib import Path

import pytest

FIX = Path(__file__).parent / "fixtures" / "vault"
P = "Projects/Demo/Plan.md"


def _w(path: Path, text: str):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


def _skill(home: Path, name: str, link_from: Path | None = None):
    d = home / "skills" / "plangraph" / name
    if link_from:
        d.parent.mkdir(parents=True, exist_ok=True)
        real = link_from / name
        real.mkdir(parents=True)
        (real / "SKILL.md").write_text(f"---\nname: {name}\ndescription: x\n---\n")
        d.symlink_to(real)
    else:
        _w(d / "SKILL.md", f"---\nname: {name}\ndescription: x\n---\n")


@pytest.fixture()
def env(tmp_path, monkeypatch):
    """A healthy host: gateway up, builder/reviewer/planner with models and skills, gate plugin enabled."""
    from plangraph import overlays, registry, service
    home = tmp_path / "hermes"
    _w(home / "config.yaml", "model: {default: big, provider: cloud}\nkanban:\n  review_dispatch: true\n"
       "  auto_decompose: false\n  max_in_progress: 5\n  max_in_progress_per_profile: 3\n")
    _w(home / "gateway.pid", json.dumps({"pid": os.getpid(), "kind": "hermes-gateway"}))
    for name, skill in (("builder", "plangraph-worker"), ("reviewer", "plangraph-review"), ("planner", "plangraph-planner")):
        ph = home / "profiles" / name
        _w(ph / "config.yaml", "model: {default: m1, provider: cloud}\n"
           + ("plugins:\n  enabled: [plangraph-gate]\n  hook_callback_timeout: 600\n" if name == "builder" else ""))
        _skill(ph, skill, link_from=tmp_path / "shipped" / name)
        _w(ph / "skills" / "autonomous-ai-agents" / "hermes-agent" / "SKILL.md", "---\nname: hermes-agent\n---\n")
    _w(home / "profiles" / "reviewer" / "skills" / "devops" / "sdlc-review" / "SKILL.md", "---\nname: sdlc-review\n---\n")
    plug = home / "profiles" / "builder" / "plugins" / "plangraph-gate"
    shutil.copytree(registry._gate_source(), plug)      # the shipped gate, byte for byte: a current install
    (home / "kanban" / "boards" / "demo").mkdir(parents=True)
    v = tmp_path / "vault"
    shutil.copytree(FIX, v)
    plan = v / P
    plan.write_text(plan.read_text().replace("project: Demo\n", "project: Demo\nflow: lane\nreviewer: reviewer\nboard: demo\n", 1))
    shipped = {"plangraph-worker", "plangraph-review", "plangraph-planner"}
    monkeypatch.setattr(registry, "HERMES", home)
    monkeypatch.setattr(registry, "repo_skills", lambda: set(shipped))
    monkeypatch.setattr(overlays, "HERMES", home)
    monkeypatch.setattr(service, "VAULT", v)
    monkeypatch.setattr(registry, "_pid_alive", lambda pid: True)
    return type("E", (), {"home": home, "vault": v, "plan": plan, "registry": registry, "tmp": tmp_path,
                          "run": lambda self, plan=P: {i["id"]: i for i in registry.doctor(plan, v)}})()


def states(items, state):
    return sorted(k for k, i in items.items() if i["state"] == state)


def test_healthy_host_has_nothing_to_fix(env):
    items = env.run()
    assert states(items, "fix") == [], {k: i["say"] for k, i in items.items() if i["state"] == "fix"}
    assert all(i["fix"] == "" for i in items.values() if i["state"] == "ok")
    assert env.registry.render_doctor(list(items.values())).startswith(("Ready to run", "Can run"))


def test_healthy_host_shows_graphify_with_its_path_and_version(env):
    g = env.run()["graphify"]
    assert g["state"] == "ok" and g["fix"] == "" and "graphify" in g["say"], g


def test_missing_graphify_is_a_fix_not_a_note(env, monkeypatch):
    from plangraph import overlays
    monkeypatch.setattr(overlays, "graphify_installed", lambda: False)
    items = env.run()
    assert items["graphify"]["state"] == "fix" and "reinstall plangraph" in items["graphify"]["fix"], items["graphify"]
    assert "graphify" in states(items, "fix")
    assert "thing to fix" in env.registry.render_doctor(list(items.values()))


def test_gateway_not_running(env, monkeypatch):
    (env.home / "gateway.pid").unlink()
    i = env.run()["gateway"]
    assert i["state"] == "fix" and i["fix"].startswith("hermes gateway install") and "sit in 'ready'" in i["say"]


def test_gateway_pid_that_is_not_alive(env, monkeypatch):
    monkeypatch.setattr(env.registry, "_pid_alive", lambda pid: False)
    assert env.run()["gateway"]["state"] == "fix"


def test_dispatch_in_gateway_off(env):
    _w(env.home / "config.yaml", "kanban:\n  dispatch_in_gateway: false\n  review_dispatch: true\n  auto_decompose: false\n")
    i = env.run()["gateway"]
    assert i["state"] == "fix" and "dispatch_in_gateway" in i["fix"]


@pytest.mark.parametrize("role", ["builder", "reviewer"])
def test_missing_profile(env, role):
    shutil.rmtree(env.home / "profiles" / role)
    i = env.run()[f"profile-{role}"]
    assert i["state"] == "fix" and f"hermes profile create {role}" in i["fix"] and role in i["say"]


def test_profile_without_model(env):
    _w(env.home / "profiles" / "reviewer" / "config.yaml", "model: {}\n")
    i = env.run()["profile-reviewer"]
    assert i["state"] == "fix" and "no model" in i["say"] and "model.default" in i["fix"]


def test_missing_planner_is_only_a_warning(env):
    shutil.rmtree(env.home / "profiles" / "planner")
    items = env.run()
    assert items["profile-planner"]["state"] == "warn" and states(items, "fix") == []


def test_missing_shipped_skill_points_at_install(env):
    shutil.rmtree(env.home / "profiles" / "builder" / "skills")
    i = env.run()["skills-builder"]
    assert i["state"] == "fix" and "plangraph-worker" in i["say"]
    assert "plangraph hermes install --profile builder --write" in i["fix"]


def test_symlinked_skills_count(env):
    assert env.run()["skills-reviewer"]["state"] == "ok"  # installed as a symlink by `plangraph hermes install`


def test_plan_skill_for_builder_must_exist(env):
    env.plan.write_text(env.plan.read_text().replace("board: demo\n", "board: demo\nskills: [tdd]\n", 1))
    i = env.run()["skills-builder"]
    assert i["state"] == "fix" and "tdd" in i["say"]


def test_gate_plugin_missing_and_disabled(env):
    plug = env.home / "profiles" / "builder" / "plugins" / "plangraph-gate"
    _w(env.home / "profiles" / "builder" / "config.yaml", "model: {default: m1, provider: cloud}\nplugins:\n  enabled: []\n")
    i = env.run()["gate-plugin"]
    assert i["state"] == "fix" and "not enabled" in i["say"] and "plugins enable plangraph-gate" in i["fix"]
    shutil.rmtree(plug)
    i = env.run()["gate-plugin"]
    assert i["state"] == "fix" and "not installed" in i["say"] and "plangraph hermes setup" in i["fix"] \
        and "--builder builder" in i["fix"] and "--apply" in i["fix"]


def test_gate_plugin_only_warns_for_old_flow(env):
    shutil.rmtree(env.home / "profiles" / "builder" / "plugins")
    env.plan.write_text(env.plan.read_text().replace("flow: lane\n", ""))
    assert env.run()["gate-plugin"]["state"] == "warn"


def test_review_dispatch_off(env):
    _w(env.home / "config.yaml", "kanban:\n  review_dispatch: false\n  auto_decompose: false\n")
    i = env.run()["review_dispatch"]
    assert i["state"] == "fix" and "kanban.review_dispatch true" in i["fix"]


@pytest.mark.parametrize("cfg", ["kanban:\n  auto_decompose: true\n", "kanban: {}\n"])
def test_auto_decompose_on_or_default(env, cfg):
    _w(env.home / "config.yaml", cfg)  # unset means Hermes's default: on
    i = env.run()["auto_decompose"]
    assert i["state"] == "fix" and "kanban.auto_decompose false" in i["fix"]


def test_caps_below_what_the_plan_wants(env):
    env.plan.write_text(env.plan.read_text().replace("board: demo\n", "board: demo\nparallel: 4\n", 1))
    _w(env.home / "config.yaml", "kanban:\n  review_dispatch: true\n  auto_decompose: false\n  max_in_progress_per_profile: 2\n")
    i = env.run()["caps"]
    assert i["state"] == "warn" and "4" in i["say"] and "2" in i["say"] and "max_in_progress_per_profile 4" in i["fix"]


def test_caps_enough(env):
    env.plan.write_text(env.plan.read_text().replace("board: demo\n", "board: demo\nparallel: 3\n", 1))
    assert env.run()["caps"]["state"] == "ok"


def test_a_local_single_server_builder_is_no_longer_a_cap(env):
    # plangraph used to treat a builder on one local server as 1 card at a time; Hermes's cap is the only one now
    _w(env.home / "profiles" / "builder" / "config.yaml",
       "model: {default: loc, provider: lan}\nproviders:\n  lan: {base_url: 'http://192.0.2.5:1/v1', model: loc}\n"
       "plugins:\n  enabled: [plangraph-gate]\n")
    env.plan.write_text(env.plan.read_text().replace("board: demo\n", "board: demo\nparallel: 2\n", 1))
    i = env.run()["caps"]
    assert i["state"] == "ok" and "1 card at a time" not in i["say"]


def test_caps_say_what_hermes_allows(env):
    env.plan.write_text(env.plan.read_text().replace("board: demo\n", "board: demo\nparallel: 2\n", 1))
    i = env.run()["caps"]  # fixture sets max_in_progress_per_profile: 3
    assert i["state"] == "ok" and "Hermes runs up to 3 tasks at once" in i["say"] and "plan wants up to 2" in i["say"]


def test_caps_with_no_hermes_cap_says_so(env):
    _w(env.home / "config.yaml", "kanban:\n  review_dispatch: true\n  auto_decompose: false\n")
    env.plan.write_text(env.plan.read_text().replace("board: demo\n", "board: demo\nparallel: 2\n", 1))
    i = env.run()["caps"]
    assert i["state"] == "ok" and "sets no cap" in i["say"] and "max_in_progress_per_profile" in i["say"]


def test_board_missing(env):
    shutil.rmtree(env.home / "kanban" / "boards" / "demo")
    i = env.run()["board"]
    assert i["state"] == "fix" and "hermes kanban boards create demo" in i["fix"]


def test_plan_names_no_board_and_the_configured_default_is_missing(env):
    from plangraph import settings
    os.environ["PLANGRAPH_CONFIG"] = str(env.tmp / "config.yaml")     # restored below: never write the host's settings
    try:
        settings.save({"plans.board": "nowhere"})
        env.plan.write_text(env.plan.read_text().replace("board: demo\n", ""))
        i = env.run()["board"]
    finally:
        os.environ.pop("PLANGRAPH_CONFIG", None)
    assert i["state"] == "fix" and "hermes kanban boards create nowhere" in i["fix"]


def _unused(env):
    env.plan.write_text(env.plan.read_text().replace("board: demo\n", ""))
    i = env.run()["board"]
    assert i["state"] == "fix" and "hermes kanban boards create nowhere" in i["fix"]


def test_two_plans_one_board(env):
    other = env.vault / "Projects" / "Other" / "Plan.md"
    _w(other, "---\ntype: plan\nproject: Other\nboard: demo\n---\n# Other\nx\n")
    i = env.run()["board-shared"]
    assert i["state"] == "fix" and "Projects/Other/Plan.md" in i["say"] and "own board" in i["say"]


def test_superseded_plan_does_not_share(env):
    other = env.vault / "Projects" / "Other" / "Plan.md"
    _w(other, f"---\ntype: plan\nproject: Other\nboard: demo\nsuperseded_by: {P}\n---\n# Other\nx\n")
    assert env.run()["board-shared"]["state"] == "ok"


def test_flow_lane_needs_a_distinct_reviewer(env):
    env.plan.write_text(env.plan.read_text().replace("reviewer: reviewer\n", ""))
    assert env.run()["reviewer-set"]["state"] == "fix"
    env.plan.write_text(env.plan.read_text().replace("flow: lane\n", "flow: lane\nreviewer: builder\n"))
    i = env.run()["reviewer-distinct"]
    assert i["state"] == "fix" and "review its own work" in i["say"]


def test_missing_repo_and_workspace_paths(env):
    gone = env.tmp / "nowhere"
    env.plan.write_text(env.plan.read_text().replace("board: demo\n", f"board: demo\nrepo: {gone}/r\nworkspace: dir:{gone}/w\n", 1))
    items = env.run()
    assert items["repo"]["state"] == "fix" and str(gone) in items["repo"]["say"]
    assert items["workspace"]["state"] == "fix" and "worktree add" in items["workspace"]["fix"]


def test_unreadable_plan_and_missing_vault(env):
    assert env.run("Projects/Nope/Plan.md")["plan"]["state"] == "fix"
    items = {i["id"]: i for i in env.registry.doctor(P, env.tmp / "no-vault")}
    assert items["vault"]["state"] == "fix" and "PLANGRAPH_VAULT" in items["vault"]["fix"]


def test_no_plan_checks_only_the_host(env):
    items = {i["id"]: i for i in env.registry.doctor(None, env.vault)}
    assert "board" not in items and "gateway" in items and "profile-builder" in items


def test_no_hermes_installed(env, monkeypatch):
    monkeypatch.setattr(env.registry, "hermes_available", lambda: False)
    i = env.run()["hermes"]
    assert i["state"] == "fix" and "https://hermes-agent.nousresearch.com" in i["fix"]


def test_every_problem_has_a_fix_hint(env):
    shutil.rmtree(env.home / "profiles")
    (env.home / "gateway.pid").unlink()
    _w(env.home / "config.yaml", "kanban: {}\n")
    bad = [i for i in env.run().values() if i["state"] != "ok"]
    assert len(bad) >= 5 and all(i["say"] and i["fix"] for i in bad)


def test_cli_text_and_exit_code(env, capsys):
    from plangraph import cli
    assert cli.main(["hermes", "doctor", P]) == 0
    assert capsys.readouterr().out.startswith(("Ready to run", "Can run"))
    (env.home / "gateway.pid").unlink()
    assert cli.main(["hermes", "doctor", P]) == 1
    out = capsys.readouterr().out
    assert out.startswith("1 thing to fix") and "FIX  No Hermes gateway" in out and "fix: hermes gateway install" in out


def test_cli_json(env, capsys):
    from plangraph import cli
    cli.main(["hermes", "doctor", P, "--json"])
    data = json.loads(capsys.readouterr().out)
    assert {"id", "state", "say", "fix"} <= set(data[0])


def test_doctor_writes_nothing(env):
    def snap(root):
        return sorted((str(p), p.stat().st_mtime_ns) for p in root.rglob("*") if p.is_file())
    before = (snap(env.home), snap(env.vault))
    env.run()
    assert (snap(env.home), snap(env.vault)) == before


def test_a_plan_without_board_uses_the_default_board_and_says_so(env, monkeypatch):
    monkeypatch.setenv("PLANGRAPH_CONFIG", str(env.tmp / "none.yaml"))
    env.plan.write_text(env.plan.read_text().replace("board: demo\n", ""))
    i = env.run()["board"]
    assert i["state"] == "ok" and "'default'" in i["say"] and "names no board" in i["say"]


def test_soul_item_warns_for_hermes_default_and_is_ok_for_a_custom_persona(env):
    from plangraph import souls
    # the fixture's profiles have no SOUL.md: nothing generic to warn about
    assert env.run()["soul-builder"]["state"] == "ok"
    _w(env.home / "profiles" / "builder" / "SOUL.md", souls.HERMES_DEFAULTS[0])
    _w(env.home / "profiles" / "reviewer" / "SOUL.md", "\ufeff" + souls.HERMES_DEFAULTS[1])
    _w(env.home / "profiles" / "planner" / "SOUL.md", "My own planner persona.")
    items = env.run()
    assert items["soul-builder"]["state"] == "warn" and items["soul-reviewer"]["state"] == "warn"
    assert "generic persona" in items["soul-builder"]["fix"] and "plangraph hermes setup" in items["soul-builder"]["fix"]
    assert items["soul-planner"]["state"] == "ok"
    assert states(items, "fix") == []          # a warning, never a blocker
    souls.install(env.home / "profiles" / "builder", "builder")
    assert env.run()["soul-builder"]["state"] == "ok"


def test_soul_item_is_absent_when_the_profile_does_not_exist(env):
    shutil.rmtree(env.home / "profiles" / "planner")
    items = env.run()
    assert "soul-planner" not in items and "soul-builder" in items


def test_stale_gate_plugin_is_a_warning_that_names_setup(env):
    plug = env.home / "profiles" / "builder" / "plugins" / "plangraph-gate"
    assert env.run()["gate-plugin"]["state"] == "ok"
    _w(plug / "__init__.py", "# an older plangraph's gate\n")
    i = env.run()["gate-plugin"]
    assert i["state"] == "warn" and "older plangraph" in i["say"] and "plangraph hermes setup" in i["fix"]


def test_gate_python_naming_a_missing_file_is_a_fix(env):
    _w(env.home / "profiles" / "builder" / ".env", "PLANGRAPH_GATE_PYTHON=/nowhere/venvs/plangraph/bin/python\n")
    i = env.run()["gate-python"]
    assert i["state"] == "fix" and "/nowhere/venvs" in i["say"] and "plangraph hermes setup" in i["fix"]
    import sys
    _w(env.home / "profiles" / "builder" / ".env", f"PLANGRAPH_GATE_PYTHON={sys.executable}\n")
    assert env.run()["gate-python"]["state"] == "ok"


def test_dangling_skill_link_gets_its_own_sentence(env):
    link = env.home / "profiles" / "builder" / "skills" / "plangraph" / "plangraph-worker"
    target = link.resolve()
    link.unlink()
    link.symlink_to(env.tmp / "gone" / "python3.13" / "plangraph-worker")
    i = env.run()["skills-builder"]
    assert i["state"] == "fix" and "point nowhere" in i["say"] and "moved or reinstalled" in i["say"]
    assert i["fix"].startswith("plangraph hermes setup")
    assert target.exists()


def test_example_plan_does_not_hold_the_default_board(env):
    for plan in (env.plan,):
        plan.write_text(plan.read_text().replace("board: demo\n", "board: default\n", 1))
    (env.home / "kanban" / "boards" / "default").mkdir(parents=True)
    ex = env.vault / "first-plan.md"
    ex.write_text("---\ntype: plan\nexample: true\nboard: default\n---\n# Example\n")
    assert env.run()["board-shared"]["state"] == "ok"
    ex.write_text("---\ntype: plan\nboard: default\n---\n# Real\n")
    assert env.run()["board-shared"]["state"] == "fix"


def test_a_plan_named_by_absolute_path_does_not_collide_with_itself(env):
    i = {x["id"]: x for x in env.registry.doctor(str(env.plan), env.vault)}
    assert i["board-shared"]["state"] == "ok"
