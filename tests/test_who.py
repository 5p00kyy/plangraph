"""WHO: every task has a who (you | agent | researcher | builder), explicit `who::` or inferred; only builders are sent."""
import pytest

from plangraph import dispatch, intake, model, service

P = "Projects/Who/Plan.md"
PLAN = """---
type: plan
repo: {repo}
---
# Who plan

## Pick a house
id:: pick
kind:: decision
option:: A - cheap
option:: B - close

## Mine by owner
id:: mine
owner:: you
code:: src/mine.py
accept:: you: tick it

## Look it up
id:: lookup
kind:: research
accept:: file: findings/x.md exists

## Code it
id:: code
code:: src/code.py
size:: S
accept:: run: pytest -q tests/test_code.py

## Plain chore
id:: chore
size:: S

## Ask my agent
id:: ask
who:: agent
code:: src/ask.py
size:: S
accept:: run: pytest -q tests/test_ask.py

## Forced builder
id:: forced
who:: builder
kind:: decision
size:: S
accept:: run: pytest -q tests/test_f.py

## Done agent
id:: doneagent
who:: agent
status:: done

## Waiting researcher
id:: waiting
who:: researcher
needs:: ask
"""


@pytest.fixture()
def env(tmp_path, monkeypatch):
    v = tmp_path / "vault"
    (v / "Projects" / "Who").mkdir(parents=True)
    repo = tmp_path / "repo"
    repo.mkdir()
    (v / P).write_text(PLAN.format(repo=repo))
    monkeypatch.setattr(service, "VAULT", v)
    monkeypatch.setattr(service, "CACHE_VIEWS", False)
    monkeypatch.setenv("PLANGRAPH_JOURNAL_DIR", str(tmp_path / "j"))
    return v


def _by(path=P):
    return {n["id"]: n for n in service.view(path, overlays=False)["nodes"]}


def test_effective_who_is_inferred_in_order(env):
    by = _by()
    assert by["pick"]["who"] == "you" and not by["pick"]["who_explicit"]            # decision
    assert by["mine"]["who"] == "you"                                                # owner:: you beats code::
    assert by["lookup"]["who"] == "researcher"                                       # kind research
    assert by["code"]["who"] == "builder" and not by["code"]["who_explicit"]         # code:: + repo
    assert by["chore"]["who"] == "you"                                               # otherwise you
    assert by["ask"]["who"] == "agent" and by["ask"]["who_explicit"]                 # explicit wins over code::
    assert by["forced"]["who"] == "builder" and by["forced"]["who_explicit"]         # explicit beats kind decision


def test_code_without_a_repo_is_not_a_builder(env):
    text = (env / P).read_text().replace("repo: " + (env / P).read_text().split("repo: ")[1].split("\n")[0], "title: x")
    (env / P).write_text(text)
    assert _by()["code"]["who"] == "you"


def test_a_bad_who_value_is_not_explicit(env):
    (env / P).write_text((env / P).read_text().replace("who:: agent\ncode:: src/ask.py", "who:: wizard\ncode:: src/ask.py"))
    n = _by()["ask"]
    assert n["who"] == "builder" and not n["who_explicit"]       # falls back to inference


def test_who_is_not_repeated_in_extra_fields(env):
    assert "who" not in _by()["ask"]["fields"]


def test_who_counts_in_the_view(env):
    v = service.view(P, overlays=False)
    c = v["who_counts"]
    assert set(c) == {"you", "agent", "researcher", "builder"}
    by = {n["id"]: n for n in v["nodes"]}
    # you: pick (ready), mine (ready), chore (ready); agent: ask (ready) + doneagent (done: total, not ready)
    assert c["you"] == {"ready": 3, "total": 3}
    assert c["agent"] == {"ready": 1, "total": 2}
    # researcher: lookup (ready) + waiting (needs ask, not ready)
    assert c["researcher"] == {"ready": 1, "total": 2}
    assert by["waiting"]["ready"] is False
    assert c["builder"] == {"ready": 2, "total": 2}              # code, forced
    for w in c.values():
        assert w["ready"] <= w["total"]


def test_only_builders_can_be_go(env):
    by = _by()
    assert by["code"]["send"]["state"] == "go"
    for nid, who in (("ask", "agent"), ("mine", "you"), ("chore", "you"), ("lookup", "researcher")):
        assert by[nid]["send"]["state"] == "held", nid
    assert by["ask"]["send"]["code"] == "who_agent" and "agent" in by["ask"]["send"]["why"]
    assert by["lookup"]["send"]["code"] == "who_researcher"


def test_dispatch_skips_a_task_whose_who_is_not_builder(env):
    cards = {c["node"]: c for c in dispatch.plan_cards(P, nodes=["ask", "code", "lookup"])["cards"]}
    assert cards["ask"]["skip"] and "who:: agent" in cards["ask"]["skip"]
    assert cards["code"]["skip"] is None


def test_the_who_op_roundtrips_through_set(env):
    service.apply(P, [{"op": "set", "node": "chore", "field": "who", "value": "agent"}], actor="test")
    n = _by()["chore"]
    assert n["who"] == "agent" and n["who_explicit"]
    service.apply(P, [{"op": "set", "node": "chore", "field": "who", "value": None}], actor="test")
    n = _by()["chore"]
    assert n["who"] == "you" and not n["who_explicit"]


def test_the_planner_prompt_asks_for_who_on_every_task():
    for kind in ("", "software", "project", "research"):
        t = intake.instruction(kind)
        assert "`who`" in t and "`agent`" in t and "`researcher`" in t and "`builder`" in t
        assert "prefer `agent`" in t


def test_model_effective_who_unit():
    n = model.Node(id="x", title="x", level=2, line=0, end=1, body_end=1, file="a.md", fields={"kind": ["research"]})
    assert n.effective_who(False) == "researcher"
    n.fields = {"code": ["a.py"]}
    assert n.effective_who(True) == "builder" and n.effective_who(False) == "you"
