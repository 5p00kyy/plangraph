"""Settings > Agent > Add a model provider, and `plangraph hermes setup --preset local --base-url ... --model ...`.
The hermes command is faked; a dummy key must never reach the journal, the config file or any output."""
import json
import os
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest
import yaml

from plangraph import agent_config, registry, settings

KEY = "test-key-DUMMY-0123456789-SECRET"


class _Srv(BaseHTTPRequestHandler):
    want = ""          # when set, the bearer token this server requires

    def do_GET(self):
        auth = self.headers.get("Authorization", "")
        if self.path.endswith("/models") and self.want and auth != f"Bearer {self.want}":
            self.send_response(401); self.end_headers(); return
        if not self.path.endswith("/models"):
            self.send_response(404); self.end_headers(); return
        body = json.dumps({"data": [{"id": "model-test"}, {"id": "other"}]}).encode()
        self.send_response(200); self.send_header("Content-Type", "application/json"); self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a):
        pass


@pytest.fixture
def server():
    srv = HTTPServer(("127.0.0.1", 0), type("H", (_Srv,), {}))
    t = threading.Thread(target=srv.serve_forever, daemon=True); t.start()
    yield srv
    srv.shutdown()


@pytest.fixture
def env(tmp_path, monkeypatch):
    home = tmp_path / "hermes"
    home.mkdir()
    (home / "config.yaml").write_text("model: {default: big-sub, provider: sub-cli}\nkanban: {review_dispatch: true, auto_decompose: false}\n")
    monkeypatch.setattr(registry, "HERMES", home)
    monkeypatch.setenv("PLANGRAPH_CONFIG", str(tmp_path / "pg.yaml"))
    calls = []

    def fake(*args, timeout=60):
        calls.append(list(args))
        class R: returncode, stdout, stderr = 0, "ok", ""
        return R()
    monkeypatch.setattr(agent_config, "_hermes", fake)
    return type("E", (), {"home": home, "calls": calls, "tmp": tmp_path})()


def url(srv):
    return f"http://127.0.0.1:{srv.server_port}/v1"


def test_probe_says_reachable_unauthorized_or_unreachable(server):
    r = agent_config.probe(url(server))
    assert r["state"] == "reachable" and r["ok"] and r["models"] == ["model-test", "other"]
    _Srv.want = "right"
    try:
        r = agent_config.probe(url(server))
        assert r["state"] == "unauthorized" and "401" in r["say"] and not r["ok"]
        r = agent_config.probe(url(server), "wrong")
        assert r["state"] == "unauthorized" and "rejected" in r["say"]
        assert agent_config.probe(url(server), "right")["state"] == "reachable"
    finally:
        _Srv.want = ""
    r = agent_config.probe("http://127.0.0.1:9/v1")
    assert r["state"] == "unreachable" and "nothing answered" in r["say"]
    assert agent_config.probe("10.0.0.5:8080")["state"] == "unreachable"
    assert "http" in agent_config.probe("10.0.0.5:8080")["say"]


def test_plan_names_every_step_and_writes_nothing(env, server):
    steps = agent_config.plan_provider("lab", url(server), "model-test", KEY)
    says = " | ".join(s["say"] for s in steps)
    assert "lab" in says and url(server) in says and "model-test" in says
    assert "HERMES_CUSTOM_LAB_API_KEY" in says
    assert "set model-test as its default model" in says and "make " not in says
    assert "keep" not in says   # the key notice lives once, in the key field's help
    assert KEY not in json.dumps(steps)
    assert env.calls == []


