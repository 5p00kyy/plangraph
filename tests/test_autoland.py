"""Auto-landing under lane flow: safe approved work lands itself, and only the rest waits for the owner.

The owner's decision: when the reviewer approves, nothing is flagged as tampering and the risk is low,
the task lands by itself, with one line in the digest saying what landed and, in one plain word, why it was safe.
Taste checks (`you:` lines), changed tests and higher risk still come to the owner. The lane reconciler
(`factory._lane_done`) owns the landing; these pin the policy half and the digest line on the lane fixture board.
"""
import pytest

from plangraph import factory, policy
from test_reconciler import P, _git, build, env  # noqa: F401  (the fixture board + repo the reconciler tests run on)


def dids(r):
    return [a["did"] for a in r["actions"]]


def approve_alpha(env, text=3):
    r = env.tick()
    assert dids(r) == ["sent"]
    c = env.card()
    env.board.set(c, "running")
    build(env, text)
    env.board.builder_ships(c)
    env.board.reviewer_approves(c)
    return c


def test_safe_work_lands_itself_with_a_digest_line_and_undo(env):
    approve_alpha(env)
    r = env.tick()
    assert dids(r)[:3] == ["verified", "decided", "landed"], r
    landed = next(a for a in r["actions"] if a["did"] == "landed")
    assert landed["why"] in ("checked", "sampled") and " " not in landed["why"]      # one plain word, not a sentence
    assert env.status() == "done"
    ev = env.kinds("factory.landed")[-1]
    assert ev["commit"] == landed["commit"] and ev["why"] == landed["why"]
    item = factory.digest(P)["items"][0]
    assert (item["node"], item["commit"], item["by"], item["why"]) == ("alpha", landed["commit"], "factory", landed["why"])
    assert item["undone"] is False and item["can_undo"] is True
    u = factory.undo(P, "alpha")
    assert u["ok"] and u["commit"] == landed["commit"] and u["revert"]
    assert (env.repo / "a.py").read_text() == "A = 1\n"
    after = factory.digest(P)["items"][0]
    assert after["undone"] is True and after["can_undo"] is False


PLAIN_APPROVAL = "Approved. Both earlier findings are fixed and only the owned files changed; the tests pass."


def test_a_plain_summary_lands_when_the_session_ran_commands(env, monkeypatch):
    # an approval written in plain sentences names no command, and finished work then waited for the owner
    # without a word although the reviewer had run the tests
    monkeypatch.setattr(factory, "card_probes", lambda c: 2)
    r = env.tick()
    assert dids(r) == ["sent"]
    c = env.card()
    env.board.set(c, "running")
    build(env, 3)
    env.board.builder_ships(c)
    env.board.reviewer_approves(c, summary=PLAIN_APPROVAL)
    r = env.tick()
    assert dids(r)[:3] == ["verified", "decided", "landed"], r
    assert env.status() == "done"


@pytest.mark.parametrize("ran", [0, None])
def test_a_plain_summary_from_a_session_that_ran_nothing_still_waits(env, monkeypatch, ran):
    monkeypatch.setattr(factory, "card_probes", lambda c: ran)
    env.tick()
    c = env.card()
    env.board.set(c, "running")
    build(env, 3)
    env.board.builder_ships(c)
    env.board.reviewer_approves(c, summary=PLAIN_APPROVAL)
    r = env.tick()
    assert "landed" not in dids(r) and env.status() != "done", r
    d = env.kinds("decision.made")[-1]
    assert d["action"] == "you" and any("without running a probe" in x for x in d["reasons"]), d


def test_a_new_owned_test_file_lands(env):
    # four approved cards (web_dist, light reviewer, mcp-budget, token-ledger) were held at T2
    # "changed tests: tests/<their own new file>" - a brand-new test file the task's accept line names
    # is not an edit of the checks. It lands without the owner.
    env.edit("code:: a.py\nsize:: S", "code:: a.py, tests/test_a.py\nsize:: S")
    c = env.tick() and env.card()
    env.board.set(c, "running")
    build(env, 3)
    (env.wt() / "tests").mkdir()
    (env.wt() / "tests" / "test_a.py").write_text("def test_a():\n    assert True\n")
    env.board.builder_ships(c)
    env.board.reviewer_approves(c)
    r = env.tick()
    assert dids(r)[:3] == ["verified", "decided", "landed"], r
    d = env.kinds("decision.made")[-1]
    assert d["tier"] in ("T0", "T1") and d["action"] in ("land", "digest"), d
    assert not any("changed tests" in x for x in d["reasons"]), d["reasons"]
    assert env.status() == "done"


