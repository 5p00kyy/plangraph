"""GET /api/getting-started: the first-run checklist. Ticks come from the doctor's live checks (and the runner
setting), never from a click. Read-only, cached a few seconds, and dismissal lives in plangraph's own settings.
Runs against a fake Hermes home (the `env` fixture of test_doctor) and the fake hermes CLI from conftest."""
import os

import pytest
from fastapi.testclient import TestClient

from test_doctor import env  # noqa: F401  (a healthy fake Hermes home, re-exported as a fixture)

IDS = ["hermes", "gateway", "provider", "setup", "git", "runner"]


@pytest.fixture()
def client(env, monkeypatch, tmp_path):  # noqa: F811
    from plangraph import api, getting_started, service
    monkeypatch.setenv("PLANGRAPH_CONFIG", str(tmp_path / "plangraph.yaml"))
    monkeypatch.delenv("PLANGRAPH_AUTOPILOT", raising=False)
    monkeypatch.setattr(service, "VAULT", tmp_path / "plans")   # no .plangraph-scratch marker: the runner may be on
    (tmp_path / "plans").mkdir()
    getting_started.forget()
    from plangraph import agent_config
    monkeypatch.setattr(agent_config, "_gateway_call", lambda *a, **k: {"providers": []})   # an answering gateway
    c = TestClient(api.app, client=("127.0.0.1", 50000))
    c.env = env
    return c


def get(c, refresh=True):
    r = c.get("/api/getting-started" + ("?refresh=true" if refresh else ""))
    assert r.status_code == 200, r.text
    return r.json()


def steps(doc):
    return {s["id"]: s for s in doc["steps"]}


def test_healthy_host_ticks_everything(client):
    doc = get(client)
    assert [s["id"] for s in doc["steps"]] == IDS
    assert all(s["ok"] for s in doc["steps"]), {s["id"]: s["say"] for s in doc["steps"] if not s["ok"]}
    assert doc["all_ok"] is True and doc["dismissed"] is False
    assert all(s["fix"] == "" and s["action"] == "" for s in doc["steps"])
    assert all(s["title"] and s["say"] for s in doc["steps"])


def test_no_hermes_unticks_the_first_step_with_the_install_command(client, monkeypatch):
    monkeypatch.setattr(client.env.registry, "hermes_available", lambda: False)
    s = steps(get(client))["hermes"]
    assert not s["ok"] and "not installed" in s["say"]
    assert s["fix"].startswith("curl -fsSL https://hermes-agent.nousresearch.com/install.sh")
    assert get(client)["all_ok"] is False


def test_no_model_provider_points_at_settings_not_a_command(client):
    (client.env.home / "config.yaml").write_text("kanban:\n  review_dispatch: true\n  auto_decompose: false\n")
    s = steps(get(client))["provider"]
    assert not s["ok"] and s["action"] == "settings:agent:add" and s["fix"] == ""
    assert "provider" in s["say"].lower()


FRESH = ('model:\n  default: "anthropic/claude-opus-4.6"\n  provider: "auto"\n  base_url: "https://openrouter.ai/api/v1"\n'
         "kanban:\n  review_dispatch: true\n  auto_decompose: false\n")


def test_a_fresh_hermes_default_model_is_not_a_provider(client, monkeypatch):
    """The new-user test: a just-installed Hermes names a default model on `auto` with no key. That runs
    nothing, so the step must stay open and point at the Add a model provider form, and setup must wait for it."""
    for k in ("OPENROUTER_API_KEY", "ANTHROPIC_API_KEY", "OPENAI_API_KEY"):
        monkeypatch.delenv(k, raising=False)
    (client.env.home / "config.yaml").write_text(FRESH)
    (client.env.home / ".env").write_text("OPENROUTER_API_KEY=\nTERMINAL_TIMEOUT=\n")
    import shutil
    shutil.rmtree(client.env.home / "profiles" / "reviewer")
    st = steps(get(client))
    assert st["provider"]["ok"] is False and st["provider"]["action"] == "settings:agent:add"
    assert st["setup"]["ok"] is False and st["setup"]["fix"] == "" and "model first" in st["setup"]["say"]


def test_a_key_in_hermes_env_makes_the_auto_default_count(client, monkeypatch):
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    (client.env.home / "config.yaml").write_text(FRESH)
    (client.env.home / ".env").write_text("OPENROUTER_API_KEY=test-key-or-test-not-real\n")
    s = steps(get(client))["provider"]
    assert s["ok"] is True and "OPENROUTER_API_KEY" in s["say"] and "test-key-or" not in s["say"]


