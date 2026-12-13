"""Each card is sent to the profile that carries its task's role.

`dispatch()` used to take one `assignee` for the whole wave. Now every card goes to
`carrier_profile(role_for(plan_meta, node)[0])`: a task on a role the owner added (Settings > Roles) is sent to
that row's carrier profile, and the caller's `assignee` stays the builder fallback, so builder work keeps going
where it always went.

The plan-level `builder_model:` / `builder_provider:` pin is the BUILDER's: a task on any other role ignores it
and runs its own profile's model unless the caller or the node's `model::` pins one.

A lane-flow card whose role is carried by the profile it is handed to (the plan's `reviewer:`, or the
`reviewer_light:` quick reviewer for T0 work) is refused per card — it would be signed off by the profile that
built it (one reviewer for every role) — and the error names the role.

An unknown role falls back to the builder, and the journal's `card.dispatched` records the role_for warning.
"""
import json
from pathlib import Path

import pytest

P = "Projects/Roles/Plan.md"

PLAN = """---
type: plan
project: Roles
board: roles
assignee: builder
reviewer: reviewer
---
# Roles plan

Ship the roles demo.

## Design the screens
id:: design
role:: designer
code:: src/design.py
size:: S
accept:: run: pytest -q tests/test_design.py

## Build it
id:: build
code:: src/build.py
size:: S
accept:: run: pytest -q tests/test_build.py

## Write the docs
id:: docs
role:: docs
code:: src/docs.py
size:: S
accept:: run: pytest -q tests/test_docs.py

## Nobody's job
id:: ghost
role:: ghost
code:: src/ghost.py
size:: S
accept:: run: pytest -q tests/test_ghost.py

## Reviewed by the reviewer
id:: selfrv
role:: selfrv
code:: src/selfrv.py
size:: S
accept:: run: pytest -q tests/test_selfrv.py

## Reviewed by the quick reviewer
id:: quick
role:: quick
code:: src/quick.py
size:: S
accept:: run: pytest -q tests/test_quick.py
"""

# The builder can run the plan-level pin; every other profile runs its own model.
BUILDER_CFG = """\
model:
  default: m
  provider: lan
providers:
  lan:
    base_url: http://10.0.0.20:8000/v1
    model: m
"""
OTHER_CFG = "model: {default: d, provider: lan}\n"
PROFILES = ("builder", "builderfast", "reviewer", "reviewerfast", "plangraph-designer", "plangraph-docs")


def _cfg(path: Path, text: str):
    path.mkdir(parents=True, exist_ok=True)
    (path / "config.yaml").write_text(text)


def row(name: str, profile: str) -> dict:
    """One row of Settings > Roles."""
    return {"name": name, "purpose": f"Does the {name} work.", "carrier": {"kind": "hermes", "profile": profile}}


@pytest.fixture()
def env(tmp_path, monkeypatch):
    home = tmp_path / "hermes"
    _cfg(home, "model: {default: big-model, provider: cloud}\n")
    for name in PROFILES:
        _cfg(home / "profiles" / name, BUILDER_CFG if name == "builder" else OTHER_CFG)
    (home / "kanban" / "boards" / "roles").mkdir(parents=True)
    v = tmp_path / "vault"
    (v / "Projects" / "Roles").mkdir(parents=True)
    (v / P).write_text(PLAN)
    from plangraph import dispatch, journal, overlays, registry, service, settings
    monkeypatch.setattr(registry, "HERMES", home)
    monkeypatch.setattr(overlays, "HERMES", home)
    monkeypatch.setattr(service, "VAULT", v)
    monkeypatch.setenv("PLANGRAPH_JOURNAL_DIR", str(tmp_path / "j"))
    calls = []

    def fake(*args, timeout=60, input=None):
        calls.append({"args": list(args), "input": input})
        return type("R", (), {"returncode": 0, "stdout": json.dumps({"id": f"t_{len(calls):08x}"}), "stderr": ""})()

    monkeypatch.setattr(dispatch, "_hermes", fake)

    def roles(*extra):
        """The settings rows: the builder plus the two roles the plan's tasks name, plus any extra row."""
        settings.save_roles([row("builder", "builder"), row("designer", "plangraph-designer"),
                             row("docs", "plangraph-docs"), *extra])

    env = type("E", (), {"calls": calls, "dispatch": dispatch, "journal": journal, "vault": v, "home": home,
                         "roles": staticmethod(roles)})()
    env.roles()
    return env


