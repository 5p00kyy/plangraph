""", engine half: "ready to send" is what dispatch would send, stop reasons are kept whole, the plan
view is cached under what it reads, and Needs-you items carry a class (problem / your_check / parked)."""
import json
import os
import subprocess
import time

import pytest

P = "Projects/Dog/Plan.md"
PLAN = """---
type: plan
board: lanes
flow: lane
autonomy: auto
assignee: builder
reviewer: reviewer
---
# Dog plan

## Inflight
id:: inflight
who:: builder
card:: t_aaaa1111
status:: active
code:: src/shared.py
size:: S
accept:: run: pytest -q tests/test_a.py

## Clasher
id:: clasher
who:: builder
code:: src/shared.py
size:: S
accept:: run: pytest -q tests/test_b.py

## Clean
id:: clean
who:: builder
code:: src/clean.py
size:: S
accept:: run: pytest -q tests/test_c.py

## Huge
id:: huge
who:: builder
code:: src/huge.py
size:: L
accept:: you: look at it

## Mine
id:: mine
owner:: me
code:: src/mine.py
size:: S
accept:: run: pytest -q tests/test_m.py

## Bare
id:: bare
who:: builder
code:: src/bare.py
size:: S

## Check it
id:: gate1
kind:: gate
accept:: you: try it on your phone

## Old stuff
id:: old
status:: blocked

Parked: Concept work with prose accept lines. Unpark by giving its tasks run: checks first.

### Old task
id:: oldtask
size:: S
code:: README.md
accept:: the concept reads well
status:: blocked
"""


@pytest.fixture()
def env(tmp_path, monkeypatch):
    home = tmp_path / "hermes"
    (home / "kanban" / "boards" / "lanes").mkdir(parents=True)
    v = tmp_path / "vault"
    (v / "Projects" / "Dog").mkdir(parents=True)
    (v / P).write_text(PLAN)
    from plangraph import overlays, service
    monkeypatch.setattr(overlays, "HERMES", home)
    monkeypatch.setattr(service, "VAULT", v)
    monkeypatch.setenv("PLANGRAPH_JOURNAL_DIR", str(tmp_path / "j"))
    monkeypatch.setattr(service, "CACHE_VIEWS", True)
    service._VIEW_CACHE.clear()
    yield v
    service._VIEW_CACHE.clear()


def _nodes():
    from plangraph import service
    return {n["id"]: n for n in service.view(P)["nodes"]}


def test_ready_to_send_matches_dispatch(env):
    """Every ready leaf is `go` or `held` with a reason, and the `go` set is exactly what dispatch would not skip."""
    from plangraph import dispatch
    by = _nodes()
    go = sorted(i for i, n in by.items() if (n.get("send") or {}).get("state") == "go")
    cards = dispatch.plan_cards(P, nodes=[i for i, n in by.items() if "send" in n])["cards"]
    dispatchable = sorted(c["node"] for c in cards if not c["skip"])
    from plangraph import service
    plan = service.load_plan(service.VAULT, P)
    from plangraph.analysis import send_problems
    dispatchable = [i for i in dispatchable if not send_problems(plan, i)]
    assert go == dispatchable == ["clean"]


def test_held_nodes_say_why_in_plain_words(env):
    by = _nodes()
    assert by["clasher"]["send"]["code"] == "clash"
    assert "in-flight" in by["clasher"]["send"]["why"] and "Inflight" in by["clasher"]["send"]["why"]
    assert by["huge"]["send"]["code"] == "too_big"
    assert "too big" in by["huge"]["send"]["why"] and "machine" in by["huge"]["send"]["why"]
    assert by["mine"]["send"]["code"] == "yours"
    assert by["bare"]["send"]["code"] == "no_accept"
    assert by["gate1"]["send"]["code"] == "gate"
    for n in by.values():
        if (n.get("send") or {}).get("state") == "held":
            assert n["send"]["why"].strip()


def test_two_clashing_ready_tasks_send_one_not_both(env):
    """Two ready tasks that share a file: the first goes, the second is held behind it (dispatch's `taken` rule)."""
    (env / P).write_text(PLAN.replace("card:: t_aaaa1111\nstatus:: active\n", ""))
    by = _nodes()
    states = {i: by[i]["send"]["state"] for i in ("inflight", "clasher")}
    assert sorted(states.values()) == ["go", "held"]
    held = next(i for i, s in states.items() if s == "held")
    assert "goes out first" in by[held]["send"]["why"]


def test_needs_classes(env):
    by = _nodes()
    assert by["gate1"]["need"]["class"] == "your_check"
    assert by["oldtask"]["need"]["class"] == "parked"
    pk = by["oldtask"]["need"]["parked_by"]
    assert pk["id"] == "old" and "Unpark by giving its tasks run: checks first" in pk["reason"]
    assert "need" not in by["clean"]


def test_gate_turn_moves_it_off_the_owner(env):
    """`turn:: agent` / `turn:: waiting` gates are not the owner's today: their own class, with the first you_do line."""
    gate = "## Check it\nid:: gate1\nkind:: gate\naccept:: you: try it on your phone\n"
    (env / P).write_text(PLAN.replace(gate, gate + "turn:: agent\nyou_do:: Nothing yet: your agent should first   plan it.\nyou_do:: Then (5 min): read it.\n"))
    n = _nodes()["gate1"]["need"]
    assert n["class"] == "agent" and n["reason"] == "Nothing yet: your agent should first plan it."
    (env / P).write_text(PLAN.replace(gate, gate + "turn:: Waiting\n"))
    n = _nodes()["gate1"]["need"]
    assert n["class"] == "waiting" and n["reason"] == ""