def test_a_keyed_provider_without_its_key_is_not_ticked(client, monkeypatch):
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    (client.env.home / "config.yaml").write_text("model: {default: x/y, provider: openrouter}\n")
    s = steps(get(client))["provider"]
    assert s["ok"] is False and "OPENROUTER_API_KEY" in s["say"] and s["action"] == "settings:agent:add"


def test_a_sign_in_provider_counts(client):
    (client.env.home / "config.yaml").write_text("model: {default: gpt-x, provider: openai-codex}\nkanban:\n  auto_decompose: false\n")
    assert steps(get(client))["provider"]["ok"] is True


def test_auto_decompose_on_keeps_setup_open_with_the_command(client):
    (client.env.home / "config.yaml").write_text("model: {default: big, provider: cloud}\nkanban:\n  review_dispatch: true\n")
    s = steps(get(client))["setup"]
    assert s["ok"] is False and s["fix"] == "hermes config set kanban.auto_decompose false"
    import shutil
    shutil.rmtree(client.env.home / "profiles" / "planner")
    s = steps(get(client))["setup"]
    assert s["fix"].startswith("plangraph hermes setup --preset ") and s["fix"].endswith(" && hermes config set kanban.auto_decompose false")


def test_a_custom_server_counts_as_a_provider(client):
    (client.env.home / "config.yaml").write_text(
        "custom_providers:\n  - name: lab\n    base_url: http://10.0.1.20:8080/v1\n    model: q\nkanban:\n  review_dispatch: true\n")
    assert steps(get(client))["provider"]["ok"] is True


def test_setup_not_applied_names_what_is_missing_and_the_command(client):
    import shutil
    shutil.rmtree(client.env.home / "profiles" / "reviewer")
    shutil.rmtree(client.env.home / "profiles" / "builder" / "plugins")
    s = steps(get(client))["setup"]
    assert not s["ok"]
    assert "reviewer profile" in s["say"] and "gate plugin" in s["say"]
    assert s["fix"].startswith("plangraph hermes setup --preset ") and s["fix"].endswith(" --apply")


def test_setup_preset_follows_what_hermes_has(client):
    import shutil
    shutil.rmtree(client.env.home / "profiles" / "planner")
    (client.env.home / "config.yaml").write_text(
        "model: {default: m, provider: lab}\ncustom_providers:\n  - name: lab\n    base_url: http://10.0.1.20:8080/v1\n    model: m\n"
        "kanban:\n  auto_decompose: false\n")
    assert steps(get(client))["setup"]["fix"] == "plangraph hermes setup --preset local --apply"
    (client.env.home / "config.yaml").write_text("model: {default: gpt-x, provider: openai-codex}\nkanban:\n  auto_decompose: false\n")
    assert steps(get(client))["setup"]["fix"] == "plangraph hermes setup --preset subscription --apply"


def test_missing_bundled_skills_are_part_of_setup(client):
    import shutil
    shutil.rmtree(client.env.home / "profiles" / "reviewer" / "skills" / "devops")
    s = steps(get(client))["setup"]
    assert not s["ok"] and "bundled skills" in s["say"]


def test_gateway_down_uses_the_doctors_sentence_and_fix(client):
    (client.env.home / "gateway.pid").unlink()
    s = steps(get(client))["gateway"]
    assert not s["ok"] and "gateway" in s["say"].lower()
    assert s["fix"] == "hermes gateway install"        # the fake hermes prints what a fresh install prints
    client.env.registry  # noqa: B018
    from conftest import FakeHermes
    # a stopped service says start
    import plangraph.registry as reg
    reg._hermes.gateway_status = FakeHermes.STOPPED
    assert steps(get(client))["gateway"]["fix"] == "hermes gateway start"


def test_git_identity_missing_gives_the_git_config_command(client, monkeypatch):
    monkeypatch.setattr(client.env.registry, "_git_config", lambda key, repo=None: "")
    s = steps(get(client))["git"]
    assert not s["ok"]
    assert 'git config --global user.name "Your Name"' in s["fix"] and "user.email" in s["fix"]


def test_runner_off_by_environment(client, monkeypatch):
    monkeypatch.setenv("PLANGRAPH_AUTOPILOT", "0")
    s = steps(get(client))["runner"]
    assert not s["ok"] and "PLANGRAPH_AUTOPILOT" in s["say"] and "unset PLANGRAPH_AUTOPILOT" in s["fix"]