def lane(env, light: str = ""):
    """Turn the fixture plan into a `flow: lane` plan: one card per task, the reviewer runs the same card."""
    p = env.vault / P
    text = p.read_text().replace("reviewer: reviewer\n",
                                 "reviewer: reviewer\nflow: lane\n" + (f"reviewer_light: {light}\n" if light else ""))
    p.write_text(text)


def send(env, nodes, assignee="builder", **kw):
    return env.dispatch.dispatch(P, "roles", assignee, nodes=nodes, dry_run=False, **kw)


def by_node(env) -> dict:
    """node id -> the `hermes kanban create` call that made its card."""
    return {c["args"][c["args"].index("--idempotency-key") + 1].rsplit(":", 1)[-1]: c for c in env.calls}


def assignee_of(call) -> str:
    return call["args"][call["args"].index("--assignee") + 1]


def model_of(call):
    a = call["args"]
    return (a[a.index("--model") + 1] if "--model" in a else "",
            a[a.index("--provider") + 1] if "--provider" in a else "")


def dispatched(env) -> dict:
    return {e["node"]: e for e in env.journal.read_entries(P, kinds=["card.dispatched"])}


def pin(env, model="m", provider="lan"):
    """Give the fixture plan a builder-model pin in its frontmatter."""
    p = env.vault / P
    p.write_text(p.read_text().replace("project: Roles\n",
                                       f"project: Roles\nbuilder_model: {model}\nbuilder_provider: {provider}\n"))


# --------------------------------------------------- one assignee per card --


def test_a_wave_with_two_roles_produces_two_cards_with_different_assignees(env):
    """The adversarial case: the wave's single `assignee` is no longer what every card is sent to."""
    r = send(env, ["design", "docs"])
    assert not r["errors"] and len(r["created"]) == 2, r
    got = {node: assignee_of(call) for node, call in by_node(env).items()}
    assert got == {"design": "plangraph-designer", "docs": "plangraph-docs"}
    assert len(set(got.values())) == 2
    ev = dispatched(env)
    assert ev["design"]["profile"] == "plangraph-designer" and ev["docs"]["profile"] == "plangraph-docs"


def test_a_builder_task_keeps_the_caller_assignee(env):
    """`assignee` is the builder fallback: builder work still goes to the profile the caller named."""
    r = send(env, ["build", "design"], assignee="builderfast")
    assert not r["errors"], r
    got = {node: assignee_of(call) for node, call in by_node(env).items()}
    assert got == {"build": "builderfast", "design": "plangraph-designer"}
    assert dispatched(env)["build"]["profile"] == "builderfast"


def test_the_card_created_reports_the_profile_it_went_to(env):
    r = send(env, ["design"])
    assert r["created"][0]["profile"] == "plangraph-designer"
    assert r["created"][0]["node"] == "design"


def test_a_dry_run_shows_each_cards_role_and_profile(env):
    r = env.dispatch.dispatch(P, "roles", "builder", nodes=["design", "build"], dry_run=True)
    assert env.calls == []
    cards = {c["node"]: c for c in r["cards"]}
    assert (cards["design"]["role"].name, cards["design"]["profile"]) == ("designer", "plangraph-designer")
    assert (cards["build"]["role"].name, cards["build"]["profile"]) == ("builder", "builder")


# ------------------------------------------------------------- unknown role --


def test_an_unknown_role_is_built_by_the_builder_and_the_journal_says_so(env):
    r = send(env, ["ghost"])
    assert not r["errors"] and len(r["created"]) == 1, r
    assert assignee_of(env.calls[0]) == "builder"
    e = dispatched(env)["ghost"]
    assert e["profile"] == "builder"
    assert e["role_warning"] == "unknown role 'ghost', built by the builder"


def test_a_card_with_no_role_records_no_warning(env):
    send(env, ["build"])
    assert dispatched(env)["build"].get("role_warning") is None


# ------------------------------------------------- the plan-level model pin --


def test_a_non_builder_role_ignores_the_plan_builder_model_pin(env):
    """The adversarial case: the same wave, one pinned builder card and one unpinned role card."""
    pin(env)
    r = send(env, ["design", "build"])
    assert not r["errors"], r
    got = {node: model_of(call) for node, call in by_node(env).items()}
    assert got["design"] == ("", "")        # the designer profile runs its own model
    assert got["build"] == ("m", "lan")     # the builder still honours the plan's pin
    ev = dispatched(env)
    # the designer card carries no pin and the journal records the model its own profile runs ('d'),
    # while the builder card records the plan's pin
    assert ev["design"]["model"] == "d" and ev["design"]["provider"] == "lan"
    assert ev["build"]["model"] == "m" and ev["build"]["provider"] == "lan"