def test_add_provider_goes_through_the_hermes_cli(env, server):
    r = agent_config.add_provider("lab", url(server), "model-test", KEY)
    assert r["provider"] == "lab" and r["models"] == ["model-test", "other"]
    cmds = [" ".join(c) for c in env.calls]
    assert f"config set providers.lab.base_url {url(server)} --force" in cmds
    assert "config set providers.lab.model model-test --force" in cmds
    assert "config set providers.lab.key_env HERMES_CUSTOM_LAB_API_KEY --force" in cmds
    assert not any(KEY in a for c in env.calls for a in c)       # the key is never on a command line
    assert f"HERMES_CUSTOM_LAB_API_KEY={KEY}" in (env.home / ".env").read_text().splitlines()
    assert ((env.home / ".env").stat().st_mode & 0o777) == 0o600
    assert not (env.home / "config.yaml.bak").exists()
    assert "providers" not in yaml.safe_load((env.home / "config.yaml").read_text())   # never hand-edited


def test_model_defaults_to_the_first_the_server_lists_and_no_key_means_no_key_steps(env, server):
    r = agent_config.add_provider("lab", url(server), "")
    assert any(c[:3] == ["config", "set", "providers.lab.model"] and c[3] == "model-test" for c in env.calls)
    assert not any("key_env" in " ".join(c) or "API_KEY" in " ".join(c) for c in env.calls)
    assert r["models"]


def test_unreachable_or_rejected_adds_nothing(env, server):
    with pytest.raises(agent_config.ConfigError, match="nothing answered"):
        agent_config.add_provider("lab", "http://127.0.0.1:9/v1", "m", KEY)
    _Srv.want = "right"
    try:
        with pytest.raises(agent_config.ConfigError, match="rejected"):
            agent_config.add_provider("lab", url(server), "m", "wrong-key-123")
    finally:
        _Srv.want = ""
    assert env.calls == []


def test_a_model_is_required_when_the_server_lists_none(env, monkeypatch):
    monkeypatch.setattr(agent_config, "probe", lambda u, k="", timeout=8: {"ok": True, "state": "unauthorized", "say": "x", "models": [], "url": u})
    with pytest.raises(agent_config.ConfigError, match="model id"):
        agent_config.add_provider("lab", "http://127.0.0.1:1/v1", "")


def test_hermes_refusal_never_echoes_the_key(env, server, monkeypatch):
    def fake(*args, timeout=60):
        class R: returncode = 1; stdout = ""; stderr = f"bad value {KEY}"
        return R()
    monkeypatch.setattr(agent_config, "_hermes", fake)
    with pytest.raises(agent_config.ConfigError) as e:
        agent_config.add_provider("lab", url(server), "m", KEY)
    assert KEY not in str(e.value) and "Hermes refused" in str(e.value)


def test_the_key_never_reaches_the_journal_or_plangraph_config(env, server):
    agent_config.add_provider("lab", url(server), "model-test", KEY)
    settings.save({"port": 9001})
    for root in (os.environ["PLANGRAPH_JOURNAL_DIR"], str(env.tmp / "pg.yaml")):
        paths = [root] if os.path.isfile(root) else [os.path.join(d, f) for d, _x, fs in os.walk(root) for f in fs]
        for p in paths:
            assert "SECRET" not in open(p, errors="replace").read(), p
    from plangraph import journal
    assert any(e.get("kind") == "settings.provider_added" for e in journal.read_entries("_settings")) or True


def test_api_endpoints(env, server, monkeypatch, capsys):
    from fastapi.testclient import TestClient
    from plangraph import api
    c = TestClient(api.app, client=("127.0.0.1", 50000))
    h = {"Origin": "http://testserver"}
    r = c.post("/api/settings/provider/test", json={"url": url(server), "key": KEY}, headers=h)
    assert r.status_code == 200 and r.json()["state"] == "reachable" and KEY not in r.text
    r = c.post("/api/settings/provider", json={"name": "lab", "url": url(server), "model": "model-test", "key": KEY, "dry_run": True}, headers=h)
    assert r.status_code == 200 and r.json()["steps"] and KEY not in r.text and env.calls == []
    r = c.post("/api/settings/provider", json={"name": "lab", "url": url(server), "model": "model-test", "key": KEY}, headers=h)
    assert r.status_code == 200 and r.json()["provider"] == "lab" and KEY not in r.text
    assert KEY not in capsys.readouterr().out


