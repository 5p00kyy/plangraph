"""The meta gate: the `meta` op writes the plan's own frontmatter — autonomy,
flow, autosend, reviewer, assignee, workspace — so an apply actor (MCP plan_apply, web apply, CLI apply)
could put a plan on `autonomy: auto` with no owner gate. Those keys are now held as proposals: the gate
lives in `proposals.needs_proposal` (META_GATED_FIELDS), `service.apply_or_propose` consults it, and the
owner still lands the change by accepting the one stored proposal. The gate also holds values that are not
strings (a JSON false/true/number on `autosend`) and any edit that moves a switch by other means — an `undo`
of a revision that set or removed one. Scratch vault, scratch journal."""
import shutil
from pathlib import Path

import pytest

FIX = Path(__file__).parent / "fixtures" / "vault"
P = "Projects/Demo/Plan.md"
GATED = ("autonomy", "flow", "autosend", "reviewer", "assignee", "workspace")


@pytest.fixture()
def env(tmp_path, monkeypatch):
    d = tmp_path / "vault"
    shutil.copytree(FIX, d)
    (d / ".plangraph-scratch").write_text("")
    monkeypatch.setenv("PLANGRAPH_JOURNAL_DIR", str(tmp_path / "journal"))
    from plangraph import journal, proposals, service
    monkeypatch.setattr(service, "VAULT", d)
    journal.last_error = None
    return proposals, service, journal, d


def _meta(field, value: object = "auto"):
    return {"op": "meta", "field": field, "value": value}


def _text(d, path=P):
    return (d / path).read_text(encoding="utf-8")


def _with_autonomy_off(d):
    """The plan already says `autonomy: off`, so a gate can name what is currently set."""
    (d / P).write_text(_text(d).replace("---\ntype: plan\n", "---\ntype: plan\nautonomy: off\n", 1),
                       encoding="utf-8")


# ------------------------------------------------------------------------------------------- the gate --
@pytest.mark.parametrize("field", GATED)
def test_every_gated_meta_key_is_held(env, field):
    proposals, *_ = env
    gates = proposals.needs_proposal(P, [_meta(field)], actor="mcp")
    assert len(gates) == 1, gates
    assert field in gates[0] and gates[0].startswith("it "), gates


def test_the_inbox_i2_repro_is_now_gated(env):
    """Inbox i2: needs_proposal(p, [{meta autonomy auto}], actor='mcp') used to return []."""
    proposals, svc, *_ = env
    ops = [{"op": "meta", "field": "autonomy", "value": "auto"}]
    assert proposals.needs_proposal(P, ops, actor="mcp")
    assert svc.needs_proposal(P, ops, actor="mcp")


def test_gate_names_the_change_in_plain_words(env):
    proposals, *_ = env
    _with_autonomy_off(env[3])
    (g,) = proposals.needs_proposal(P, [_meta("autonomy")], actor="mcp")
    assert g == "it changes the plan's autonomy to 'auto' (currently 'off')", g


def test_removal_of_a_gated_key_is_held_too(env):
    proposals, *_ = env
    _with_autonomy_off(env[3])
    (g,) = proposals.needs_proposal(P, [_meta("autonomy", None)], actor="mcp")
    assert g == "it removes the plan's autonomy (currently 'off')", g
    # removing a key that isn't set is still a statement about the plan's switches
    (g,) = proposals.needs_proposal(P, [_meta("flow", None)], actor="mcp")
    assert g == "it removes the plan's flow (currently not set)", g


def test_the_gate_does_not_care_who_the_actor_is(env):
    proposals, *_ = env
    for actor in ("mcp", "cli", "web", ""):
        assert proposals.needs_proposal(P, [_meta("assignee", "worker")], actor=actor), actor


def test_the_gate_is_case_insensitive_on_the_key(env):
    proposals, *_ = env
    assert proposals.needs_proposal(P, [_meta("Autonomy")], actor="mcp")


def test_a_model_draft_gate_and_a_meta_gate_stack(env):
    proposals, *_ = env
    gates = proposals.needs_proposal(P, [_meta("workspace", "dir:/x")], source="draft", actor="mcp")
    assert any("model draft" in g for g in gates)
    assert any("workspace" in g for g in gates)


def test_non_gated_meta_keys_and_plain_ops_are_not_held(env):
    proposals, svc, *_ = env
    assert proposals.needs_proposal(P, [_meta("board", "demo")], actor="mcp") == []
    assert proposals.needs_proposal(P, [{"op": "set", "node": "api", "field": "size", "value": "L"}],
                                    actor="mcp") == []
    out = svc.apply_or_propose(P, [_meta("board", "demo")], actor="mcp")
    assert out["applied"] is True and "board: demo" in _text(env[3])


# ------------------------------------------------------------------------------------------------ apply --
def test_apply_or_propose_holds_meta_autonomy_and_writes_nothing(env):
    proposals, svc, journal, d = env
    before = (d / P).read_bytes()
    out = svc.apply_or_propose(P, [_meta("autonomy")], actor="mcp")
    assert out["applied"] is False
    assert "autonomy" in " ".join(out["gates"])
    assert (d / P).read_bytes() == before                     # the plan is untouched
    assert journal.revisions(P) == []
    (p,) = proposals.list_proposals(P)
    assert p["gates"] == out["gates"] and p["ops"] == [_meta("autonomy")]
    assert any(line.startswith("Needs your say because ") and "autonomy" in line
               for line in p["impact"]), p["impact"]