def test_a_role_card_still_takes_the_callers_pin_and_the_nodes_model_field(env):
    pin(env, model="", provider="")          # no plan-level pin at all
    r = send(env, ["design"], model="d", provider="lan")
    assert not r["errors"], r
    assert model_of(env.calls[0]) == ("d", "lan")


def test_model_for_reads_the_nodes_own_role_when_no_role_is_passed(env):
    """A caller that hands no role (factory's rework card) gets the node's role read for it."""
    from plangraph.model import load_plan
    pin(env)
    plan = load_plan(env.vault, P)
    assert env.dispatch.model_for(plan, "build", "builder") == ("m", "lan")
    assert env.dispatch.model_for(plan, "design", "builder") == ("", "")


# ------------------------------------------------------------ reviewer guard --


def test_a_card_on_the_reviewers_own_role_is_refused_and_names_the_role(env):
    lane(env)
    env.roles(row("selfrv", "reviewer"))     # a role carried by the plan's reviewer profile
    r = send(env, ["selfrv", "build"])
    assert [c["node"] for c in r["created"]] == ["build"]          # the other card still goes out
    assert [e["node"] for e in r["errors"]] == ["selfrv"]
    assert "role 'selfrv'" in r["errors"][0]["error"]
    assert "must not be the builder" in r["errors"][0]["error"]
    assert "selfrv" not in " ".join(env.calls[0]["args"])


def test_a_wave_whose_only_card_is_its_own_reviewer_is_refused(env):
    lane(env)
    env.roles(row("selfrv", "reviewer"))
    r = send(env, ["selfrv"])
    assert r["refused"] and env.calls == [] and not r["created"]
    assert any("role 'selfrv'" in e["error"] for e in r["errors"]), r["errors"]


def test_a_card_on_the_quick_reviewers_own_role_is_refused(env, monkeypatch):
    lane(env, light="reviewerfast")
    env.roles(row("quick", "reviewerfast"))
    monkeypatch.setattr(env.dispatch, "handoff_tier", lambda rel, nid: "T0")   # this card's reviewer is the light one
    r = send(env, ["quick"])
    assert r["refused"] and env.calls == []
    assert any("role 'quick'" in e["error"] and "light reviewer" in e["error"] for e in r["errors"]), r["errors"]


def test_a_card_the_quick_reviewer_will_not_review_is_not_refused(env, monkeypatch):
    """The guard is about the profile that WILL review this card: a T1 card goes to the main reviewer."""
    lane(env, light="reviewerfast")
    env.roles(row("quick", "reviewerfast"))
    monkeypatch.setattr(env.dispatch, "handoff_tier", lambda rel, nid: "T1")
    r = send(env, ["quick"])
    assert not r.get("refused") and not r["errors"], r
    assert assignee_of(env.calls[0]) == "reviewerfast"


def test_a_lane_wave_of_builder_work_is_not_refused(env):
    lane(env)
    r = send(env, ["build", "design"])
    assert not r.get("refused") and not r["errors"], r
    assert {c["node"] for c in r["created"]} == {"build", "design"}


def test_the_guard_needs_a_lane_plan(env):
    """The old flow dispatches its review cards itself: a role on the reviewer's profile is not refused here."""
    env.roles(row("selfrv", "reviewer"))
    r = send(env, ["selfrv"])
    assert not r.get("refused") and not r["errors"], r
    assert assignee_of(env.calls[0]) == "reviewer"


# ------------------------------------------------- a role that cannot be sent --


def test_a_role_whose_profile_is_missing_refuses_before_any_card(env):
    from plangraph import settings
    settings.save_roles([row("builder", "builder"), row("designer", "plangraph-ghost")])   # that row points nowhere
    r = send(env, ["design"])
    assert r["refused"] and env.calls == [] and not r["created"]
    assert any("unknown assignee profile 'plangraph-ghost'" in e["error"] for e in r["errors"]), r["errors"]


def test_a_role_carried_by_something_other_than_a_hermes_profile_is_refused(env):
    """roles.carrier_profile refuses a foreign carrier: the card is refused with that plain reason."""
    from plangraph import settings
    settings.save_roles([row("builder", "builder"), {"name": "docs", "purpose": "Writes the docs.",
                                                     "carrier": {"kind": "cli"}}])
    r = send(env, ["docs"])
    assert env.calls == [] and not r["created"]
    assert any("carrier kind 'cli' is not supported" in e["error"] for e in r["errors"]), r["errors"]