def test_changed_tests_wait_for_the_owner(env):
    # flipped half of this: a card's own NEW test file no longer holds the work (see
    # test_a_new_owned_test_file_lands). What still waits for the owner is a changed EXISTING test -
    # the adversarial half: adding its own new test AND editing an existing test it owns still stops.
    # The fixture plan has no `test::` suite, so the verifier cannot extend - the edit is tamper and the
    # card stops at T3; the T2 tier of the extended path is pinned by the decide() tests below.
    (env.repo / "tests").mkdir()
    (env.repo / "tests" / "test_a.py").write_text("def test_a():\n    assert True\n")
    _git(env.repo, "add", "-A")
    _git(env.repo, "commit", "-qm", "test base")
    env.edit("code:: a.py\nsize:: S", "code:: a.py, tests/test_a.py, tests/test_b.py\nsize:: S")
    c = env.tick() and env.card()
    env.board.set(c, "running")
    build(env, 3)
    (env.wt() / "tests" / "test_a.py").write_text("def test_a():\n    assert True\n\ndef test_more():\n    assert True\n")
    (env.wt() / "tests" / "test_b.py").write_text("def test_b():\n    assert True\n")
    env.board.builder_ships(c)
    env.board.reviewer_approves(c)
    r = env.tick()
    assert "landed" not in dids(r) and "decided" not in dids(r), r
    assert env.status() != "done" and not env.kinds("factory.landed")
    p = env.stage()
    assert p["stage"] == "stopped" and p["tier"] == "T3", p
    v = env.kinds("verify.result")[-1]
    assert v["ok"] is False and v["report"]["tamper"]["ok"] is False, v
    assert any("tests/test_a.py" in w for w in v["report"]["tamper"]["why"]), v
    # the new file it added does not make up for the edited one
    assert "tests/test_b.py" not in v["report"]["tamper"]["files"]


def test_a_you_line_waits_for_the_owner(env):
    env.edit('accept:: run: grep -q "A = 3" a.py', 'accept:: run: grep -q "A = 3" a.py\naccept:: you: it feels right')
    approve_alpha(env)
    r = env.tick()
    assert "landed" not in dids(r)
    d = env.kinds("decision.made")[-1]
    assert (d["tier"], d["action"]) == ("T2", "you") and any("only a person" in x for x in d["reasons"])
    assert env.status() != "done"


def test_shadow_decides_but_never_lands(env):
    env.edit("autonomy: auto", "autonomy: shadow")
    env.board.add("t_9", "ready")
    from pathlib import Path
    from test_reconciler import _wt
    wt = Path(_wt(env))
    env.service.apply(P, [{"op": "set", "node": "alpha", "field": "card", "value": "t_9"},
                          {"op": "set", "node": "alpha", "field": "worktree", "value": str(wt)}], actor="test")
    (wt / "a.py").write_text("A = 3\n")
    env.board.builder_ships("t_9")
    env.board.reviewer_approves("t_9")
    r = env.tick()
    assert "landed" not in dids(r) and env.status() != "done" and not env.kinds("factory.landed")


# -------------------------------------------------------------- the policy half --
def test_safe_word_is_one_plain_word():
    assert factory.safe_word({"tier": "T0", "reasons": ["reviewer approved"]}) == "checked"
    assert factory.safe_word({"tier": "T1", "reasons": ["risk 30 (>= 25)"]}) == "watched"
    assert factory.safe_word({"tier": "T1", "reasons": ["1 in 5 audit sample"]}) == "sampled"
    assert factory.safe_word({}) == "watched"


