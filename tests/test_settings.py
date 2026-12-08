"""Settings: one schema, a file, env overrides, and the Hermes adapter's dry run."""
import os

import pytest
import yaml

from plangraph import agent_config, registry, settings


@pytest.fixture
def cfg(tmp_path, monkeypatch):
    p = tmp_path / "config.yaml"
    monkeypatch.setenv("PLANGRAPH_CONFIG", str(p))
    for s in settings.SCHEMA:
        if s.env and s.env != "PLANGRAPH_JOURNAL_DIR":   # conftest points that at a temp dir
            monkeypatch.delenv(s.env, raising=False)
    return p


def test_defaults_without_a_file(cfg):
    e = {x["key"]: x for x in settings.effective()}
    assert e["port"]["value"] == 8470 and e["port"]["source"] == "default"
    assert e["roles.builder"]["value"] == "builder"
    assert settings.role("reviewer") == "reviewer"


def test_save_writes_only_what_differs_and_reports_it(cfg):
    r = settings.save({"plans.parallel": "4", "roles.reviewer": "critic", "port": 8470})
    assert {c["key"] for c in r["changed"]} == {"plans.parallel", "roles.reviewer"}
    d = yaml.safe_load(cfg.read_text())
    assert d == {"plans": {"parallel": 4}, "roles": {"reviewer": "critic"}}
    assert settings.get("plans.parallel") == 4
    settings.save({"plans.parallel": None})
    assert "plans" not in (yaml.safe_load(cfg.read_text()) or {})


def test_one_bad_value_writes_nothing(cfg):
    settings.save({"plans.parallel": 3})
    with pytest.raises(ValueError, match="between 1 and 32"):
        settings.save({"plans.parallel": 99, "roles.reviewer": "x"})
    with pytest.raises(ValueError, match="one of: auto, shadow, off"):
        settings.save({"plans.autonomy": "ask"})
    with pytest.raises(ValueError, match="unknown setting"):
        settings.save({"nope": 1})
    with pytest.raises(ValueError, match="profile name"):
        settings.save({"roles.builder": "my builder; rm"})
    assert settings.get("plans.parallel") == 3 and settings.role("reviewer") == "reviewer"


def test_env_wins_and_says_so(cfg, monkeypatch):
    settings.save({"port": 9000})
    monkeypatch.setenv("PLANGRAPH_PORT", "9100")
    e = {x["key"]: x for x in settings.effective()}
    assert e["port"]["value"] == 9100 and e["port"]["source"] == "env"
    r = settings.save({"port": 9200})
    assert r["shadowed"] == ["port"]


def test_plan_frontmatter_beats_settings(cfg):
    settings.save({"roles.reviewer": "critic"})
    assert settings.role("reviewer", {"reviewer": "opus"}) == "opus"
    assert settings.role("reviewer", {}) == "critic"


def test_parallel_cap_reads_settings(cfg):
    from plangraph import factory
    settings.save({"limits.parallel_max": 3, "plans.parallel": 2})
    assert factory.parallel_cap({"parallel": 10}) == 3
    assert factory.parallel_cap({}) == 2


def test_schema_has_help_for_everything():
    for s in settings.SCHEMA:
        assert s.label and len(s.help) > 15, s.key
        assert s.section in settings.SECTIONS
        if s.type == "choice":
            assert s.default in s.choices


# ---- Hermes adapter (files only; no hermes command is run) ---------------------------------------------------
@pytest.fixture
def hermes_home(tmp_path, monkeypatch, cfg):
    home = tmp_path / "hermes"
    (home / "profiles" / "builder").mkdir(parents=True)
    (home / "config.yaml").write_text("model: {default: m1, provider: local}\nproviders:\n  local: {base_url: 'http://127.0.0.1:8080/v1', model: m1}\n")
    (home / "profiles" / "builder" / "config.yaml").write_text("model: {default: m1, provider: local}\n")
    monkeypatch.setattr(registry, "HERMES", home)
    monkeypatch.setattr(agent_config, "_hermes", lambda *a, **k: pytest.fail(f"ran hermes {a}"))
    return home


def test_dry_run_names_every_step(hermes_home):
    steps = agent_config.plan({"builder": {"model": "m2", "provider": "local"}, "reviewer": {"model": "big", "provider": "openrouter"}})
    says = [s["say"] for s in steps]
    assert "switch 'builder' from m1 to m2 on local" in says
    assert "create profile 'reviewer' running big on openrouter" in says
    with pytest.raises(agent_config.ConfigError, match="pick a model"):
        agent_config.plan({"planner": {}})
    with pytest.raises(agent_config.ConfigError, match="can't be a role profile"):
        agent_config.plan({"builder": {"profile": "default"}})