def test_the_owner_lands_it_by_accepting_the_proposal(env):
    proposals, svc, journal, d = env
    out = svc.apply_or_propose(P, [_meta("autonomy")], actor="mcp", reason="the demo runs itself")
    (p,) = proposals.list_proposals(P)
    res = proposals.accept(P, p["id"], actor="owner")
    assert res["proposal"]["status"] == "accepted"
    assert "autonomy: auto" in _text(d)
    (rev,) = journal.revisions(P)
    assert rev["actor"] == "owner" and len(rev["ops"]) == 1
    assert res["result"]["revision"] == rev["rev"]
    assert proposals.list_proposals(P) == [] and svc.needs_proposal(P, [_meta("autonomy")], actor="mcp")


# --------------------------------------------------------------- values that are not strings --------
@pytest.mark.parametrize("value", [False, True, 1])
def test_bool_and_int_values_on_a_gated_key_are_held_and_land(env, value):
    """A JSON false/true/number (the natural value for `autosend` from MCP or the web) used to raise
    TypeError in the gate, which assumed a non-string value was a list."""
    proposals, svc, journal, d = env
    gates = proposals.needs_proposal(P, [_meta("autosend", value)], actor="mcp")
    assert len(gates) == 1 and "autosend" in gates[0], gates
    before = (d / P).read_bytes()
    out = svc.apply_or_propose(P, [_meta("autosend", value)], actor="mcp", reason="the autosend switch")
    assert out["applied"] is False
    assert (d / P).read_bytes() == before
    (p,) = proposals.list_proposals(P)
    res = proposals.accept(P, p["id"], actor="owner")
    assert res["proposal"]["status"] == "accepted"
    assert f"autosend: {value}" in _text(d)


def test_a_dict_value_does_not_crash_the_gate(env):
    proposals, *_ = env
    gates = proposals.needs_proposal(P, [_meta("flow", {"a": 1})], actor="mcp")
    assert len(gates) == 1 and "flow" in gates[0], gates


# ------------------------------------------------------------------------------------------ undo -----
def test_undo_of_a_revision_that_moved_a_switch_is_held(env):
    """An agent undoes the owner's `autonomy: off` revision and the plan is silently back on auto: the gate
    must hold the undo, not only the meta op."""
    proposals, svc, journal, d = env
    svc.apply(P, [_meta("autonomy")], actor="owner")                        # rev A: autonomy auto
    svc.apply(P, [_meta("autonomy", "off")], actor="owner")                 # rev B: autonomy off
    (rev_a, rev_b) = journal.revisions(P)
    assert "autonomy: off" in _text(d)
    out = svc.apply_or_propose(P, [{"op": "undo", "rev": rev_b["rev"]}], actor="mcp")
    assert out["applied"] is False
    assert out["gates"] == ["it changes the plan's autonomy to 'auto' (currently 'off')"], out["gates"]
    assert "autonomy: off" in _text(d) and "autonomy: auto" not in _text(d)  # the plan is untouched
    assert journal.revisions(P) == [rev_a, rev_b]                           # no third revision
    (p,) = proposals.list_proposals(P)
    assert p["ops"] == [{"op": "undo", "rev": rev_b["rev"]}]
    res = proposals.accept(P, p["id"], actor="owner")
    assert res["proposal"]["status"] == "accepted"
    assert "autonomy: auto" in _text(d) and "autonomy: off" not in _text(d)


def test_undo_of_a_plain_revision_is_still_applied(env):
    proposals, svc, journal, d = env
    svc.apply(P, [{"op": "set", "node": "api", "field": "size", "value": "XL", "reason": "bigger"}],
              actor="owner")
    (rev,) = journal.revisions(P)
    out = svc.apply_or_propose(P, [{"op": "undo", "rev": rev["rev"]}], actor="mcp")
    assert out["applied"] is True
    assert "size:: XL" not in _text(d) and "size:: M" in _text(d)           # the undo really reverted it


def test_a_batch_with_a_gated_meta_is_held_whole_and_lands_whole(env):
    proposals, svc, journal, d = env
    batch = [{"op": "set", "node": "api", "field": "size", "value": "XL", "reason": "bigger"}, _meta("flow", "lane")]
    assert "size:: XL" not in _text(d)
    out = svc.apply_or_propose(P, batch, actor="mcp")
    assert out["applied"] is False and "flow" in " ".join(out["gates"])
    assert "size:: XL" not in _text(d)                         # all-or-nothing: the plain op is held with it
    (p,) = proposals.list_proposals(P)
    assert p["ops"] == batch
    res = proposals.accept(P, p["id"], actor="owner")
    assert "size:: XL" in _text(d) and "flow: lane" in _text(d)
    (rev,) = journal.revisions(P)                             # ONE revision for the whole batch
    assert len(rev["ops"]) == 2 and res["result"]["revision"] == rev["rev"]
