"""A plan can name its builder model: `builder_model:`/`builder_provider:` frontmatter pins every card,
a node's `model::` routes one node, and a model the profile can't run is refused before anything is created.

Model ids carry a vendor prefix (`deepseek/deepseek-v4.1-flash-1017` is one model on openrouter), so a
`provider/model` pin is only split when the leading segment is a provider the profile declares.
"""
import json
import shutil
from pathlib import Path

import pytest

FIX = Path(__file__).parent / "fixtures" / "vault"
P = "Projects/Demo/Plan.md"

# A typical builder profile: cheap OpenRouter primary,
# the local Lab box kept as fallback (so the lane is not one GPU server and can run in parallel).
BUILDER_CFG = """\
model:
  default: deepseek/deepseek-v4.1-flash-1017
  provider: openrouter
providers:
  openrouter:
    base_url: https://openrouter.ai/api/v1
    model: deepseek/deepseek-v4.1-flash-1017
  lab:
    base_url: http://10.0.0.20:8000/v1
    model: local-fast
    models:
      local-fast:
        context_length: 131072
fallback_providers:
  - provider: lab
    model: local-fast
"""


def _cfg(path: Path, text: str):
    path.mkdir(parents=True, exist_ok=True)
    (path / "config.yaml").write_text(text)


@pytest.fixture()
def env(tmp_path, monkeypatch):
    home = tmp_path / "hermes"
    _cfg(home, "model: {default: big-model, provider: cloud}\n")
    _cfg(home / "profiles" / "builder", BUILDER_CFG)
    _cfg(home / "profiles" / "reviewer", "model: {default: big-model, provider: cloud}\n")
    (home / "kanban" / "boards" / "plans").mkdir(parents=True)
    v = tmp_path / "vault"
    shutil.copytree(FIX, v)
    from plangraph import dispatch, overlays, registry, service
    monkeypatch.setattr(registry, "HERMES", home)
    monkeypatch.setattr(overlays, "HERMES", home)
    monkeypatch.setattr(service, "VAULT", v)
    monkeypatch.setenv("PLANGRAPH_JOURNAL_DIR", str(tmp_path / "j"))
    calls = []

    def fake(*args, timeout=60, input=None):
        calls.append({"args": list(args), "input": input})
        return type("R", (), {"returncode": 0, "stdout": json.dumps({"id": f"t_{len(calls):08x}"}), "stderr": ""})()

    monkeypatch.setattr(dispatch, "_hermes", fake)
    return type("E", (), {"calls": calls, "dispatch": dispatch, "vault": v, "home": home})


def edit_plan(env, replace_from, replace_to):
    p = env.vault / P
    text = p.read_text()
    assert replace_from in text
    p.write_text(text.replace(replace_from, replace_to))


def pin(env, model="deepseek/deepseek-v4.1-flash-1017", provider="openrouter"):
    """Give the Demo plan a builder-model override in its frontmatter."""
    edit_plan(env, "project: Demo\n",
              f"project: Demo\nbuilder_model: {model}\n" + (f"builder_provider: {provider}\n" if provider else ""))


def model_of(args):
    return (args[args.index("--model") + 1] if "--model" in args else "",
            args[args.index("--provider") + 1] if "--provider" in args else "")


def test_plan_frontmatter_pins_every_card(env):
    pin(env)
    r = env.dispatch.dispatch(P, "plans", "builder", nodes=["api"], dry_run=False)
    assert not r["errors"]
    assert model_of(env.calls[0]["args"]) == ("deepseek/deepseek-v4.1-flash-1017", "openrouter")
    assert (r["created"][0]["model"], r["created"][0]["provider"]) == ("deepseek/deepseek-v4.1-flash-1017", "openrouter")


def test_the_pin_is_the_model_override_not_a_provider_split(env):
    """`deepseek/...` stays one model name: the profile really runs that id on openrouter."""
    pin(env)
    env.dispatch.dispatch(P, "plans", "builder", nodes=["api"], dry_run=False)
    m, p = model_of(env.calls[0]["args"])
    assert m == "deepseek/deepseek-v4.1-flash-1017" and p == "openrouter"


def test_no_override_leaves_the_profile_default_alone(env):
    r = env.dispatch.dispatch(P, "plans", "builder", nodes=["api"], dry_run=False)
    assert not r["errors"]
    assert "--model" not in env.calls[0]["args"] and "--provider" not in env.calls[0]["args"]


def test_node_model_field_routes_that_node_only(env):
    pin(env)  # every card: deepseek on openrouter
    edit_plan(env, "### API\ncode:: src/api.py", "### API\nmodel:: lab/local-fast\ncode:: src/api.py")
    r = env.dispatch.dispatch(P, "plans", "builder", nodes=["api", "shared-model"], dry_run=False)
    assert not r["errors"]
    by_node = {}
    for call in env.calls:
        node = call["args"][call["args"].index("--idempotency-key") + 1].rsplit(":", 1)[-1]
        by_node[node] = model_of(call["args"])
    assert by_node["api"] == ("local-fast", "lab")     # the one-off pin won
    assert by_node["shared-model"] == ("deepseek/deepseek-v4.1-flash-1017", "openrouter")  # the plan's pin


