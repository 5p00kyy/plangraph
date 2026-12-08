"""Settings > Add a model provider > A hosted provider: which catalogue rows take a key and by which route.
The gateway and the hermes command are faked; a dummy key must never be on a command line, in the journal or in a reply."""
import json
import os

import pytest
import yaml

from plangraph import agent_config, getting_started, registry

KEY = "test-key-or-v1-DUMMYDUMMYSECRET"

# what Hermes's catalogue says (include_unconfigured): a registry key provider, OpenRouter (not in Hermes's registry:
# no key_env), a sign-in provider, a cloud-SDK provider, and the catch-all `custom`
CATALOGUE = {"providers": [
    {"slug": "openrouter", "name": "OpenRouter", "models": [], "authenticated": False, "auth_type": "api_key", "key_env": ""},
    {"slug": "deepseek", "name": "DeepSeek", "models": [], "authenticated": False, "auth_type": "api_key", "key_env": "DEEPSEEK_API_KEY"},
    {"slug": "nous", "name": "Nous Portal", "models": [], "authenticated": False, "auth_type": "oauth_device_code", "key_env": ""},
    {"slug": "bedrock", "name": "AWS Bedrock", "models": [], "authenticated": False, "auth_type": "aws_sdk", "key_env": ""},
    {"slug": "custom", "name": "custom", "models": [], "authenticated": False, "auth_type": "api_key", "key_env": ""},
    {"slug": "anthropic", "name": "Anthropic", "models": ["claude-x"], "authenticated": True},
]}


MODELS = ["a/small", "anthropic/claude-sonnet-5.5"]


@pytest.fixture
def api(monkeypatch):
    """The hosted API, faked at the two places plangraph asks it (its /key check and its /models list), so the real
    address (not a local one) is what lands in the config. Only KEY is a good key."""
    asked = []

    def probe(url, key="", timeout=8):
        asked.append(("models", url))
        return {"ok": True, "state": "reachable", "models": MODELS, "url": url, "say": "ok"}

    def rejected(url, key):
        asked.append(("key", url))
        return "" if key == KEY else f"{url} rejected that key (401). Check it and paste it again."
    monkeypatch.setattr(agent_config, "probe", probe)
    monkeypatch.setattr(agent_config, "_key_rejected", rejected)
    return asked