def test_runner_off_in_settings(client):
    from plangraph import settings
    settings.save({"advanced.runner": False})
    s = steps(get(client))["runner"]
    assert not s["ok"] and "Settings" in s["say"] and s["fix"] == "plangraph config set advanced.runner true"


def test_runner_never_ticks_on_a_scratch_plans_folder(client, tmp_path):
    (tmp_path / "plans" / ".plangraph-scratch").write_text("")
    s = steps(get(client))["runner"]
    assert not s["ok"] and "scratch" in s["say"]


def test_read_only_and_cached_a_few_seconds(client, monkeypatch):
    from plangraph import getting_started
    calls = []
    real = client.env.registry.doctor
    monkeypatch.setattr(getting_started.registry, "doctor", lambda *a, **k: calls.append(1) or real(*a, **k))
    snap = lambda: sorted(str(p) for p in client.env.home.rglob("*")) + [(client.env.tmp / "plangraph.yaml").exists()]
    before = snap()
    get(client)
    get(client, refresh=False)
    get(client, refresh=False)
    assert len(calls) == 1, "cached"
    get(client)           # Check again bypasses the cache
    assert len(calls) == 2
    assert snap() == before, "nothing was written"
    monkeypatch.setattr(getting_started, "CACHE_SECONDS", 0)
    get(client, refresh=False)
    assert len(calls) == 3


def test_dismissal_is_kept_in_plangraph_settings_and_not_cached(client, tmp_path):
    from plangraph import settings
    assert get(client)["dismissed"] is False
    r = client.post("/api/settings", json={"changes": {"ui.getting_started_dismissed": True}}, headers={"Origin": "http://testserver"})
    assert r.status_code == 200, r.text
    assert (tmp_path / "plangraph.yaml").is_file() and "getting_started_dismissed" in (tmp_path / "plangraph.yaml").read_text()
    assert settings.get("ui.getting_started_dismissed") is True
    assert get(client, refresh=False)["dismissed"] is True        # even through the cache
    client.post("/api/settings", json={"changes": {"ui.getting_started_dismissed": False}}, headers={"Origin": "http://testserver"})
    assert get(client, refresh=False)["dismissed"] is False


def test_the_dismissal_setting_is_hidden_from_the_settings_forms():
    from plangraph import settings
    s = settings.BY_KEY["ui.getting_started_dismissed"]
    assert s.hidden and s.type == "bool" and s.default is False
    assert s.section in settings.SECTIONS


def test_reads_stay_open_like_every_other_get(client, monkeypatch):
    monkeypatch.setenv("PLANGRAPH_HOST", "0.0.0.0")
    monkeypatch.setenv("PLANGRAPH_TOKEN", "t")
    assert client.get("/api/getting-started").status_code == 200


def test_generic_personas_do_not_turn_the_setup_step_red(client):
    from plangraph import souls
    for r in ("builder", "reviewer", "planner"):
        (client.env.home / "profiles" / r / "SOUL.md").write_text(souls.HERMES_DEFAULTS[0], encoding="utf-8")
    doc = get(client)   # a generic persona is a doctor warning, not a missing profile: the checklist stays green
    assert steps(doc)["setup"]["ok"] is True and doc["all_ok"] is True


# ---- a keyless provider entry, the preset that follows the user's default, and the user's own profiles -------------------

KEYLESS = ("model: {default: x/y, provider: openrouter}\nproviders:\n  openrouter:\n    name: openrouter\n"
           "    base_url: https://openrouter.ai/api/v1\n    key_env: OPENROUTER_API_KEY\nkanban:\n  auto_decompose: false\n")


def test_a_keyless_provider_entry_does_not_tick_the_step(client, monkeypatch):
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    (client.env.home / "config.yaml").write_text(KEYLESS)
    s = steps(get(client))["provider"]
    assert s["ok"] is False and "OPENROUTER_API_KEY" in s["say"] and s["action"] == "settings:agent:add"
    (client.env.home / ".env").write_text("OPENROUTER_API_KEY=test-key-or-real\n")          # the key arrives: now it ticks
    s = steps(get(client))["provider"]
    assert s["ok"] is True and "test-key-or" not in s["say"]


def test_a_provider_entry_with_a_url_and_no_key_variable_ticks(client, monkeypatch):
    (client.env.home / "config.yaml").write_text(
        "providers:\n  lab:\n    name: lab\n    base_url: http://10.0.1.20:8080/v1\n    model: q\n")
    assert steps(get(client))["provider"]["ok"] is True