def test_describe_reports_missing_profiles_in_plain_words(hermes_home, monkeypatch):
    monkeypatch.setattr(registry, "hermes_available", lambda: True)
    d = agent_config.describe()
    roles = {r["role"]: r for r in d["roles"]}
    assert roles["builder"]["exists"] and roles["builder"]["model"] == "m1"
    assert "profile 'reviewer' doesn't exist yet" in roles["reviewer"]["notes"]
    assert roles["reviewer_light"]["ok"]     # optional and unset
    assert any("check plugin" in n["say"] for n in d["notes"])


def test_add_local_refuses_a_bad_address(hermes_home):
    with pytest.raises(agent_config.ConfigError, match="starts with http"):
        agent_config.add_local("lab", "10.0.0.5:8080")
    with pytest.raises(agent_config.ConfigError, match="nothing answered"):
        agent_config.add_local("lab", "http://127.0.0.1:9")


def test_save_key_never_journals_the_key(hermes_home, monkeypatch, tmp_path):
    from plangraph import journal
    seen = []
    monkeypatch.setattr(agent_config, "_gateway_call", lambda m, p: seen.append((m, p)) or {"provider": {"authenticated": True}})
    agent_config.save_key("deepseek", "test-key-or-SECRETSECRET")
    assert seen[-1][0] == "model.save_key"
    jdir = os.environ["PLANGRAPH_JOURNAL_DIR"]
    for d, _dirs, files in os.walk(jdir):
        for f in files:
            assert "SECRETSECRET" not in open(os.path.join(d, f), errors="replace").read()


def test_a_provider_whose_default_model_is_also_in_models_lists_it_once(hermes_home, monkeypatch):
    """Config fallback (gateway down): `model: m1` plus `models: {m1: {}}` is one model, not "2 models"."""
    (hermes_home / "config.yaml").write_text(
        "custom_providers:\n  - name: lan\n    base_url: http://127.0.0.1:8080/v1\n    model: m1\n    models: {m1: {}}\n")
    monkeypatch.setattr(agent_config, "_CACHE", {})
    monkeypatch.setattr(agent_config, "_gateway_call", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("down")))
    (p,) = agent_config.providers(refresh=True)
    assert p["models"] == ["m1"]


def test_providers_asks_the_gateway_for_the_whole_catalogue_and_marks_unkeyed_ones_not_ready(hermes_home, monkeypatch):
    seen = []
    cat = {"providers": [{"slug": "openrouter", "name": "OpenRouter", "models": ["a/b"], "authenticated": False},
                         {"slug": "deepseek", "name": "DeepSeek", "models": ["c"], "authenticated": True}]}
    monkeypatch.setattr(agent_config, "_CACHE", {})
    monkeypatch.setattr(agent_config, "_gateway_call", lambda m, p, *a, **k: seen.append((m, p)) or cat)
    got = {p["id"]: p for p in agent_config.providers(refresh=True)}
    assert seen == [("model.options", {"refresh": True, "include_unconfigured": True})]
    assert got["openrouter"]["ready"] is False and got["deepseek"]["ready"] is True
    assert agent_config.gateway_state() == {"up": True, "say": "", "fix": ""}


def test_with_the_gateway_down_the_state_says_so_with_the_command(hermes_home, monkeypatch):
    monkeypatch.setattr(agent_config, "_CACHE", {})
    monkeypatch.setattr(registry, "hermes_available", lambda: True)
    monkeypatch.setattr(agent_config, "_gateway_call", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("down")))
    agent_config.providers(refresh=True)
    gw = agent_config.gateway_state()
    assert gw["up"] is False and gw["fix"] == "hermes gateway install" and "login session" in gw["say"]


def test_the_providers_route_carries_the_gateway_state(hermes_home, monkeypatch):
    from fastapi.testclient import TestClient
    from plangraph import api
    monkeypatch.setattr(agent_config, "_CACHE", {})
    monkeypatch.setattr(agent_config, "_gateway_call", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("down")))
    j = TestClient(api.app, client=("127.0.0.1", 50000)).get("/api/settings/providers?refresh=true").json()
    assert j["gateway"]["up"] is False and isinstance(j["providers"], list)


def test_no_gateway_process_means_no_wait_for_the_attach_timeout(hermes_home, monkeypatch):
    """`hermes gateway attach` takes its whole timeout to fail when nothing runs; the pid file says so at once."""
    monkeypatch.setattr(registry, "_gateway_pid", lambda home: None)
    called = []
    monkeypatch.setattr("plangraph.hermes_gateway.grant", lambda *a, **k: called.append(1) or {})
    with pytest.raises(agent_config.ConfigError, match="isn't running"):
        agent_config._gateway_call("model.options", {})
    assert called == []