@pytest.fixture
def env(tmp_path, monkeypatch, api):
    home = tmp_path / "hermes"
    home.mkdir()
    (home / "config.yaml").write_text("model: {default: auto, provider: auto}\nkanban: {auto_decompose: false}\n")
    monkeypatch.setattr(registry, "HERMES", home)
    monkeypatch.setenv("PLANGRAPH_CONFIG", str(tmp_path / "pg.yaml"))
    for k in ("OPENROUTER_API_KEY", "HERMES_CUSTOM_OPENROUTER_API_KEY"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setattr(agent_config, "_CACHE", {})
    argv, gateway = [], []

    def hermes(*args, timeout=60):
        """`hermes config set K V --force` for real, into config.yaml: what the CLI would have written."""
        argv.append(list(args))
        if args[:2] == ("config", "set"):
            cfgp = home / "config.yaml"
            data = yaml.safe_load(cfgp.read_text()) or {}
            node = data
            *path, last = args[2].split(".")
            for part in path:
                node = node.setdefault(part, {})
            node[last] = yaml.safe_load(args[3]) if args[3] in ("true", "false") else args[3]
            cfgp.write_text(yaml.safe_dump(data, sort_keys=False))
        class R: returncode, stdout, stderr = 0, "ok", ""
        return R()
    monkeypatch.setattr(agent_config, "_hermes", hermes)
    answers = {"save_key": {"provider": {"authenticated": True}}}

    def gw(method, params, timeout=30):
        gateway.append((method, dict(params)))
        if method == "model.options":
            return CATALOGUE
        if method == "model.save_key":
            slug = params["slug"]
            if slug == "openrouter":       # Hermes v0.23: not in its registry
                raise agent_config.GatewayRefused(f"Hermes refused model.save_key: unknown provider: {slug}", 4002)
            if slug in ("nous", "bedrock"):
                raise agent_config.GatewayRefused("Hermes refused model.save_key: uses oauth auth", 4003)
            return answers["save_key"]
        raise agent_config.ConfigError("the Hermes gateway isn't running")
    monkeypatch.setattr(agent_config, "_gateway_call", gw)
    return type("E", (), {"home": home, "argv": argv, "gateway": gateway, "tmp": tmp_path})()


def _rows(env):
    return {p["id"]: p for p in agent_config.providers(refresh=True)}


# ------------------------------------------------------------------ the catalogue says how, up front
def test_each_catalogue_row_says_how_a_key_is_taken(env):
    rows = _rows(env)
    assert (rows["deepseek"]["how"], rows["deepseek"]["why"]) == ("gateway", "")
    assert (rows["openrouter"]["how"], rows["openrouter"]["why"]) == ("server", "")
    assert rows["nous"]["how"] == "" and "oauth_device_code" in rows["nous"]["why"] and "hermes model" in rows["nous"]["why"]
    assert rows["bedrock"]["how"] == "" and "aws_sdk" in rows["bedrock"]["why"]
    assert rows["custom"]["how"] == "" and rows["custom"]["why"] == ""      # no key slot, no address: the server form covers it
    assert rows["anthropic"]["how"] == "gateway"                              # already keyed rows carry no hints: re-keyable


# ------------------------------------------------------------------ OpenRouter: the 4002 route
def test_openrouter_is_added_like_a_server_and_the_key_is_never_on_a_command_line(env, api):
    r = agent_config.save_key("openrouter", KEY)
    assert r["provider"] == "openrouter" and r["ready"] is True
    assert not any(m == "model.save_key" for m, _p in env.gateway)            # nothing to refuse: the route is chosen first
    assert not any(KEY in a for c in env.argv for a in c), env.argv
    cfg = yaml.safe_load((env.home / "config.yaml").read_text())
    ent = cfg["providers"]["openrouter"]
    assert ent["base_url"] == "https://openrouter.ai/api/v1" and ent["key_env"] == "HERMES_CUSTOM_OPENROUTER_API_KEY"
    assert ent["model"] == "anthropic/claude-sonnet-5.5"                      # the table's reviewer model, listed by the API
    assert KEY not in (env.home / "config.yaml").read_text()
    assert api[0] == ("key", "https://openrouter.ai/api/v1") and {u for _k, u in api} == {"https://openrouter.ai/api/v1"}   # the key is checked first
    envf = env.home / ".env"
    assert envf.read_text() == f"HERMES_CUSTOM_OPENROUTER_API_KEY={KEY}\n" and (envf.stat().st_mode & 0o777) == 0o600


def test_a_gateway_answer_of_4002_for_openrouter_falls_back_even_if_the_row_was_not_read(env, monkeypatch):
    """Whatever the catalogue said, 4002 for a provider with a known address ends in the server route."""
    monkeypatch.setattr(agent_config, "_route", lambda p: ("gateway", ""))
    r = agent_config.save_key("openrouter", KEY)
    assert r["ready"] is True and any(m == "model.save_key" for m, _p in env.gateway)
    assert yaml.safe_load((env.home / "config.yaml").read_text())["providers"]["openrouter"]["key_env"]
    assert not any(KEY in a for c in env.argv for a in c)


def test_after_adding_openrouter_the_getting_started_step_ticks_and_the_preset_is_cheap_api(env):
    agent_config.save_key("openrouter", KEY)
    assert getting_started._provider()["ok"] is True
    assert getting_started._preset(registry._yaml(env.home / "config.yaml")) == "cheap-api"


def test_cheap_api_setup_gives_the_profiles_a_working_openrouter_model_and_the_key(env, tmp_path, monkeypatch):
    from plangraph import overlays
    monkeypatch.setattr(overlays, "HERMES", env.home)
    agent_config.save_key("openrouter", KEY)
    acts = registry.setup("cheap-api", apply=True)
    assert not [a for a in acts if a["state"] == "problem"], acts
    for role in ("builder", "reviewer", "planner"):
        cfg = yaml.safe_load((env.home / "profiles" / f"plangraph-{role}" / "config.yaml").read_text()) if (
            env.home / "profiles" / f"plangraph-{role}").exists() else yaml.safe_load((env.home / "profiles" / role / "config.yaml").read_text())
        assert cfg["model"]["provider"] == "openrouter" and cfg["model"]["default"]
        assert cfg["providers"]["openrouter"]["key_env"] == "HERMES_CUSTOM_OPENROUTER_API_KEY"
        assert "HERMES_CUSTOM_OPENROUTER_API_KEY=" in (env.home / "profiles" / (
            f"plangraph-{role}" if (env.home / "profiles" / f"plangraph-{role}").exists() else role) / ".env").read_text()


def test_a_wrong_openrouter_key_is_refused_before_anything_is_written(env):
    with pytest.raises(agent_config.ConfigError, match="rejected that key") as e:
        agent_config.save_key("openrouter", "test-key-or-v1-wrongwrongwrong")
    assert "wrongwrongwrong" not in str(e.value)
    assert env.argv == [] and not (env.home / ".env").exists()


def test_the_plan_for_openrouter_says_it_is_added_like_a_server(env):
    says = [s["say"] for s in agent_config.plan_key("openrouter")]
    assert any("add OpenRouter to Hermes as the provider 'openrouter'" in s for s in says)
    assert any("HERMES_CUSTOM_OPENROUTER_API_KEY" in s for s in says) and KEY not in " ".join(says)


def test_the_key_is_not_journaled_or_returned_on_the_openrouter_route(env):
    r = agent_config.save_key("openrouter", KEY)
    assert KEY not in json.dumps(r)
    jdir = os.environ["PLANGRAPH_JOURNAL_DIR"]
    for d, _x, files in os.walk(jdir):
        for f in files:
            assert "DUMMYSECRET" not in open(os.path.join(d, f), errors="replace").read()


def test_a_key_with_a_quote_or_space_is_refused_and_not_written(env):
    with pytest.raises(agent_config.ConfigError, match="spaces, quotes"):
        agent_config.save_key("openrouter", "test-key-or-v1-has space inside")
    assert not (env.home / ".env").exists()


def test_a_second_key_replaces_the_first_and_leaves_other_lines(env):
    (env.home / ".env").write_text("OTHER=1\nHERMES_CUSTOM_OPENROUTER_API_KEY=old-old-old-old\n")
    os.chmod(env.home / ".env", 0o640)
    agent_config.save_key("openrouter", KEY)
    lines = (env.home / ".env").read_text().splitlines()
    assert lines == ["OTHER=1", f"HERMES_CUSTOM_OPENROUTER_API_KEY={KEY}"]
    assert ((env.home / ".env").stat().st_mode & 0o777) == 0o640              # an existing file keeps its mode


# ------------------------------------------------------------------ a registry provider still goes through the gateway
def test_a_registry_provider_still_uses_model_save_key(env):
    r = agent_config.save_key("deepseek", KEY)
    assert r == {"provider": "deepseek", "ready": True}
    assert ("model.save_key", {"slug": "deepseek", "api_key": KEY}) in env.gateway
    assert env.argv == [] and not (env.home / ".env").exists()


# ------------------------------------------------------------------ providers that cannot take a key are refused up front
@pytest.mark.parametrize("slug", ["nous", "bedrock"])
def test_a_sign_in_provider_is_refused_with_hermes_reason_before_the_key_goes_anywhere(env, slug):
    with pytest.raises(agent_config.ConfigError, match="hermes model") as e:
        agent_config.save_key(slug, KEY)
    assert KEY not in str(e.value)
    assert not any(m == "model.save_key" for m, _p in env.gateway)
    with pytest.raises(agent_config.ConfigError, match="hermes model"):
        agent_config.plan_key(slug)


def test_a_gateway_refusal_never_echoes_the_key(env, monkeypatch):
    def gw(method, params, timeout=30):
        if method == "model.options":
            return CATALOGUE
        raise agent_config.GatewayRefused(f"Hermes refused model.save_key: bad {params['api_key']}", 4005)
    monkeypatch.setattr(agent_config, "_gateway_call", gw)
    with pytest.raises(agent_config.ConfigError) as e:
        agent_config.save_key("deepseek", KEY)
    assert KEY not in str(e.value)


def test_the_api_route_gives_plain_errors_and_never_the_key(env):
    from fastapi.testclient import TestClient
    from plangraph import api as papi
    c = TestClient(papi.app, client=("127.0.0.1", 50000))
    h = {"Origin": "http://127.0.0.1:8000", "Host": "127.0.0.1:8000"}
    r = c.post("/api/settings/provider", json={"provider": "nous", "key": KEY}, headers=h)
    assert r.status_code == 400 and "hermes model" in r.text and KEY not in r.text
    r = c.post("/api/settings/provider", json={"provider": "openrouter", "key": KEY, "dry_run": True}, headers=h)
    assert r.status_code == 200 and KEY not in r.text and len(r.json()["steps"]) == 3
    r = c.post("/api/settings/provider", json={"provider": "openrouter", "key": KEY}, headers=h)
    assert r.status_code == 200 and r.json()["ready"] is True and KEY not in r.text
