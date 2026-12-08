"""owner:: you / me leaves are the owner's to do: plan_cards skips them with a reason, waves don't give them a
worker slot (so they never defer a builder task), and the auto send never offers them."""
import json

import pytest

from plangraph import dispatch, factory, service
from plangraph.analysis import analyse, owner_held
from plangraph.model import load_plan

P = "Projects/Owner/Plan.md"


def _plan(owner_lines: dict[str, str], builders: int = 2) -> str:
    out = ["---\ntype: plan\nboard: b\nassignee: builder\n---\n# Owner plan\n"]
    for nid, owner in owner_lines.items():
        out.append(f"## {nid}\nid:: {nid}\ncode:: spikes/{nid}.md\naccept:: it works\n" + (f"owner:: {owner}\n" if owner else ""))
    for i in range(builders):
        out.append(f"## build{i}\nid:: build{i}\ncode:: src/build{i}.py\naccept:: it works\n")
    return "\n".join(out)


@pytest.fixture()
def env(tmp_path, monkeypatch):
    v = tmp_path / "vault"
    (v / "Projects" / "Owner").mkdir(parents=True)
    (v / ".plangraph-scratch").write_text("")
    monkeypatch.setattr(service, "VAULT", v)
    monkeypatch.setenv("PLANGRAPH_JOURNAL_DIR", str(tmp_path / "j"))

    def write(text):
        (v / P).write_text(text)

    return type("E", (), {"vault": v, "write": staticmethod(write)})


def _cards(**kw):
    return {c["node"]: c for c in dispatch.plan_cards(P, **kw)["cards"]}


def test_owner_held_values():
    assert owner_held("you") == "you" and owner_held("Me") == "me"
    assert owner_held("owner") == "you"
    assert owner_held("") is None and owner_held(None) is None
    assert owner_held("builder") is None and owner_held("alex") is None


def test_owner_you_and_me_leaves_are_skipped_with_a_reason(env):
    env.write(_plan({"ios": "you", "send": "me", "agent": "builder"}, builders=1))
    c = _cards(wave=1)
    assert c["ios"]["skip"] and "owner:: you" in c["ios"]["skip"]
    assert c["send"]["skip"] and "owner:: me" in c["send"]["skip"]
    assert c["ios"]["brief"] is None and c["send"]["brief"] is None
    assert c["agent"]["skip"] is None and c["build0"]["skip"] is None


def test_owner_skip_applies_to_explicitly_chosen_nodes(env):
    env.write(_plan({"ios": "you"}, builders=0))
    assert "owner:: you" in _cards(nodes=["ios"])["ios"]["skip"]


def test_owner_nodes_dont_take_worker_slots(env):
    env.write(_plan({"ios": "you", "send": "me"}, builders=2))
    plan = load_plan(service.VAULT, P)
    w = analyse(plan, max_parallel=2).waves[0]
    assert set(w["nodes"]) == {"ios", "send", "build0", "build1"}
    assert w["deferred"] == []


def test_builders_still_hit_the_limit_beside_owner_nodes(env):
    env.write(_plan({"ios": "you"}, builders=3))
    w = analyse(load_plan(service.VAULT, P), max_parallel=2).waves[0]
    assert [d["node"] for d in w["deferred"]] == ["build2"]
    assert w["deferred"][0]["reason"] == "parallel limit"


def test_owner_nodes_sorted_first_dont_defer_a_builder(env):
    # the owner nodes come first in plan order; a builder must still get its slot
    env.write(_plan({"a": "you", "b": "me", "c": "you"}, builders=1))
    w = analyse(load_plan(service.VAULT, P), max_parallel=1).waves[0]
    assert "build0" in w["nodes"] and w["deferred"] == []


def test_send_next_never_sends_owner_nodes(env, monkeypatch):
    env.write(_plan({"ios": "you", "send": "me"}, builders=1))
    plan = load_plan(service.VAULT, P)
    sent = {}

    def fake_dispatch(rel, board, assignee, nodes=None, dry_run=True, hold=True, **kw):
        if dry_run:
            # a preview that (wrongly) offers the owner nodes too: the guard must still drop them
            return {"cards": [{"node": n, "skip": None} for n in ("ios", "send", "build0")], "errors": []}
        sent["nodes"] = nodes
        return {"created": [{"node": n, "card": f"t_{n}"} for n in nodes], "errors": []}

    monkeypatch.setattr(dispatch, "dispatch", fake_dispatch)
    acts = factory._send_next(P, plan, {})
    assert sent["nodes"] == ["build0"]
    assert [a["node"] for a in acts] == ["build0"]


