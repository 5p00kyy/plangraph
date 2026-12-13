"""The plan-reference check also reports added lines that cite a plan decision by id.

A decision id is the id of a plan node whose ``kind`` is decision. It is read from the plan the card
belongs to (never a fixed prefix) and counts as a whole word, so a longer word that merely starts
with it, or carries it inside a longer hyphenated token, is left alone.

The ids the tests cite are joined at run time: written this way this file carries none of them
itself and is never a trace of its own (the check reads this file's own added lines).
"""
import pytest

from plangraph import service, verify
from tests.test_verify_run import Env, commit  # noqa: F401  (the tmp git repo harness)

DEC = "d-" + "review"      # a decision of the fixture plan, cited the way a comment cites one
WORD = "review"            # the letters DEC ends with, so `mid-` + WORD is a longer word
REV = "rev-" + "one"       # a second decision: nothing about its name is a fixed prefix


@pytest.fixture()
def env(tmp_path, monkeypatch):
    return Env(tmp_path, monkeypatch)


def _write_plan(env, decisions=(), code="src/ship.py"):
    """The Env plan plus one decision node per id in `decisions`, so a comment can cite one."""
    nodes = "".join(f"\n## Decided {n}\nid:: {n}\nkind:: decision\naccept:: you: the owner decides\n"
                    for n in decisions)
    (env.vault / env.plan).write_text(
        f"---\ntype: plan\nworkspace: dir:{env.repo}\n---\n# Game\n\n"
        f"## Ship\nid:: ship\ncode:: {code}\naccept:: run: true\n{nodes}")


# ---- an added comment naming a decision is a finding ----------------------------------------------
def test_a_comment_citing_a_decision_is_a_finding(env):
    _write_plan(env, decisions=[DEC])
    (env.repo / "src" / "ship.py").write_text(f"X = 1\n\n# {DEC}: one reviewer for every role\n")
    r = env.verify()
    assert r["ok"] is False
    tr = r["traces"]
    assert tr["ok"] is False and tr["files"] == ["src/ship.py"] and tr["count"] == 1
    assert tr["reason"] == f"src/ship.py:3: {verify.TRACE_MESSAGE}"
    assert "plan traces found" in r["summary"]
    text = verify.format_report(r)
    assert "src/ship.py:3" in text and verify.TRACE_MESSAGE in text


def test_a_docstring_line_citing_a_decision_is_a_finding(env):
    _write_plan(env, decisions=[DEC])
    (env.repo / "src" / "ship.py").write_text(
        f'X = 1\n\n"""What {DEC} asks for: one reviewer for every role."""\n')
    r = env.verify()
    assert r["ok"] is False
    assert r["traces"]["reason"] == f"src/ship.py:3: {verify.TRACE_MESSAGE}"


def test_the_same_comment_is_not_a_finding_when_the_plan_has_no_such_decision(env):
    _write_plan(env)                       # no decision node at all
    (env.repo / "src" / "ship.py").write_text(f"X = 1\n\n# {DEC}: one reviewer for every role\n")
    r = env.verify()
    assert r["ok"] is True
    assert "traces" not in r
    assert "traces" not in verify.format_report(r) and "traces" not in r["summary"]


def test_the_id_is_read_from_the_plan_and_not_from_a_fixed_prefix(env):
    _write_plan(env, decisions=[REV])      # a decision whose id does not start with the usual letters
    (env.repo / "src" / "ship.py").write_text(f"X = 1\n\n# {REV} settles this\n")
    r = env.verify()
    assert r["ok"] is False
    assert r["traces"]["reason"] == f"src/ship.py:3: {verify.TRACE_MESSAGE}"


# ---- a longer word that merely carries the id is not a finding -------------------------------------
def test_a_longer_word_holding_the_id_is_not_a_finding(env):
    _write_plan(env, decisions=[DEC])
    (env.repo / "src" / "ship.py").write_text(
        f"X = 1\n\n# {'mid-' + WORD} and {DEC + 'er'} are ordinary words\n")
    r = env.verify()
    assert r["ok"] is True
    assert "traces" not in r


