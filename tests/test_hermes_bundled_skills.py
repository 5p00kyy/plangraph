"""A profile plangraph creates must carry Hermes's bundled skills: the lane review card force-loads `sdlc-review`,
and a profile with only plangraph/* dies with kanban_skills_unavailable. Setup seeds them through Hermes's own
`hermes -p NAME skills opt-in --sync`; the doctor catches a profile that lacks them. Also: gateway hint, git identity.
Everything runs against a fake Hermes home and a fake `hermes` CLI (tests/conftest.py)."""
import subprocess

import pytest

from tests.test_doctor import env as doctor_env, _w, P  # noqa: F401  (fixture re-export)
from tests.test_setup_presets import env as setup_env  # noqa: F401

SEED = lambda name: ("-p", name, "skills", "opt-in", "--sync")


def seeds(fake):
    return [c for c in fake.calls if c[2:4] == ("skills", "opt-in")]


# ---------------------------------------------------------------------------------------------------- setup
def test_apply_seeds_bundled_skills_into_every_profile_it_creates(setup_env, fake_hermes):
    actions = setup_env.apply("local")
    assert not setup_env.problems(actions)
    assert sorted(seeds(fake_hermes)) == sorted(SEED(n) for n in ("builder", "reviewer", "planner"))
    for n in ("builder", "reviewer", "planner"):
        assert setup_env.registry.skill_installed(setup_env.home / "profiles" / n, "hermes-agent")
    assert setup_env.registry.skill_installed(setup_env.home / "profiles" / "reviewer", "sdlc-review")
    assert setup_env.registry.skill_installed(setup_env.home / "profiles" / "reviewer", "plangraph-review")  # ours stay
    items = {i["id"]: i for i in setup_env.registry.doctor(None, None)}
    assert items["skills-bundled-reviewer"]["state"] == "ok"


def test_seeding_runs_after_the_profile_exists(setup_env, fake_hermes):
    # the fake refuses a profile whose config.yaml is not there yet, as `hermes -p` would
    setup_env.apply("local")
    assert fake_hermes.calls and all(c[0] == "-p" for c in seeds(fake_hermes))
    assert (setup_env.home / "profiles" / "reviewer" / "skills" / "devops" / "sdlc-review" / "SKILL.md").is_file()


def test_dry_run_names_the_seeding_and_runs_nothing(setup_env, fake_hermes):
    actions = setup_env.plan("local")
    seed = [a for a in setup_env.do(actions) if a["id"].startswith("skills-bundled-")]
    assert sorted(a["id"] for a in seed) == ["skills-bundled-builder", "skills-bundled-planner", "skills-bundled-reviewer"]
    assert "sdlc-review" in next(a for a in seed if a["id"].endswith("reviewer"))["say"]
    assert not fake_hermes.calls and not (setup_env.home / "profiles").exists()


def test_second_apply_seeds_nothing_again(setup_env, fake_hermes):
    setup_env.apply("local")
    fake_hermes.calls.clear()
    again = setup_env.apply("local")
    assert not seeds(fake_hermes)
    assert [a for a in again if a["id"].startswith("skills-bundled-") and a["state"] != "ok"] == []


def test_a_profile_that_setup_made_before_the_fix_gets_repaired(setup_env, fake_hermes):
    setup_env.apply("local")
    import shutil
    shutil.rmtree(setup_env.home / "profiles" / "reviewer" / "skills" / "devops")  # what the stranger had
    fake_hermes.calls.clear()
    setup_env.apply("local")
    assert seeds(fake_hermes) == [SEED("reviewer")]


def test_seeding_failure_is_a_todo_with_the_exact_command(setup_env, fake_hermes):
    fake_hermes.fail_sync = True
    actions = setup_env.apply("local")
    todo = [a for a in actions if a["state"] == "todo" and a["id"] == "skills-bundled-reviewer"]
    assert todo and todo[0]["fix"] == "hermes -p reviewer skills opt-in --sync"
    assert "sdlc-review" in todo[0]["say"]


def test_no_hermes_command_is_a_todo_not_a_crash(setup_env, fake_hermes, monkeypatch):
    monkeypatch.setattr(setup_env.registry, "hermes_available", lambda: False)
    actions = setup_env.apply("local")
    assert not setup_env.problems(actions) and not fake_hermes.calls
    assert any(a["state"] == "todo" and a["fix"] == "hermes -p reviewer skills opt-in --sync" for a in actions)


def test_setup_still_never_touches_the_default_config(setup_env, fake_hermes):
    before = (setup_env.home / "config.yaml").read_bytes()
    setup_env.apply("local")
    assert (setup_env.home / "config.yaml").read_bytes() == before
    assert all(c[0] == "-p" for c in seeds(fake_hermes))   # only ever the new profiles, never the default one


# ---------------------------------------------------------------------------------------------------- doctor: skills
def test_doctor_catches_a_reviewer_without_sdlc_review(doctor_env):
    import shutil
    shutil.rmtree(doctor_env.home / "profiles" / "reviewer" / "skills" / "devops")
    i = doctor_env.run()["skills-bundled-reviewer"]
    assert i["state"] == "fix" and "sdlc-review" in i["say"] and "reviewer" in i["say"]
    assert i["fix"] == "hermes -p reviewer skills opt-in --sync"