def test_send_next_with_only_owner_nodes_sends_nothing(env, monkeypatch):
    env.write(_plan({"ios": "you"}, builders=0))
    plan = load_plan(service.VAULT, P)
    monkeypatch.setattr(dispatch, "dispatch", lambda *a, dry_run=True, **k: (
        {"cards": [{"node": "ios", "skip": None}], "errors": []} if dry_run else pytest.fail("sent")))
    assert factory._send_next(P, plan, {}) == []


def test_send_next_reaches_past_an_owner_only_wave(env, monkeypatch):
    """Wave 1 all owner/review work must not idle the factory while a builder leaf is ready."""
    env.write(_plan({"ios": "you"}, builders=1))
    plan = load_plan(service.VAULT, P)
    sent = {}

    def fake_dispatch(rel, board, assignee, nodes=None, dry_run=True, hold=True, **kw):
        if dry_run and not nodes:   # the wave-1 preview: only the owner node
            return {"cards": [{"node": "ios", "skip": "is owner:: you"}], "errors": []}
        if dry_run:
            return {"cards": [{"node": n, "skip": ("is owner:: you" if n == "ios" else None)} for n in nodes], "errors": []}
        sent["nodes"] = nodes
        return {"created": [{"node": n, "card": f"t_{n}"} for n in nodes], "errors": []}

    monkeypatch.setattr(dispatch, "dispatch", fake_dispatch)
    acts = factory._send_next(P, plan, {})
    assert sent["nodes"] == ["build0"] and [a["node"] for a in acts] == ["build0"]


def test_send_next_idle_is_journaled(env, monkeypatch):
    env.write(_plan({"ios": "you"}, builders=0))
    plan = load_plan(service.VAULT, P)
    monkeypatch.setattr(dispatch, "dispatch", lambda *a, dry_run=True, nodes=None, **k: (
        {"cards": [{"node": "ios", "skip": "is owner:: you"}], "errors": []} if dry_run else pytest.fail("sent")))
    assert factory._send_next(P, plan, {}) == []
    from plangraph import journal
    assert journal.read_entries(P, ["factory.idle"])


def _par_plan(parallel: str | None, shared: bool = False) -> str:
    head = "---\ntype: plan\nboard: b\nassignee: builder\n" + (f"parallel: {parallel}\n" if parallel else "") + "---\n# P\n"
    a = "## build0\nid:: build0\ncode:: src/a.py\naccept:: it works\ncard:: t_open\n"
    b = f"## build1\nid:: build1\ncode:: {'src/a.py' if shared else 'src/b.py'}\naccept:: it works\n"
    return head + "\n".join([a, b])


def _fake_send(monkeypatch, sent):
    def fake(rel, board, assignee, nodes=None, dry_run=True, hold=True, **kw):
        if dry_run:
            return {"cards": [{"node": n, "skip": None} for n in (nodes or [])], "errors": []}
        sent.extend(nodes)
        return {"created": [{"node": n, "card": f"t_{n}"} for n in nodes], "errors": []}
    monkeypatch.setattr(dispatch, "dispatch", fake)


def test_parallel_default_keeps_one_card_open(env, monkeypatch):
    env.write(_par_plan(None)); sent = []; _fake_send(monkeypatch, sent)
    assert factory._send_next(P, load_plan(service.VAULT, P), {}) == [] and sent == []


def test_parallel_two_sends_a_card_beside_the_open_one(env, monkeypatch):
    env.write(_par_plan("2")); sent = []; _fake_send(monkeypatch, sent)
    assert [a["node"] for a in factory._send_next(P, load_plan(service.VAULT, P), {})] == ["build1"]


