"""Decisions written with options but no question text.

`option::` lines alone say nothing about what is being chosen: the plan check flags it
(error when the owner owns the decision, warn otherwise) and names what waits on the answer
(the web sheet reads the same check on the node).
"""
from plangraph import service
from plangraph.analysis import analyse
from plangraph.model import load_plan


PLAN = """# Game
Context.

## Curve
id:: curve
kind:: decision
owner::{owner}
{extra}
option:: Gentle (1.0s to 0.5s over 60s)
option:: Steady (0.8s to 0.3s over 45s)

## Ramp
needs:: curve
accept:: run: pytest -q

## Score
needs:: curve
accept:: run: pytest -q
"""


def load(tmp_path, text):
    v = tmp_path / "vault"
    v.mkdir(exist_ok=True)
    (v / "Plan.md").write_text(text)
    return analyse(load_plan(v, "Plan.md"))


def found(an, code):
    return [c for c in an.checks if c["code"] == code]


def test_decision_without_a_question_is_an_error_for_the_owner(tmp_path):
    an = load(tmp_path, PLAN.format(owner=" you", extra=""))
    hits = found(an, "decision-no-question")
    assert len(hits) == 1
    assert hits[0]["node"] == "curve"
    assert hits[0]["severity"] == "error"
    assert "This decision has no question" in hits[0]["msg"]


def test_the_check_names_what_waits_on_the_answer(tmp_path):
    an = load(tmp_path, PLAN.format(owner=" you", extra=""))
    msg = found(an, "decision-no-question")[0]["msg"]
    assert "2 tasks wait on the answer: Ramp, Score" in msg


def test_owner_spellings_me_and_owner_are_errors_too(tmp_path):
    for owner in (" me", " owner", " You"):
        an = load(tmp_path, PLAN.format(owner=owner, extra=""))
        assert found(an, "decision-no-question")[0]["severity"] == "error", owner


def test_someone_elses_decision_only_warns(tmp_path):
    an = load(tmp_path, PLAN.format(owner=" agent", extra=""))
    assert found(an, "decision-no-question")[0]["severity"] == "warn"


def test_a_question_in_the_body_passes(tmp_path):
    an = load(tmp_path, PLAN.format(owner=" you", extra="\nHow fast should the comets ramp up?"))
    assert not found(an, "decision-no-question")


def test_an_answered_decision_is_not_nagged(tmp_path):
    an = load(tmp_path, PLAN.format(owner=" you", extra="answer:: Steady\nstatus:: done"))
    assert not found(an, "decision-no-question")


def test_no_dependents_leaves_the_waiting_note_off(tmp_path):
    an = load(tmp_path, "\n".join([
        "# Game", "Context.", "", "## Curve", "id:: curve", "kind:: decision", "owner:: you",
        "option:: Gentle", "option:: Steady", ""]))
    hits = found(an, "decision-no-question")
    assert len(hits) == 1
    assert "wait on the answer" not in hits[0]["msg"]


def test_the_sheet_receives_the_check_on_the_node(tmp_path, monkeypatch):
    v = tmp_path / "vault"
    v.mkdir()
    (v / "Game.md").write_text(PLAN.format(owner=" you", extra=""))
    monkeypatch.setattr(service, "VAULT", v)
    node = next(x for x in service.view("Game.md", overlays=False)["nodes"] if x["id"] == "curve")
    codes = [c["code"] for c in node["checks"]]
    assert "decision-no-question" in codes
    # the sheet renders the check's text, so it must carry the whole story
    msg = next(c["msg"] for c in node["checks"] if c["code"] == "decision-no-question")
    assert "Ramp, Score" in msg