def test_doctor_reviewer_skill_is_a_watch_item_for_a_plan_that_is_not_lane(doctor_env):
    import shutil
    shutil.rmtree(doctor_env.home / "profiles" / "reviewer" / "skills" / "devops")
    doctor_env.plan.write_text(doctor_env.plan.read_text().replace("flow: lane\n", ""))
    assert doctor_env.run()["skills-bundled-reviewer"]["state"] == "warn"


def test_doctor_without_a_plan_still_fixes_the_reviewer(doctor_env):
    import shutil
    shutil.rmtree(doctor_env.home / "profiles" / "reviewer" / "skills" / "devops")
    items = {i["id"]: i for i in doctor_env.registry.doctor(None, None)}
    assert items["skills-bundled-reviewer"]["state"] == "fix"


def test_doctor_builder_and_planner_without_bundled_skills_use_their_own_name_in_the_fix(doctor_env):
    import shutil
    for n in ("builder", "planner"):
        shutil.rmtree(doctor_env.home / "profiles" / n / "skills" / "autonomous-ai-agents")
    items = doctor_env.run()
    for n in ("builder", "planner"):
        assert items[f"skills-bundled-{n}"]["state"] == "warn"
        assert items[f"skills-bundled-{n}"]["fix"] == f"hermes -p {n} skills opt-in --sync"


def test_doctor_healthy_profiles_have_bundled_skills_ok(doctor_env):
    items = doctor_env.run()
    for n in ("builder", "reviewer", "planner"):
        assert items[f"skills-bundled-{n}"]["state"] == "ok" and items[f"skills-bundled-{n}"]["fix"] == ""


# ---------------------------------------------------------------------------------------------------- doctor: gateway
def test_gateway_hint_is_install_on_a_fresh_install(doctor_env, fake_hermes):
    (doctor_env.home / "gateway.pid").unlink()
    fake_hermes.gateway_status = fake_hermes.FRESH
    i = doctor_env.run()["gateway"]
    assert i["state"] == "fix" and i["fix"].startswith("hermes gateway install")
    assert ("gateway", "status") in fake_hermes.calls


def test_gateway_hint_is_start_when_the_service_is_installed_but_stopped(doctor_env, fake_hermes):
    (doctor_env.home / "gateway.pid").unlink()
    fake_hermes.gateway_status = fake_hermes.STOPPED
    assert doctor_env.run()["gateway"]["fix"] == "hermes gateway start"


def test_gateway_hint_when_status_cannot_be_read_covers_both(doctor_env, monkeypatch):
    (doctor_env.home / "gateway.pid").unlink()

    def boom(*a, **k):
        raise subprocess.TimeoutExpired("hermes", 1)
    monkeypatch.setattr(doctor_env.registry, "_hermes", boom)
    fix = doctor_env.run()["gateway"]["fix"]
    assert fix.startswith("hermes gateway install") and "hermes gateway start" in fix


def test_gateway_running_asks_hermes_nothing(doctor_env, fake_hermes):
    doctor_env.run()
    assert ("gateway", "status") not in fake_hermes.calls


# ---------------------------------------------------------------------------------------------------- doctor: git identity
def test_git_identity_missing_has_a_fix_with_the_exact_commands(doctor_env, monkeypatch):
    monkeypatch.setattr(doctor_env.registry, "_git_config", lambda key, repo=None: "")
    i = doctor_env.run()["git-identity"]
    assert i["state"] == "fix" and "commit" in i["say"]
    assert 'git config --global user.name "Your Name"' in i["fix"]
    assert 'git config --global user.email "you@example.com"' in i["fix"]


def test_git_identity_only_the_missing_half_is_named(doctor_env, monkeypatch):
    monkeypatch.setattr(doctor_env.registry, "_git_config", lambda key, repo=None: "A B" if key == "user.name" else "")
    i = doctor_env.run()["git-identity"]
    assert i["state"] == "fix" and "user.email" in i["fix"] and "user.name" not in i["fix"]


def test_git_identity_set_is_ok(doctor_env):
    assert doctor_env.run()["git-identity"]["state"] == "ok"


def test_git_identity_is_read_in_the_plans_repo_when_it_has_one(doctor_env, monkeypatch, tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    doctor_env.plan.write_text(doctor_env.plan.read_text().replace("flow: lane\n", f"flow: lane\nrepo: {repo}\n", 1))
    seen = []
    monkeypatch.setattr(doctor_env.registry, "_git_config", lambda key, repo=None: seen.append(repo) or "x")
    doctor_env.run()
    assert str(repo) in [str(r) for r in seen]


def test_git_config_reads_global_and_repo_settings(tmp_path, monkeypatch, _git_identity_set):
    REAL_GIT_CONFIG = _git_identity_set
    glob = tmp_path / "gitconfig"
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(glob))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    assert REAL_GIT_CONFIG("user.name") == ""
    glob.write_text("[user]\n\tname = Glob Al\n")
    assert REAL_GIT_CONFIG("user.name") == "Glob Al"
    repo = tmp_path / "r"
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.email", "user@example.com"], check=True)
    assert REAL_GIT_CONFIG("user.email", str(repo)) == "user@example.com"
    assert REAL_GIT_CONFIG("user.email") == ""