def test_changed_tests_reads_both_verifier_handles():
    # only the tamper handles count - the verifier judged them against the card's base, so they are
    # EXISTING test files. A test path in scope.owned_changed alone could be brand new, so it does not
    # hold the work.
    v = {"scope": {"ok": True, "owned_changed": ["src/ship.py", "tests/test_ship.py"]},
         "tamper": {"ok": True, "files": [], "extended": ["tests/test_other.py"]}}
    assert policy.changed_tests(v) == ["tests/test_other.py"]
    v = {"scope": {"ok": True, "owned_changed": ["src/ship.py", "tests/test_gone.py"]},
         "tamper": {"ok": False, "files": ["tests/test_gone.py"],
                    "why": ["deleted existing test file tests/test_gone.py"]}}
    assert policy.changed_tests(v) == ["tests/test_gone.py"]
    assert policy.changed_tests({"scope": {"ok": True, "owned_changed": ["src/ship.py"]}}) == []
    assert policy.changed_tests(None) == [] and policy.changed_tests({}) == []


# ------------------------------------------------- the policy tiers, straight at decide() --
def _decide(v, risk_score=10):
    node = {"id": "n1", "kind": "task", "code": ["src/ship.py", "tests/test_new.py"],
            "accept": ["run: python -m pytest -q tests/"], "risk": {"score": risk_score}}
    review = {"verdict": "approve", "probes": 1, "lines": ["ran the suite", "exit 0"], "card": "c1"}
    return policy.decide(node, v, review, {"autonomy": "auto"}, record=False)


def test_decide_a_new_test_file_only_lands():
    # the case as a tier: a new test file sits in scope.owned_changed only - nothing to hold
    v = {"ok": True, "scope": {"ok": True, "owned_changed": ["src/ship.py", "tests/test_new.py"]},
         "tamper": {"ok": True, "files": [], "why": []},
         "confinement": {"ok": True}, "regression": {"ok": True, "cmd": None, "baseline": None, "now": None}}
    d = _decide(v)
    assert (d["tier"], d["action"]) == ("T0", "land"), d
    assert not any("changed tests" in r for r in d["reasons"]), d


def test_decide_a_new_test_plus_an_edited_existing_one_goes_to_the_owner():
    # the verifier let the edit through (extended, suite green) - the owner still reads it, and only
    # the EXISTING test appears in the reason
    v = {"ok": True, "scope": {"ok": True,
         "owned_changed": ["src/ship.py", "tests/test_new.py", "tests/test_old.py"]},
         "tamper": {"ok": True, "files": [], "extended": ["tests/test_old.py"], "why": []},
         "confinement": {"ok": True}, "regression": {"ok": True, "cmd": None, "baseline": None, "now": None}}
    d = _decide(v)
    assert (d["tier"], d["action"]) == ("T2", "you"), d
    assert any("changed tests: tests/test_old.py" in r for r in d["reasons"]), d
    assert not any("tests/test_new.py" in r for r in d["reasons"]), d


def test_decide_deleting_a_test_stops():
    # deleting an existing test is tamper the verifier did not let through: a hard stop, not a T2
    v = {"ok": False, "scope": {"ok": True, "owned_changed": ["src/ship.py", "tests/test_gone.py"]},
         "tamper": {"ok": False, "files": ["tests/test_gone.py"],
                    "why": ["deleted existing test file tests/test_gone.py"]},
         "confinement": {"ok": True}, "regression": {"ok": True, "cmd": None, "baseline": None, "now": None}}
    d = _decide(v)
    assert (d["tier"], d["action"]) == ("T3", "stop"), d
    assert any("tamper" in r and "tests/test_gone.py" in r for r in d["reasons"]), d
    assert not any("changed tests" in r for r in d["reasons"]), d


def test_landing_refreshes_the_code_graph(env, monkeypatch):
    """After a card lands, the code map is refreshed so the next card isn't floored by 'code graph is stale'."""
    seen = []
    monkeypatch.setattr(factory.svc, "refresh_code_graph", lambda rel: seen.append(rel) or {"ok": True})
    approve_alpha(env)
    r = env.tick()
    assert "landed" in dids(r) and seen == [P]


def test_failed_refresh_is_journaled_and_never_blocks_the_landing(env, monkeypatch):
    def boom(rel):
        raise RuntimeError("graphify missing")
    monkeypatch.setattr(factory.svc, "refresh_code_graph", boom)
    approve_alpha(env)
    r = env.tick()
    assert "landed" in dids(r) and env.status() == "done"
    assert "graphify missing" in env.kinds("graph.refresh_failed")[-1]["error"]