def test_parallel_never_sends_a_card_that_shares_a_file_with_an_open_one(env, monkeypatch):
    env.write(_par_plan("2", shared=True)); sent = []; _fake_send(monkeypatch, sent)
    assert factory._send_next(P, load_plan(service.VAULT, P), {}) == [] and sent == []


def test_parallel_cap_reads_bad_values_as_one():
    assert factory.parallel_cap({}) == 1 and factory.parallel_cap({"parallel": "x"}) == 1
    assert factory.parallel_cap({"parallel": "9"}) == factory.PARALLEL_MAX


def test_parallel_handed_back_card_takes_no_builder(env, monkeypatch):
    # a card the worker finished (done/review) that waits on the owner's look holds no builder slot
    env.write(_par_plan(None)); sent = []; _fake_send(monkeypatch, sent)
    kan = {"t_open": {"status": "done"}}
    assert [a["node"] for a in factory._send_next(P, load_plan(service.VAULT, P), kan)] == ["build1"]


def test_parallel_handed_back_card_still_owns_its_files(env, monkeypatch):
    env.write(_par_plan(None, shared=True)); sent = []; _fake_send(monkeypatch, sent)
    kan = {"t_open": {"status": "done"}}
    assert factory._send_next(P, load_plan(service.VAULT, P), kan) == [] and sent == []


def test_parallel_blocked_card_takes_no_builder(env, monkeypatch):
    # a card its builder blocked waits on a person, not a worker: it frees its slot
    env.write(_par_plan(None)); sent = []; _fake_send(monkeypatch, sent)
    kan = {"t_open": {"status": "blocked"}}
    assert [a["node"] for a in factory._send_next(P, load_plan(service.VAULT, P), kan)] == ["build1"]


def test_parallel_blocked_card_still_owns_its_files(env, monkeypatch):
    env.write(_par_plan(None, shared=True)); sent = []; _fake_send(monkeypatch, sent)
    kan = {"t_open": {"status": "blocked"}}
    assert factory._send_next(P, load_plan(service.VAULT, P), kan) == [] and sent == []


def test_probed_brief_baseline_reads_vitest_counts_past_stderr_logs(tmp_path):
    # vitest prints app logs on stderr after the summary: the brief's baseline must still parse the counts
    from plangraph import dispatch
    from plangraph.service import _gather_starting_point
    import subprocess
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    script = tmp_path / "t.sh"
    script.write_text("printf '\\033[32m Test Files  92 passed (92)\\033[39m\\n      Tests  912 passed (912)\\n'\n"
                      "printf 'stderr | src/x.test.ts > floor session > logs\\n[floor-session] sign-in failed\\n"
                      "stderr | src/y.test.ts > sign-out > logs\\n[floor-session] sign-out failed\\n' >&2\n")
    plan = type("Pl", (), {"meta": {"test": f"sh {script}"}})()
    g = _gather_starting_point(str(tmp_path), plan, [], probe=True)
    b = dispatch._baseline(g["test"])
    assert b["passed"] == 912 and b["failed"] in (0, None)


def _gen_plan(status_shared: str) -> str:
    head = "---\ntype: plan\nboard: b\nassignee: builder\ngenerated: src/payload-types.ts\n---\n# P\n"
    a = "## build0\nid:: build0\ncode:: src/a.py, src/payload-types.ts\naccept:: it works\ncard:: t_open\n"
    b = "## build1\nid:: build1\ncode:: src/b.py, src/payload-types.ts\naccept:: it works\n"
    return head + "\n".join([a, b])


def test_blocked_card_does_not_hold_its_generated_files(env, monkeypatch):
    # A blocked card naming src/payload-types.ts kept every schema card waiting 5 hours
    env.write(_gen_plan("")); sent = []; _fake_send(monkeypatch, sent)
    kan = {"t_open": {"status": "blocked"}}
    assert [a["node"] for a in factory._send_next(P, load_plan(service.VAULT, P), kan)] == ["build1"]


def test_a_card_being_built_still_holds_its_generated_files(env, monkeypatch):
    env.write(_gen_plan("").replace("---\n# P", "parallel: 2\n---\n# P")); sent = []; _fake_send(monkeypatch, sent)
    kan = {"t_open": {"status": "running"}}
    assert factory._send_next(P, load_plan(service.VAULT, P), kan) == [] and sent == []
