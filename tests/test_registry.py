"""Dispatch preflight and worker registry. No real Kanban card is ever created: dispatch._hermes is faked."""
import json
import shutil
from pathlib import Path

import pytest

FIX = Path(__file__).parent / "fixtures" / "vault"
P = "Projects/Demo/Plan.md"


def _cfg(path: Path, text: str):
    path.mkdir(parents=True, exist_ok=True)
    (path / "config.yaml").write_text(text)


def _skill(home: Path, cat: str, name: str):
    d = home / "skills" / cat / name
    d.mkdir(parents=True)
    (d / "SKILL.md").write_text(f"---\nname: {name}\ndescription: x\n---\nbody\n")


@pytest.fixture()
def env(tmp_path, monkeypatch):
    home = tmp_path / "hermes"
    _cfg(home, """
model: {default: big-model, provider: cloud, base_url: https://example.invalid/SECRET}
fallback_providers: [{provider: other, model: fallback-model}]
""")
    _cfg(home / "profiles" / "builder", """
model:
  default: local-model
  provider: lan
  aliases: {fast: lan/local-fast}
providers:
  lan: {api: "http://192.0.2.5:8092/v1", base_url: "http://192.0.2.5:8092/v1", key_env: SECRET_KEY,
        model: local-model, models: {local-model: {}, local-fast: {}}}
fallback_providers: []
""")
    _cfg(home / "profiles" / "reviewer", """
model: {default: "big-model[1m]", provider: cloud}
fallback_providers: []
""")
    _cfg(home / "profiles" / "pooled", """
model: {default: local-model, provider: lan}
providers:
  lan: {base_url: "http://10.0.0.2:1/v1", model: local-model}
fallback_providers: [{provider: cloud, model: big-model}]
""")
    _skill(home / "profiles" / "builder", "dev", "tdd")
    _skill(home / "profiles" / "reviewer", "dev", "review")
    for b in ("plans", "_archived"):
        (home / "kanban" / "boards" / b).mkdir(parents=True)
    v = tmp_path / "vault"
    shutil.copytree(FIX, v)
    from plangraph import dispatch, overlays, registry, service
    monkeypatch.setattr(registry, "HERMES", home)
    monkeypatch.setattr(overlays, "HERMES", home)
    monkeypatch.setattr(service, "VAULT", v)
    calls = []

    def fake(*args, timeout=60, input=None):
        calls.append(list(args))
        n = len(calls)
        return type("R", (), {"returncode": 0, "stdout": json.dumps({"id": f"t_{n:08x}"}), "stderr": ""})()

    monkeypatch.setattr(dispatch, "_hermes", fake)
    return type("E", (), {"calls": calls, "home": home, "dispatch": staticmethod(dispatch.dispatch),
                          "registry": registry})


def go(env, assignee="reviewer", **kw):
    kw.setdefault("nodes", ["api", "shared-model"])
    return env.dispatch(P, "plans", assignee, dry_run=False, **kw)


def test_valid_dispatch_creates_cards(env):
    r = go(env, model="big-model", skills=["review"])
    assert not r["errors"] and len(r["created"]) == 2
    args = env.calls[0]
    assert "--assignee" in args and "--model" in args and ["--skill", "review"] == args[args.index("--skill"):][:2]
    # no lane chaining
    assert all(c["parents"] == [] for c in r["created"])


def test_unknown_assignee_refused(env):
    r = go(env, assignee="ghost")
    assert env.calls == [] and r["created"] == [] and "unknown assignee" in r["errors"][0]["error"]


def test_unrunnable_model_refused(env):
    r = go(env, assignee="builder", model="big-model")
    assert env.calls == [] and "can't run big-model" in r["errors"][0]["error"]
    r = go(env, assignee="reviewer", model="big-model", provider="lan")
    assert env.calls == [] and r["errors"]


def test_model_matching(env):
    reg = env.registry
    b = reg.load_profile("builder")
    assert b.runs("local-fast", "lan") and b.runs("fast") and b.runs("lan/local-model") and not b.runs("local-model", "cloud")
    assert reg.load_profile("reviewer").runs("big-model")           # [1m] suffix ignored
    assert reg.load_profile("default").runs("fallback-model", "other")  # fallback_providers count
    assert {"provider": "lan", "model": "local-fast"} in reg.models_for("builder")
    assert reg.models_for("ghost") == []


def test_unknown_skill_refused(env):
    r = go(env, assignee="builder", skills=["tdd", "nope"])
    assert env.calls == [] and "nope" in r["errors"][0]["error"] and "tdd" not in r["errors"][0]["error"]
    assert go(env, assignee="builder", skills=["review"])["errors"]  # reviewer's skill, not builder's


def test_unknown_board_refused(env):
    for bad in ("nope", "_archived"):
        r = env.dispatch(P, bad, "reviewer", nodes=["api"], dry_run=False)
        assert env.calls == [] and "unknown board" in r["errors"][0]["error"]


def test_dry_run_reports_same_errors(env):
    r = env.dispatch(P, "nope", "ghost", nodes=["api"], model="x", dry_run=True)
    assert r["dry_run"] and r["cards"] == [] and env.calls == []
    assert len(r["errors"]) == 2  # board + assignee
    ok = env.dispatch(P, "plans", "reviewer", nodes=["api"], dry_run=True)
    assert ok["errors"] == [] and ok["cards"]


@pytest.mark.parametrize("who", ["builder", "reviewer", "pooled"])
def test_dispatch_never_chains_cards_into_lanes(env, who):
    # a local single-server builder used to be a serial lane; now Hermes's own cap is the only limit
    r = go(env, assignee=who, nodes=["api", "shared-model"])
    assert len(r["created"]) == 2 and all(c["parents"] == [] for c in r["created"])
    assert not any("--parent" in c for c in env.calls)


def test_dry_run_reports_no_serial_or_lanes(env):
    dry = env.dispatch(P, "plans", "builder", nodes=["api", "shared-model"], dry_run=True)
    assert "serial" not in dry and "lanes" not in dry


def test_real_plan_parents_are_kept_and_nothing_else_is_added(env):
    r = go(env, assignee="builder", nodes=["build"])
    assert len(r["created"]) >= 2
    ids = {c["card"] for c in r["created"]}
    for c in r["created"]:  # only real needs:: edges, each parent a card of this batch, no duplicates
        assert set(c["parents"]) <= ids and len(c["parents"]) == len(set(c["parents"]))
    assert len(r["created"][0]["parents"]) == 0


def test_workers_file_is_no_longer_read(env, tmp_path, monkeypatch):
    f = tmp_path / "w.yaml"
    f.write_text("profiles:\n  reviewer: {concurrency: 1, models: ['extra/extra-model']}\n")
    monkeypatch.setenv("PLANGRAPH_WORKERS", str(f))
    assert not hasattr(env.registry, "WORKERS_FILE") and not hasattr(env.registry, "concurrency_for")
    assert not env.registry.load_profile("reviewer").runs("extra-model", "extra")  # models: override is gone too
    r = go(env, assignee="reviewer")
    assert all(c["parents"] == [] for c in r["created"])


def test_no_secrets_in_registry(env):
    text = repr([env.registry.models_for(n) for n in env.registry.profile_names()])
    assert "SECRET" not in text and "192.168" not in text