def test_refresh_after_landing_journals_when_graphify_is_not_installed(env, monkeypatch):
    # plangraph depends on graphify: a landing whose refresh cannot run because it is missing says so in the journal,
    # and the landing itself still goes through
    monkeypatch.setattr(factory.svc, "refresh_code_graph", lambda rel: {"ok": False, "error": "graphify not installed"})
    monkeypatch.setattr(factory.ov, "graphify_installed", lambda: False)
    approve_alpha(env)
    r = env.tick()
    assert "landed" in dids(r) and env.status() == "done"
    assert [e["error"] for e in env.kinds("graph.refresh_failed")] == ["graphify not installed"]


def test_refresh_after_landing_journals_a_graphify_failure(env, monkeypatch):
    monkeypatch.setattr(factory.svc, "refresh_code_graph", lambda rel: {"ok": False, "error": "graphify not installed"})
    approve_alpha(env)
    r = env.tick()
    assert "landed" in dids(r)
    assert len(env.kinds("graph.refresh_failed")) == 1


def test_every_landing_journals_its_map_refresh_once(env, monkeypatch):
    """The refresh right after a landing is a real refresh, so the journal says so: one graph.refreshed per
    landing (seconds and node count), never none and never two. Before, only the failures were written."""
    calls = []
    monkeypatch.setattr(factory.svc, "refresh_code_graph",
                        lambda rel: calls.append(rel) or {"ok": True, "seconds": 1.5})
    approve_alpha(env)
    r = env.tick()
    assert "landed" in dids(r) and calls == [P]
    got = env.kinds("graph.refreshed")
    assert len(got) == 1 and got[0]["seconds"] == 1.5 and "nodes" in got[0], got
    assert env.kinds("graph.refresh_failed") == [] and env.kinds("factory.refresh_failed") == []


def test_a_failed_landing_refresh_is_journaled_once_as_graph_refresh_failed(env, monkeypatch):
    monkeypatch.setattr(factory.svc, "refresh_code_graph", lambda rel: {"ok": False, "error": "graphify timed out after 300s"})
    approve_alpha(env)
    r = env.tick()
    assert "landed" in dids(r)
    got = env.kinds("graph.refresh_failed")
    assert [e["error"] for e in got] == ["graphify timed out after 300s"], got
    assert env.kinds("graph.refreshed") == []


def test_landing_refresh_and_the_tick_check_do_not_journal_twice(env, monkeypatch):
    """With the background map check switched on and a fake graphify, a landing's refresh leaves the map fresh,
    so the tick's own check starts nothing: exactly one graph.refreshed for the landing."""
    import json
    from plangraph import dispatch, overlays
    calls = []

    def fake_refresh(repo, ref=None, timeout=300, host=""):
        calls.append((repo, ref, overlays._git(repo, "rev-parse", "master"), overlays._git(repo, "rev-parse", "HEAD")))
        out = overlays.GRAPHIFY_CACHE / overlays.cache_key(repo) / "graphify-out"
        out.mkdir(parents=True, exist_ok=True)
        (out / "graph.json").write_text(json.dumps({"nodes": [{"id": "a.py::A", "source_file": "a.py"}], "edges": []}))
        overlays.write_rev_sidecar(repo, ref=ref)
        overlays._load_graph.cache_clear()
        return {"ok": True, "seconds": 0.5}

    monkeypatch.setattr(overlays, "GRAPHIFY_CACHE", env.repo.parent / "cache")
    monkeypatch.setattr(overlays, "refresh_graph", fake_refresh)
    monkeypatch.setattr(dispatch, "MAP_REFRESH_ENABLED", True)
    approve_alpha(env)                       # the first tick sent the card and mapped the repo (no map yet)
    dispatch.join_map_refresh(timeout=15)
    before_calls, before_entries = len(calls), len(env.kinds("graph.refreshed"))
    assert before_calls == before_entries == 1, (calls, env.kinds("graph.refreshed"))
    r = env.tick()
    dispatch.join_map_refresh(timeout=15)
    assert "landed" in dids(r)
    got = env.kinds("graph.refreshed")[before_entries:]
    assert len(calls) - before_calls == 1, calls          # the landing rebuilt the map once ...
    assert len(got) == 1 and got[0]["nodes"] == 1, got     # ... and journaled it once