def test_an_entry_that_names_a_key_which_is_set_ticks(client, monkeypatch):
    monkeypatch.setenv("LAB_KEY", "k")
    (client.env.home / "config.yaml").write_text(
        "providers:\n  lab:\n    name: lab\n    base_url: http://10.0.1.20:8080/v1\n    model: q\n    key_env: LAB_KEY\n")
    assert steps(get(client))["provider"]["ok"] is True
    monkeypatch.delenv("LAB_KEY")
    assert steps(get(client))["provider"]["ok"] is False


def _setup_fix(client, cfg):
    import shutil
    shutil.rmtree(client.env.home / "profiles" / "planner", ignore_errors=True)
    (client.env.home / "config.yaml").write_text(cfg)
    return steps(get(client))["setup"]["fix"]


HOSTED_AND_LOCAL = ("model: {default: claude-opus-5-5, provider: anthropic}\nproviders:\n  anthropic:\n    name: anthropic\n    key_env: ANTHROPIC_API_KEY\n"
                    "  local:\n    name: local\n    base_url: http://10.0.0.20:8000/v1\n    model: m\nkanban:\n  auto_decompose: false\n")


def test_the_preset_follows_the_users_default_model_not_a_local_entry(client, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "k")
    assert _setup_fix(client, HOSTED_AND_LOCAL) == "plangraph hermes setup --preset cheap-api --apply"      # hosted keyed default
    local_default = HOSTED_AND_LOCAL.replace("model: {default: claude-opus-5-5, provider: anthropic}", "model: {default: m, provider: local}")
    assert _setup_fix(client, local_default) == "plangraph hermes setup --preset local --apply"
    sub = HOSTED_AND_LOCAL.replace("model: {default: claude-opus-5-5, provider: anthropic}", "model: {default: gpt-x, provider: openai-codex}")
    assert _setup_fix(client, sub) == "plangraph hermes setup --preset subscription --apply"


def _own(env, role="builder"):
    ph = env.home / "profiles" / role
    (ph / "SOUL.md").write_text("You are my coding buddy. Call me Max.\n")
    (ph / "skills" / "personal" / "dotfiles-helper").mkdir(parents=True)
    (ph / "skills" / "personal" / "dotfiles-helper" / "SKILL.md").write_text("---\nname: dotfiles-helper\n---\n")
    import shutil
    shutil.rmtree(ph / "plugins", ignore_errors=True)         # not set up by plangraph yet: no gate, no plangraph skills
    shutil.rmtree(ph / "skills" / "plangraph", ignore_errors=True)


def test_an_existing_profile_of_the_users_own_gets_plangraph_names_in_the_command(client):
    _own(client.env)
    s = steps(get(client))["setup"]
    assert not s["ok"] and "'builder' already exists and looks like your own profile" in s["say"]
    assert "--builder plangraph-builder" in s["fix"] and "--reviewer" not in s["fix"] and s["fix"].count("--apply") == 1
    assert "plangraph config set roles.builder plangraph-builder" in s["fix"]


def test_without_a_profile_of_their_own_the_command_is_the_plain_one(client):
    import shutil
    shutil.rmtree(client.env.home / "profiles" / "reviewer")
    s = steps(get(client))["setup"]
    assert s["fix"].startswith("plangraph hermes setup --preset ") and "--builder" not in s["fix"]
    assert s["say"].startswith("Creates the builder, reviewer and planner")


OPENROUTER_USER = ('model:\n  default: "anthropic/claude-opus-4.6"\n{prov}'
                   "providers:\n  openrouter:\n    base_url: https://openrouter.ai/api/v1\n    discover_models: true\n"
                   "    model: deepseek/deepseek-v4.1-flash\n{extra}kanban:\n  auto_decompose: false\n")


def _or_cfg(prov="", extra=""):
    return OPENROUTER_USER.format(prov=prov, extra=extra)


def _clear_keys(monkeypatch):
    for k in ("OPENROUTER_API_KEY", "ANTHROPIC_API_KEY", "OPENAI_API_KEY", "DEEPSEEK_API_KEY", "HERMES_CUSTOM_OPENROUTER_API_KEY"):
        monkeypatch.delenv(k, raising=False)


@pytest.mark.parametrize("prov", ["", '  provider: "auto"\n'])
def test_an_openrouter_user_with_the_custom_key_gets_cheap_api(client, monkeypatch, prov):
    """The key is filed as HERMES_CUSTOM_OPENROUTER_API_KEY (how Add a model provider saves it), not OPENROUTER_API_KEY."""
    _clear_keys(monkeypatch)
    (client.env.home / ".env").write_text("HERMES_CUSTOM_OPENROUTER_API_KEY=test-key-or-real\n")
    assert _setup_fix(client, _or_cfg(prov)) == "plangraph hermes setup --preset cheap-api --apply"
    s = steps(get(client))["provider"]
    assert s["ok"] is True and "test-key-or" not in s["say"]