def test_the_id_inside_a_longer_hyphenated_token_is_not_a_finding(env):
    _write_plan(env, decisions=[DEC])
    (env.repo / "src" / "ship.py").write_text(f"X = 1\n\n# {DEC}-notes live next to this\n")
    r = env.verify()
    assert r["ok"] is True
    assert "traces" not in r


def test_a_decision_id_that_does_not_look_like_an_id_is_left_alone(env):
    # the rule trace_ids applies, for the same reason: `gate` is an ordinary word, so a plan
    # decision named that way is never looked for (an id needs TRACE_MIN_ID characters and a hyphen)
    _write_plan(env, decisions=["gate"])
    (env.repo / "src" / "ship.py").write_text("X = 1\n\n# the gate rejects this\n")
    r = env.verify()
    assert r["ok"] is True
    assert "traces" not in r


# ---- only added lines count ------------------------------------------------------------------------
def test_a_removed_line_citing_a_decision_is_not_a_finding(env):
    _write_plan(env, decisions=[DEC])
    (env.repo / "src" / "ship.py").write_text(f"X = 1\n\n# {DEC}: one reviewer for every role\n")
    commit(env.repo, "the id was already there")
    (env.repo / "src" / "ship.py").write_text("X = 1\n")
    r = env.verify()
    assert r["ok"] is True
    assert "traces" not in r


def test_an_old_line_citing_a_decision_is_not_a_finding(env):
    _write_plan(env, decisions=[DEC])
    (env.repo / "src" / "ship.py").write_text(f"X = 1  # {DEC} was here first\n")
    commit(env.repo, "the id was already there")
    (env.repo / "src" / "ship.py").write_text(f"X = 1  # {DEC} was here first\nY = 2\n")
    r = env.verify()
    assert r["ok"] is True
    assert "traces" not in r


# ---- code that is not a comment or docstring: one finding per line, never two ----------------------
def test_a_decision_id_in_a_string_literal_is_reported_once(env):
    _write_plan(env, decisions=[DEC])
    (env.repo / "src" / "ship.py").write_text(
        f'X = 1\n\nLABEL = "{DEC}"\nPAIR = "{DEC}", "{DEC}"\n')
    r = env.verify()
    assert r["ok"] is False
    tr = r["traces"]
    assert tr["files"] == ["src/ship.py"]
    assert tr["count"] == 2                       # two lines, one finding each
    assert tr["reason"] == (f"src/ship.py:3: {verify.TRACE_MESSAGE}\n"
                            f"src/ship.py:4: {verify.TRACE_MESSAGE}")


# ---- the pieces ------------------------------------------------------------------------------------
def test_decision_ids_are_the_plans_decision_nodes(env):
    _write_plan(env, decisions=[DEC, REV, "gate"])
    plan = service.load_plan(service.VAULT, env.plan)
    assert verify.decision_ids(plan) == {DEC, REV}


def test_trace_hit_reads_a_decision_id_as_a_whole_word():
    hit = verify.trace_hit
    assert hit(f"x = 1  # {DEC}: the plan says so", "", set(), {DEC}) is True
    assert hit(f"x = 1  # ({DEC})", "", set(), {DEC}) is True
    assert hit("x = 1  # no decision here", "", set(), {DEC}) is False
    assert hit(f"x = 1  # {'mid-' + WORD}", "", set(), {DEC}) is False
    assert hit(f"x = 1  # {DEC + 'er'}", "", set(), {DEC}) is False
    assert hit(f"x = 1  # {DEC}-notes", "", set(), {DEC}) is False
    # the existing rules are unchanged when no decisions are passed
    assert hit("x = 1  # old-worker", "", set(), None) is False
