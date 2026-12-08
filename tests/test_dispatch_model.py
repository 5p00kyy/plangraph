"""The journal records the model a card actually runs.

An audit found `card.dispatched.model` was blank on all 225 cards — only explicit pins were
recorded — so cost and quality per model had to be reconstructed by matching Kanban runs to
profile sessions. Now the journal records the model that will actually run the card: a pin
(caller / node `model::` / plan frontmatter) where one is pinned, else the assignee profile's
own model and provider — at dispatch for the builder, at review for the reviewer (old flow), and on the same
`card.dispatched` event for the reviewer's later run of that same card (lane flow: `reviewer_model` /
`reviewer_provider`). The card itself still gets a `--model`/`--provider` override only where a real pin
exists."""
import json
import shutil
from pathlib import Path

import pytest

FIX = Path(__file__).parent / "fixtures" / "vault"
P = "Projects/Demo/Plan.md"

BUILDER_CFG = """\
model:
  default: local-fast
  provider: lan
providers:
  lab:
    base_url: http://10.0.0.20:8000/v1
    model: local-fast
"""

REVIEWER_CFG = """\
model:
  default: big-model
  provider: cloud
providers:
  openrouter:
    model: opus-4
"""


def _cfg(path: Path, text: str):
    path.mkdir(parents=True, exist_ok=True)
    (path / "config.yaml").write_text(text)


@pytest.fixture()
def env(tmp_path, monkeypatch):
    home = tmp_path / "hermes"
    _cfg(home, "model: {default: big-model, provider: cloud}\n")
    _cfg(home / "profiles" / "builder", BUILDER_CFG)
    _cfg(home / "profiles" / "reviewer", REVIEWER_CFG)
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
    return type("E", (), {"calls": calls, "dispatch": dispatch, "vault": v, "home": home, "tmp": tmp_path})()


def _dispatched(env, role=None):
    from plangraph import journal
    ev = journal.read_entries(P, kinds=["card.dispatched"])
    return [e for e in ev if (e.get("role") == role if role else True)]


# ------------------------------------------------------------ run_model --
def test_run_model_pin_wins_profile_default_else_blank(env):
    from plangraph import dispatch
    assert dispatch.run_model("local-fast", "lab", "builder") == ("local-fast", "lab")
    assert dispatch.run_model("", "", "builder") == ("local-fast", "lan")
    assert dispatch.run_model("", "", "reviewer") == ("big-model", "cloud")
    assert dispatch.run_model("", "", "ghost") == ("", "")


# ------------------------------------------------------------- dispatch --
def test_unpinned_dispatch_records_the_builder_profile_default(env):
    r = env.dispatch.dispatch(P, "plans", "builder", nodes=["api"], dry_run=False)
    assert not r["errors"] and len(r["created"]) == 1, r
    a = env.calls[0]["args"]
    assert "--model" not in a and "--provider" not in a       # the card gets no override; it runs the profile default
    ev = _dispatched(env)
    assert len(ev) == 1 and ev[0]["card"] == r["created"][0]["card"]
    assert ev[0]["profile"] == "builder" and ev[0]["model"] == "local-fast" and ev[0]["provider"] == "lan"


def test_pinned_dispatch_records_the_pin_not_the_profile_default(env):
    r = env.dispatch.dispatch(P, "plans", "builder", nodes=["api"], dry_run=False,
                              model="local-fast", provider="lab")
    assert not r["errors"], r
    a = env.calls[0]["args"]
    assert a[a.index("--model") + 1] == "local-fast" and a[a.index("--provider") + 1] == "lab"
    ev = _dispatched(env)
    assert len(ev) == 1
    assert ev[0]["model"] == "local-fast" and ev[0]["provider"] == "lab"


def test_node_model_pin_is_recorded_per_node(env):
    p = env.vault / P
    text = p.read_text()
    assert "### API\ncode:: src/api.py" in text
    p.write_text(text.replace("### API\ncode:: src/api.py",
                              "### API\nmodel:: lab/local-fast\ncode:: src/api.py"))
    r = env.dispatch.dispatch(P, "plans", "builder", nodes=["api", "shared-model"], dry_run=False)
    assert not r["errors"], r
    ev = {e["node"]: e for e in _dispatched(env)}
    assert ev["api"]["model"] == "local-fast" and ev["api"]["provider"] == "lab"  # the node's pin
    assert ev["shared-model"]["model"] == "local-fast" and ev["shared-model"]["provider"] == "lan"  # the profile's own