def test_node_pin_works_without_a_plan_pin(env):
    edit_plan(env, "### API\ncode:: src/api.py", "### API\nmodel:: lab/local-fast\ncode:: src/api.py")
    r = env.dispatch.dispatch(P, "plans", "builder", nodes=["api"], dry_run=False)
    assert not r["errors"]
    assert model_of(env.calls[0]["args"]) == ("local-fast", "lab")


def test_a_pin_the_profile_cannot_run_refuses_before_anything_is_created(env):
    pin(env, model="ghost/gpt-9", provider="openrouter")
    r = env.dispatch.dispatch(P, "plans", "builder", nodes=["api"], dry_run=False)
    assert r["refused"] and not env.calls and not r["plan_written"]
    err = r["errors"][0]["error"]
    assert "can't run" in err and "ghost/gpt-9" in err and "api" in err


def test_a_node_pin_the_profile_cannot_run_is_refused_too(env):
    edit_plan(env, "### API\ncode:: src/api.py", "### API\nmodel:: ghost/gpt-9\ncode:: src/api.py")
    r = env.dispatch.dispatch(P, "plans", "builder", nodes=["api"], dry_run=False)
    assert r["refused"] and not env.calls
    assert "can't run" in r["errors"][0]["error"] and "(pinned on api)" in r["errors"][0]["error"]


def test_caller_pin_beats_the_plan(env):
    pin(env)
    r = env.dispatch.dispatch(P, "plans", "builder", nodes=["api"], dry_run=False,
                              model="local-fast", provider="lab")
    assert not r["errors"]
    assert model_of(env.calls[0]["args"]) == ("local-fast", "lab")


def test_dry_run_shows_the_pin_per_card(env):
    pin(env)
    edit_plan(env, "### API\ncode:: src/api.py", "### API\nmodel:: lab/local-fast\ncode:: src/api.py")
    r = env.dispatch.dispatch(P, "plans", "builder", nodes=["api", "shared-model"], dry_run=True)
    assert not env.calls
    got = {c["node"]: (c["model"], c["provider"]) for c in r["cards"]}
    assert got["api"] == ("local-fast", "lab")
    assert got["shared-model"] == ("deepseek/deepseek-v4.1-flash-1017", "openrouter")


def test_the_pin_is_journaled_on_the_dispatch_entry(env):
    from plangraph import journal
    pin(env)
    env.dispatch.dispatch(P, "plans", "builder", nodes=["api"], dry_run=False)
    ev = journal.read_entries(P, kinds=["card.dispatched"])
    assert len(ev) == 1
    assert ev[0]["model"] == "deepseek/deepseek-v4.1-flash-1017" and ev[0]["provider"] == "openrouter"


def test_a_lone_builder_provider_pins_nothing(env):
    pin(env, model="", provider="openrouter")
    r = env.dispatch.dispatch(P, "plans", "builder", nodes=["api"], dry_run=False)
    assert not r["errors"]
    assert "--provider" not in env.calls[0]["args"] and "--model" not in env.calls[0]["args"]


def test_split_spec_keeps_vendor_prefixes():
    from plangraph import registry
    known = {"openrouter", "lab"}
    assert registry.split_spec("deepseek/deepseek-v4.1-flash-1017", known) == ("", "deepseek/deepseek-v4.1-flash-1017")
    assert registry.split_spec("openrouter/z-ai/glm-5.3", known) == ("openrouter", "z-ai/glm-5.3")
    assert registry.split_spec("local-fast", known) == ("", "local-fast")
    assert registry.split_spec("  deepseek/deepseek-v4.1-flash-1017  ", known) == ("", "deepseek/deepseek-v4.1-flash-1017")
    assert registry.split_spec("", known) == ("", "")
    # an undeclared provider name stays part of the model: only a known provider is a pin
    assert registry.split_spec("someplace/model-x", known) == ("", "someplace/model-x")


def test_the_factory_can_ask_for_the_same_pin(tmp_path, monkeypatch):
    """`dispatch.model_for` is the one resolver, so a rework card (factory builds its own `hermes kanban create`,
    owned elsewhere) can pin the same model with a one-line call instead of re-deriving the rule."""
    from test_factory import Env
    from plangraph import dispatch
    e = Env(tmp_path, monkeypatch)
    e.write_plan(meta="builder_model: deepseek/deepseek-v4.1-flash-1017\nbuilder_provider: openrouter\n")
    _cfg(e.repo.parent / "hermes" / "profiles" / "builder", BUILDER_CFG)
    plan = dispatch.svc.load_plan(dispatch.svc.VAULT, e.plan)
    assert dispatch.model_for(plan, "ship", "builder") == ("deepseek/deepseek-v4.1-flash-1017", "openrouter")