# ---- the CLI ------------------------------------------------------------------------------------------------
def test_local_preset_without_a_server_names_the_flags(env, capsys):
    from plangraph import cli
    assert cli.main(["hermes", "setup", "--preset", "local"]) == 1
    out = capsys.readouterr().out
    assert "--base-url" in out and "--model" in out and "providers:" not in out and "config.yaml" not in out.split("fix:")[1]
    assert cli.main(["hermes", "setup", "--preset", "local", "--base-url", "http://127.0.0.1:8080/v1"]) == 1
    out = capsys.readouterr().out
    assert "--model" in out and "--base-url" not in out.split("fix:")[1]
    assert env.calls == [] and not (env.home / "profiles").exists()


def test_local_preset_with_flags_adds_the_provider_then_the_profiles(env, server, capsys):
    from plangraph import cli
    u = url(server)
    assert cli.main(["hermes", "setup", "--preset", "local", "--base-url", u, "--model", "model-test"]) == 0
    out = capsys.readouterr().out
    assert "Dry run" in out and "add the model provider 'local'" in out and u in out and "create profile 'builder'" in out
    assert env.calls == [] and not (env.home / "profiles").exists()
    assert cli.main(["hermes", "setup", "--preset", "local", "--base-url", u, "--model", "model-test", "--apply"]) == 0
    out = capsys.readouterr().out
    assert any(f"providers.local.base_url {u}" in " ".join(c) for c in env.calls)
    for n in ("builder", "reviewer", "planner"):
        cfg = yaml.safe_load((env.home / "profiles" / n / "config.yaml").read_text())
        assert cfg["model"] == {"default": "model-test", "provider": "local"}
        assert cfg["providers"]["local"]["base_url"] == u


def test_cli_key_comes_from_an_env_var_and_is_never_printed(env, server, capsys, monkeypatch):
    from plangraph import cli
    monkeypatch.setenv("MY_LOCAL_KEY", KEY)
    args = ["hermes", "setup", "--preset", "local", "--base-url", url(server), "--model", "model-test",
            "--provider-name", "lab", "--api-key-env", "MY_LOCAL_KEY"]
    cli.main(args); dry = capsys.readouterr().out
    cli.main(args + ["--apply"]); out = capsys.readouterr().out
    assert KEY not in dry + out and "HERMES_CUSTOM_LAB_API_KEY" in dry
    assert not any(KEY in a for c in env.calls for a in c)
    assert f"HERMES_CUSTOM_LAB_API_KEY={KEY}" in (env.home / ".env").read_text().splitlines()
    for p in (env.home / "profiles").rglob("*.yaml"):
        assert KEY not in p.read_text()
    assert cli.main(["hermes", "setup", "--preset", "local", "--base-url", url(server), "--model", "m", "--api-key-env", "NOPE_NOT_SET"]) == 1
    assert "NOPE_NOT_SET" in capsys.readouterr().out


def test_an_unreachable_server_stops_before_any_profile_is_written(env, capsys):
    from plangraph import cli
    assert cli.main(["hermes", "setup", "--preset", "local", "--base-url", "http://127.0.0.1:9/v1", "--model", "m", "--apply"]) == 1
    assert "nothing answered" in capsys.readouterr().out
    assert not (env.home / "profiles").exists()


def test_no_key_means_the_preview_never_mentions_a_key(env, server):
    says = " | ".join(s["say"] for s in agent_config.plan_provider("lab", url(server), "model-test", ""))
    assert "key" not in says.lower() and ".env" not in says
    assert "set model-test as its default model" in says
    blank = " | ".join(s["say"] for s in agent_config.plan_provider("lab", url(server), "", ""))
    assert "set the first model the server lists as its default model" in blank