def test_an_openrouter_user_with_an_inline_key_gets_cheap_api(client, monkeypatch):
    _clear_keys(monkeypatch)
    cfg = _or_cfg(extra="    api_key: test-key-inline-key\n")
    assert _setup_fix(client, cfg) == "plangraph hermes setup --preset cheap-api --apply"


def test_a_hosted_entry_without_any_key_stays_subscription_and_unticked(client, monkeypatch):
    _clear_keys(monkeypatch)
    (client.env.home / ".env").write_text("TERMINAL_TIMEOUT=\n")
    from plangraph import getting_started, registry
    (client.env.home / "config.yaml").write_text(_or_cfg())
    assert getting_started._preset(registry._yaml(client.env.home / "config.yaml")) == "subscription"
    st = steps(get(client))
    assert st["provider"]["ok"] is False and st["setup"]["fix"] == ""


def test_a_named_known_provider_with_the_custom_key_is_cheap_api_and_ticks(client, monkeypatch):
    _clear_keys(monkeypatch)
    (client.env.home / ".env").write_text("HERMES_CUSTOM_OPENROUTER_API_KEY=test-key-or-real\n")
    cfg = "model: {default: anthropic/claude-opus-4.6, provider: openrouter}\nkanban:\n  auto_decompose: false\n"
    assert _setup_fix(client, cfg) == "plangraph hermes setup --preset cheap-api --apply"
    assert steps(get(client))["provider"]["ok"] is True
    (client.env.home / ".env").write_text("TERMINAL_TIMEOUT=\n")
    assert steps(get(client))["provider"]["ok"] is False


def test_a_local_server_still_wins_over_a_keyed_hosted_entry_when_provider_is_auto(client, monkeypatch):
    _clear_keys(monkeypatch)
    (client.env.home / ".env").write_text("HERMES_CUSTOM_OPENROUTER_API_KEY=test-key-or-real\n")
    cfg = _or_cfg(extra="  lab:\n    base_url: http://10.0.1.20:8080/v1\n    model: q\n")
    assert _setup_fix(client, cfg) == "plangraph hermes setup --preset local --apply"


def _no_gateway(client):
    (client.env.home / "gateway.pid").unlink()


def test_the_quick_read_runs_no_hermes_command_and_is_flagged(client, monkeypatch):
    from plangraph import registry
    _no_gateway(client)
    registry._GATEWAY_FIX.clear()
    calls = []
    monkeypatch.setattr(registry, "_hermes", lambda *a, **k: calls.append(a) or (_ for _ in ()).throw(AssertionError("asked hermes")))
    doc = client.get("/api/getting-started?quick=true").json()
    assert calls == [] and doc["quick"] is True
    assert [s["id"] for s in doc["steps"]] == IDS
    g = steps(doc)["gateway"]
    assert g["ok"] is False and g["fix"].startswith("hermes gateway ")


def test_a_quick_read_is_never_kept_for_the_full_check(client, monkeypatch):
    from plangraph import registry
    _no_gateway(client)
    registry._GATEWAY_FIX.clear()

    class R:
        returncode, stdout, stderr = 0, "Gateway service is stopped", ""
    monkeypatch.setattr(registry, "_hermes", lambda *a, **k: R())
    assert client.get("/api/getting-started?quick=true").json()["quick"] is True
    full = client.get("/api/getting-started").json()
    assert full["quick"] is False and steps(full)["gateway"]["fix"] == "hermes gateway start"


def test_a_kept_full_answer_is_served_to_a_quick_read(client):
    get(client)                                  # a full check, kept a few seconds
    assert client.get("/api/getting-started?quick=true").json()["quick"] is False


def test_the_gateway_status_question_is_short_and_kept(client, monkeypatch):
    from plangraph import registry
    _no_gateway(client)
    registry._GATEWAY_FIX.clear()
    seen = []

    class R:
        returncode, stdout, stderr = 1, "Gateway service is not installed", ""
    monkeypatch.setattr(registry, "_hermes", lambda *a, **k: seen.append(k) or R())
    assert registry._gateway_fix() == "hermes gateway install" and registry._gateway_fix() == "hermes gateway install"
    assert len(seen) == 1 and seen[0]["timeout"] <= 10
