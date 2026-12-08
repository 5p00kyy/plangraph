"""Decisions: option parsing, the `answer::` field, and briefs that quote the answer."""
import pytest

from plangraph.model import load_plan, parse_options

PLAN = """---
type: plan
---
# Game
Context.

## Curve
id:: curve
kind:: decision
owner:: you
{extra}
How fast should the comets ramp up? Options: Gentle (1.0s to 0.5s over 60s), Steady (0.8s to 0.3s over 45s), or Frantic (0.6s to 0.2s over 30s).

## Ramp
id:: ramp
needs:: curve
accept:: follows the curve
"""


@pytest.fixture()
def vault(tmp_path, monkeypatch):
    d = tmp_path / "vault"
    d.mkdir()
    from plangraph import service
    monkeypatch.setattr(service, "VAULT", d)

    def write(extra=""):
        (d / "Game.md").write_text(PLAN.format(extra=extra))
        return service
    return write


def test_options_line_with_parenthesised_detail():
    o = parse_options([], "Which? Options: Gentle (1.0s to 0.5s over 60s), Steady (0.8s, then 0.3s), or Frantic.")
    assert [x["label"] for x in o] == ["Gentle", "Steady", "Frantic"]
    assert o[1]["detail"] == "0.8s, then 0.3s"


def test_options_from_bullets_under_the_options_line():
    o = parse_options([], "Pick one.\nOptions:\n- Red: loud\n- Blue - calm\n\nMore text.")
    assert [(x["label"], x["detail"]) for x in o] == [("Red", "loud"), ("Blue", "calm")]


def test_options_from_plain_bullets_and_none():
    assert [x["label"] for x in parse_options([], "Which?\n- One\n* Two")] == ["One", "Two"]
    assert parse_options([], "No choices here, just a question?") == []


def test_option_fields_win_and_keep_commas():
    o = parse_options(["Steady (0.8s, 0.3s)", "Frantic"], "Options: ignored")
    assert [x["label"] for x in o] == ["Steady", "Frantic"]
    assert o[0]["detail"] == "0.8s, 0.3s"


def test_answer_and_option_are_known_fields(vault):
    svc = vault("option:: Gentle (slow)\noption:: Steady (medium, 45s)\nanswer:: Steady")
    plan = load_plan(svc.VAULT, "Game.md")
    n = plan.nodes["curve"]
    assert n.answer == "Steady"
    assert n.fl("option") == ["Gentle (slow)", "Steady (medium, 45s)"]  # not split on the comma
    node = next(x for x in svc.view("Game.md", overlays=False)["nodes"] if x["id"] == "curve")
    assert node["answer"] == "Steady"
    assert [o["label"] for o in node["options"]] == ["Gentle", "Steady"]
    assert "answer" not in node["fields"] and "option" not in node["fields"]
    assert "How fast should the comets ramp up?" in node["desc"]


def test_options_parsed_from_body_in_view(vault):
    svc = vault()
    node = next(x for x in svc.view("Game.md", overlays=False)["nodes"] if x["id"] == "curve")
    assert [o["label"] for o in node["options"]] == ["Gentle", "Steady", "Frantic"]
    assert node["answer"] == ""


def test_decide_writes_answer_keeps_question_and_unblocks(vault):
    svc = vault()
    svc.apply("Game.md", [{"op": "set", "node": "curve", "field": "answer", "value": "Steady, but slower start"},
                          {"op": "status", "node": "curve", "value": "done"}])
    text = (svc.VAULT / "Game.md").read_text()
    assert "answer:: Steady, but slower start" in text
    assert "How fast should the comets ramp up?" in text  # the question survives
    v = svc.view("Game.md", overlays=False)
    assert next(n for n in v["nodes"] if n["id"] == "curve")["eff"] == "done"
    assert next(n for n in v["nodes"] if n["id"] == "ramp")["ready"]


def test_brief_quotes_the_answer_not_the_question(vault):
    svc = vault("answer:: Steady (0.8s to 0.3s over 45s)")
    # make the decision binding
    svc.apply("Game.md", [{"op": "status", "node": "curve", "value": "done"}])
    b = svc.brief("Game.md", "ramp")
    section = b.split("## Decisions already made (binding)")[1].split("## Rules")[0]
    assert "> Steady (0.8s to 0.3s over 45s)" in section
    assert "How fast should the comets ramp up" not in section


def test_brief_falls_back_to_body_without_an_answer(vault):
    svc = vault()
    svc.apply("Game.md", [{"op": "status", "node": "curve", "value": "done"}])
    b = svc.brief("Game.md", "ramp")
    section = b.split("## Decisions already made (binding)")[1].split("## Rules")[0]
    assert "How fast should the comets ramp up?" in section


def test_set_option_list_writes_one_line_each(vault):
    svc = vault()
    svc.apply("Game.md", [{"op": "set", "node": "curve", "field": "option", "value": ["A (x, y)", "B"]}])
    text = (svc.VAULT / "Game.md").read_text()
    assert "option:: A (x, y)\noption:: B" in text
