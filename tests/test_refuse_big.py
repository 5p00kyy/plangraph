"""Refuse what a builder cannot finish: in auto mode dispatch will not send a leaf that is size L or bigger, owns
more than 3 files, or has no accept line a machine can check. The refusal is in dispatch's errors ({node, error}),
no card is made, and the owner sees 'Split X before it can be built'. `force` (manual, lead agent) still sends."""
import json

import pytest

from plangraph import analysis, cli, dispatch, factory, needs, registry, service, overlays
from plangraph.model import load_plan

P = "Projects/Big/Plan.md"
TOO_BIG = "Too big for one builder sitting: split it first"


def leaf(nid, size="S", code="src/a.py", accept="run: true", extra=""):
    out = f"## {nid}\nid:: {nid}\n"
    if size:
        out += f"size:: {size}\n"
    for c in ([code] if isinstance(code, str) else code):
        out += f"code:: {c}\n"
    for a in ([accept] if isinstance(accept, str) else accept):
        out += f"accept:: {a}\n"
    return out + extra + "\n"


def plan_text(*leaves, autonomy="auto", meta=""):
    head = "---\ntype: plan\nboard: b\nassignee: builder\n" + (f"autonomy: {autonomy}\n" if autonomy else "") + meta
    return head + "---\n# Big plan\n\n" + "".join(leaves)


@pytest.fixture()
def env(tmp_path, monkeypatch):
    home = tmp_path / "hermes"
    for d, cfg in ((home, "model: {default: big, provider: cloud}\n"),
                   (home / "profiles" / "builder", "model: {default: m, provider: lan}\n")):
        d.mkdir(parents=True, exist_ok=True)
        (d / "config.yaml").write_text(cfg)
    (home / "kanban" / "boards" / "b").mkdir(parents=True)
    v = tmp_path / "vault"
    (v / "Projects" / "Big").mkdir(parents=True)
    monkeypatch.setattr(registry, "HERMES", home)
    monkeypatch.setattr(overlays, "HERMES", home)
    monkeypatch.setattr(service, "VAULT", v)
    monkeypatch.setenv("PLANGRAPH_JOURNAL_DIR", str(tmp_path / "j"))
    calls = []

    def fake(*args, timeout=60, input=None):
        calls.append(list(args))
        return type("R", (), {"returncode": 0, "stdout": json.dumps({"id": f"t_{len(calls):08x}"}), "stderr": ""})()

    monkeypatch.setattr(dispatch, "_hermes", fake)

    def write(*a, **kw):
        (v / P).write_text(plan_text(*a, **kw))

    return type("E", (), {"calls": calls, "vault": v, "write": staticmethod(write)})


def send(nodes, **kw):
    return dispatch.dispatch(P, "b", "builder", nodes=nodes, dry_run=False, **kw)


def errs(out):
    return {e["node"]: e["error"] for e in out["errors"]}


def test_size_l_leaf_is_refused_in_auto_mode_with_a_plain_message(env):
    env.write(leaf("big", size="L"), leaf("small", size="S"))
    out = send(["big", "small"])
    assert list(errs(out)) == ["big"] and errs(out)["big"].startswith(TOO_BIG)
    assert set(out["errors"][0]) == {"node", "error"}              # the existing {node, error} shape
    assert {c["node"] for c in out["created"]} == {"small"} and len(env.calls) == 1
    assert "card" not in load_plan(service.VAULT, P).nodes["big"].fields or not load_plan(service.VAULT, P).nodes["big"].f("card")


def test_size_xl_refused_and_s_m_pass(env):
    env.write(leaf("xl", size="XL"), leaf("m", size="M"), leaf("unset", size=""))
    out = send(["xl", "m", "unset"])
    assert list(errs(out)) == ["xl"]
    assert {c["node"] for c in out["created"]} == {"m", "unset"}


def test_more_than_three_owned_files_is_refused(env):
    env.write(leaf("four", code=["a.py", "b.py", "c.py", "d.py"]), leaf("three", code=["a.py", "b.py", "c.py"]))
    out = send(["four", "three"])
    assert list(errs(out)) == ["four"]
    assert errs(out)["four"].startswith(TOO_BIG) and "4 files" in errs(out)["four"]
    assert {c["node"] for c in out["created"]} == {"three"}


@pytest.mark.parametrize("line", ["run: true", "test: tests/test_x.py", "file: web/dist/index.html", "screen: no-bars @phone"])
def test_machine_checkable_accept_lines_pass(env, line):
    env.write(leaf("ok", accept=line))
    out = send(["ok"])
    assert out["errors"] == [] and [c["node"] for c in out["created"]] == ["ok"]


@pytest.mark.parametrize("accept", ["it works nicely", "you: it feels right", ["it works", "you: looks fine"]])
def test_no_machine_checkable_accept_line_is_refused(env, accept):
    env.write(leaf("vague", accept=accept))
    out = send(["vague"])
    assert list(errs(out)) == ["vague"] and "run:" in errs(out)["vague"] and out["created"] == []
    assert not env.calls


def test_a_machine_line_among_prose_is_enough(env):
    env.write(leaf("mixed", accept=["it works", "run: true", "you: looks right"]))
    assert send(["mixed"])["errors"] == []


def test_every_problem_is_reported_for_a_node(env):
    env.write(leaf("all", size="L", code=["a", "b", "c", "d"], accept="vague"))
    out = send(["all"])
    assert [e["node"] for e in out["errors"]] == ["all"] * 3 and out["created"] == []