def test_unknown_gate_turn_stays_yours(env):
    """A misspelt or owner turn never hides a check: anything but agent/waiting is still the owner's."""
    gate = "## Check it\nid:: gate1\nkind:: gate\naccept:: you: try it on your phone\n"
    for t in ("you", "agnet", ""):
        (env / P).write_text(PLAN.replace(gate, gate + f"turn:: {t}\n"))
        assert _nodes()["gate1"]["need"]["class"] == "your_check", t


def test_blocked_without_parked_section_is_a_problem(env):
    (env / P).write_text(PLAN.replace("## Old stuff\nid:: old\nstatus:: blocked\n", "## Old stuff\nid:: old\n"))
    assert _nodes()["oldtask"]["need"]["class"] == "problem"


def test_stop_reasons_are_not_cut_at_140(env, monkeypatch):
    from plangraph import factory
    assert factory.STOP_CAP >= 2000
    long = ("Owner, pick one: (a) add App.tsx to the envelope node's code:: for a small mount point, or (b) accept the "
            "component and endpoint here and add a follow-up 'mount envelope' node. " * 3)
    assert len(long) > 400
    src = open(factory.__file__).read()
    assert "[:140]" not in src, "a stop reason is still cut at 140"


def test_stopped_card_reason_whole(env, monkeypatch):
    from plangraph import factory, overlays, service
    long = "x" * 100 + " Owner, pick one: (a) add App.tsx to code:: or (b) add a follow-up mount node. " + "y" * 600
    card = "t_bbbb2222"
    (env / P).write_text(PLAN.replace("## Clean\nid:: clean\n", f"## Clean\nid:: clean\ncard:: {card}\nstatus:: active\n"))
    monkeypatch.setattr(overlays, "kanban_lookup", lambda ids: {card: {"board": "lanes", "title": "t", "status": "blocked",
                         "assignee": "builder", "branch": "", "completed_at": None, "started_at": None, "result": "",
                         "last_run": {"status": "blocked", "outcome": "blocked", "summary": long, "ended_at": None, "started_at": None}}} if card in ids else {})
    service._VIEW_CACHE.clear()
    p = _nodes()["clean"]["pipeline"]
    assert p["stage"] == "stopped"
    assert long in p["reasons"][0]
    assert _nodes()["clean"]["need"]["class"] == "problem"


def test_view_is_cached_and_invalidated_by_a_plan_edit(env):
    from plangraph import service
    service.view(P)
    calls = []
    real = service._view
    service._view = lambda *a, **k: (calls.append(1), real(*a, **k))[1]
    try:
        service.view(P)
        service.view(P)
        assert calls == []                      # warm: nothing recomputed
        f = env / P
        f.write_text(PLAN.replace("## Clean", "## Cleaner"))
        os.utime(f, (time.time() + 5, time.time() + 5))
        v = service.view(P)
        assert calls == [1]                     # the edit was seen
        assert any(n["title"] == "Cleaner" for n in v["nodes"])
    finally:
        service._view = real


def test_view_cache_invalidated_by_journal_write(env):
    from plangraph import journal, service
    service.view(P)
    calls = []
    real = service._view
    service._view = lambda *a, **k: (calls.append(1), real(*a, **k))[1]
    try:
        journal.emit("factory.heartbeat", P, "factory", None)
        service.view(P)
        assert calls == [1]
    finally:
        service._view = real


def test_cached_view_copy_is_isolated(env):
    from plangraph import service
    a = service.view(P)
    a["nodes"][0]["title"] = "MUTATED"
    assert service.view(P)["nodes"][0]["title"] != "MUTATED"


def _repo(tmp_path):
    r = tmp_path / "repo"
    r.mkdir()
    run = lambda *a: subprocess.run(["git", "-C", str(r), *a], check=True, capture_output=True)
    run("init", "-q", "-b", "main")
    run("config", "user.email", "t@t")
    run("config", "user.name", "t")
    (r / "a.py").write_text("x = 1\n")
    (r / "d").mkdir()
    (r / "d" / "b.py").write_text("y = 2\n")
    run("add", ".")
    run("commit", "-qm", "init")
    return r, run


def test_anchor_exists_at_reads_the_tree_once(tmp_path, monkeypatch):
    """Hundreds of anchors cost one `git ls-tree`, not one `cat-file` each; answers match the ref's tree."""
    from plangraph import overlays
    r, run = _repo(tmp_path)
    overlays._TREE_CACHE.clear()
    overlays._SHA_CACHE.clear()
    seen = []
    real = overlays._git
    monkeypatch.setattr(overlays, "_git", lambda repo, *a, **k: (seen.append(a[0]), real(repo, *a, **k))[1])
    for _ in range(50):
        assert overlays.anchor_exists_at(str(r), "a.py", "main")
        assert overlays.anchor_exists_at(str(r), "d/", "main")
        assert not overlays.anchor_exists_at(str(r), "nope.py", "main")
    assert seen.count("ls-tree") == 1
    # a file only in the working tree is not at the ref
    (r / "new.py").write_text("z = 3\n")
    assert not overlays.anchor_exists_at(str(r), "new.py", "main")
    run("add", ".")
    run("commit", "-qm", "more")
    overlays._SHA_CACHE.clear()
    assert overlays.anchor_exists_at(str(r), "new.py", "main")


def test_plan_view_is_fast_when_warm(env):
    from plangraph import service
    service.view(P)
    t = time.perf_counter()
    for _ in range(5):
        service.view(P, shared=True)
    assert (time.perf_counter() - t) / 5 < 0.3