def test_profile_without_a_model_still_records_a_blank(env):
    (env.home / "profiles" / "builder" / "config.yaml").write_text("")
    r = env.dispatch.dispatch(P, "plans", "builder", nodes=["api"], dry_run=False)
    assert not r["errors"] and r["created"], r
    a = env.calls[0]["args"]
    assert "--model" not in a and "--provider" not in a
    ev = _dispatched(env)
    assert len(ev) == 1 and ev[0]["model"] == "" and ev[0]["provider"] == ""


# --------------------------------------------------------------- review --
def test_unpinned_review_records_the_reviewer_profile_default(env):
    r = env.dispatch.dispatch_review(P, "api", "plans", builder_card="t_b1", dry_run=False)
    assert r["created"] is not None, r
    a = env.calls[0]["args"]
    assert "--model" not in a and "--provider" not in a       # the review card runs the reviewer's own model
    ev = _dispatched(env, role="review")
    assert len(ev) == 1 and ev[0]["card"] == r["created"]["card"]
    assert ev[0]["profile"] == "reviewer" and ev[0]["model"] == "big-model" and ev[0]["provider"] == "cloud"


def test_pinned_review_is_recorded(env):
    r = env.dispatch.dispatch_review(P, "api", "plans", builder_card="t_b1", dry_run=False,
                                     model="opus-4", provider="openrouter")
    assert r["created"] is not None, r
    a = env.calls[0]["args"]
    assert a[a.index("--model") + 1] == "opus-4" and a[a.index("--provider") + 1] == "openrouter"
    ev = _dispatched(env, role="review")
    assert len(ev) == 1
    assert ev[0]["model"] == "opus-4" and ev[0]["provider"] == "openrouter"


# ------------------------------------------------------------------ lane --
def _lane_plan(env, pin_api: bool = False):
    """Turn the fixture plan into a lane-flow plan: one card per task, the reviewer runs the same card."""
    p = env.vault / P
    text = p.read_text()
    text = text.replace("---\ntype: plan\nproject: Demo\n---",
                        "---\ntype: plan\nproject: Demo\nflow: lane\nreviewer: reviewer\n---")
    if pin_api:
        text = text.replace("### API\ncode:: src/api.py",
                            "### API\nmodel:: lab/local-fast\ncode:: src/api.py")
    p.write_text(text)


def test_lane_dispatch_records_the_reviewer_profile_model(env):
    _lane_plan(env)
    r = env.dispatch.dispatch(P, "plans", "builder", nodes=["api"], dry_run=False)
    assert not r["errors"] and len(r["created"]) == 1, r
    a = env.calls[0]["args"]
    assert "flow" not in " ".join(a) and "reviewer_model" not in " ".join(a)  # only the journal carries it
    assert "reviewer" not in a[1:]                                            # no separate reviewer card in the lane
    ev = _dispatched(env)
    assert len(ev) == 1 and ev[0]["card"] == r["created"][0]["card"]
    e = ev[0]
    assert e["flow"] == "lane" and e["reviewer"] == "reviewer"
    assert e["model"] == "local-fast" and e["provider"] == "lan"          # the builder's run
    assert e["reviewer_model"] == "big-model" and e["reviewer_provider"] == "cloud"  # the reviewer's run of the same card


def test_lane_dispatch_pin_rides_the_reviewer_run(env):
    _lane_plan(env, pin_api=True)
    r = env.dispatch.dispatch(P, "plans", "builder", nodes=["api"], dry_run=False)
    assert not r["errors"], r
    ev = _dispatched(env)
    assert len(ev) == 1
    e = ev[0]
    assert e["model"] == "local-fast" and e["provider"] == "lab"
    assert e["reviewer_model"] == "local-fast" and e["reviewer_provider"] == "lab"