def test_manual_dispatch_in_a_plan_that_is_not_auto_is_not_refused(env):
    env.write(leaf("big", size="L"), autonomy="")
    out = send(["big"])
    assert out["errors"] == [] and [c["node"] for c in out["created"]] == ["big"]
    env.write(leaf("big", size="L"), autonomy="shadow")
    assert send(["big"])["errors"] == []


def test_factory_sending_refuses_even_when_the_plan_is_not_auto(env):
    env.write(leaf("big", size="L"), autonomy="")
    out = send(["big"], auto=True)
    assert list(errs(out)) == ["big"] and out["created"] == []


def test_force_sends_anyway(env):
    env.write(leaf("big", size="L", code=["a", "b", "c", "d"], accept="vague"))
    out = send(["big"], force=True)
    assert out["errors"] == [] and [c["node"] for c in out["created"]] == ["big"]


def test_dry_run_shows_the_refusal_and_creates_nothing(env):
    env.write(leaf("big", size="L"), leaf("small"))
    out = dispatch.dispatch(P, "b", "builder", nodes=["big", "small"], dry_run=True)
    assert list(errs(out)) == ["big"] and not env.calls
    assert dispatch.dispatch(P, "b", "builder", nodes=["big"], dry_run=True, force=True)["errors"] == []


def test_limits_can_be_raised_in_frontmatter(env):
    env.write(leaf("l", size="L", code=["a", "b", "c", "d"]), meta="max_size: L\nmax_files: 4\n")
    assert send(["l"])["errors"] == []
    env.write(leaf("xl", size="XL", code=["a", "b", "c", "d", "e"]), meta="max_size: L\nmax_files: 4\n")
    assert len(send(["xl"])["errors"]) == 2


def test_limits_can_be_lowered_and_a_bad_value_falls_back(env):
    env.write(leaf("m", size="M", code=["a", "b"]), meta="max_size: S\nmax_files: 1\n")
    assert len(send(["m"])["errors"]) == 2
    env.write(leaf("m", size="M"), meta="max_size: banana\nmax_files: lots\n")
    assert send(["m"])["errors"] == []                              # defaults: M and 3 files


def test_a_node_can_override_the_plan_limit(env):
    env.write(leaf("l", size="L", extra="max_size:: L\n"))
    assert send(["l"])["errors"] == []


def test_send_problems_is_pure_and_names_the_limit(env):
    env.write(leaf("l", size="L"))
    plan = load_plan(service.VAULT, P)
    probs = analysis.send_problems(plan, "l")
    assert len(probs) == 1 and "size L" in probs[0] and "M" in probs[0]
    assert analysis.send_problems(plan, "missing") == []


def test_needs_item_says_split_it(env):
    env.write(leaf("big", size="L", extra="\n"), leaf("small"))
    items = [i for i in needs.needs() if i["kind"] == "split"]
    assert len(items) == 1
    it = items[0]
    assert it["reason"].startswith("Split ") and it["title"] == "big" and it["node"] == "big"
    assert it["plan"] == P and it["url"] == f"#/plan/{P}/big"
    assert set(it) == {"kind", "plan", "plan_title", "node", "title", "reason", "since", "url"}
    assert "Split big before it can be built" in it["reason"]


def test_no_needs_item_when_not_auto_or_already_sent_or_fine(env):
    env.write(leaf("big", size="L"), autonomy="")
    assert [i for i in needs.needs() if i["kind"] == "split"] == []
    env.write(leaf("big", size="L", extra="card:: t_deadbeef\n"))
    assert [i for i in needs.needs() if i["kind"] == "split"] == []
    env.write(leaf("fine"))
    assert [i for i in needs.needs() if i["kind"] == "split"] == []


def test_no_needs_item_for_owner_or_decision_nodes(env):
    env.write(leaf("mine", size="L", extra="owner:: you\n"), "## pick\nid:: pick\nkind:: decision\nsize:: L\n\n")
    assert [i for i in needs.needs() if i["kind"] == "split"] == []


def test_auto_send_skips_the_refused_leaf_and_sends_the_rest(env, monkeypatch):
    env.write(leaf("big", size="L", code="src/big.py"), leaf("small", code="src/small.py"))
    plan = load_plan(service.VAULT, P)
    monkeypatch.setattr(overlays, "kanban_lookup", lambda ids: {})
    acts = factory._send_next(P, plan, {})
    assert [(a["node"], a["did"]) for a in acts] == [("small", "sent")]
    assert len(env.calls) == 1


def test_cli_force_flag(env, capsys):
    env.write(leaf("big", size="L"))
    code = cli.main(["dispatch", P, "--board", "b", "--assignee", "builder", "--node", "big", "--go"])
    out = capsys.readouterr().out
    assert "ERROR big" in out and TOO_BIG in out and not env.calls
    cli.main(["dispatch", P, "--board", "b", "--assignee", "builder", "--node", "big", "--go", "--force"])
    assert len(env.calls) == 1


def test_no_split_item_for_a_task_set_to_your_agent(env):
    env.write(leaf("look", size="L", extra="who:: agent\n"))
    assert [i for i in needs.needs() if i["kind"] == "split"] == []


def test_setting_who_to_builder_drops_a_leftover_owner_me(env):
    from plangraph import service as svc
    env.write(leaf("t", extra="owner:: me\n"))
    svc.apply(P, [{"op": "set", "node": "t", "field": "who", "value": "builder"}])
    text = (svc.VAULT / P).read_text()
    assert "who:: builder" in text and "owner:: me" not in text
    svc.apply(P, [{"op": "set", "node": "t", "field": "owner", "value": "me"}, {"op": "set", "node": "t", "field": "who", "value": "you"}])
    assert "owner:: me" in (svc.VAULT / P).read_text()   # setting it back to you keeps the owner line
