"""Decision wording the owner reads: the sheet shows the check text and the options exactly as the API sends them.

The option text itself is the author's (it is also what gets saved as the answer), so the web client turns it into plain
words at render (web/src/human.ts, tested in web/test/human.test.ts). What the server writes itself must already be plain:
no snake_case, no "node(s)", no raw ids. This pins that for the fixture plan's 'Ship decision' and for a decision that
has options.
"""
import re
import shutil
from pathlib import Path

import pytest

FIX = Path(__file__).parent / "fixtures" / "vault"
P = "Projects/Demo/Plan.md"
SNAKE = re.compile(r"\b[a-z][a-z0-9]*_[a-z0-9_]+\b")
JARGON = re.compile(r"\bnodes?\b|node\(s\)", re.I)


@pytest.fixture()
def svc(tmp_path, monkeypatch):
    d = tmp_path / "vault"
    shutil.copytree(FIX, d)
    from plangraph import service
    monkeypatch.setattr(service, "VAULT", d)
    return service, d


def ship(service):
    return next(n for n in service.view(P, overlays=False)["nodes"] if n["title"] == "Ship decision")


def test_fixture_ship_decision_exists_and_has_a_server_written_check(svc):
    service, _ = svc
    n = ship(service)
    assert n["kind"] == "decision"
    msgs = [c["msg"] for c in n["checks"] if c["code"] == "decision-no-question"]
    assert len(msgs) == 1, "the fixture decision has no question, so the server explains that"
    assert "task wait" in msgs[0] and "Launch" in msgs[0], msgs[0]   # one task waits: 'Launch'


def test_server_written_decision_text_has_no_plan_internals(svc):
    service, _ = svc
    n = ship(service)
    for c in n["checks"]:
        assert not SNAKE.search(c["msg"]), c["msg"]
        assert not JARGON.search(c["msg"]), c["msg"]
        assert "ship-decision" not in c["msg"], c["msg"]  # a title, never the id


def test_plural_agrees_with_the_count(svc):
    service, d = svc
    plan = d / P
    plan.write_text(plan.read_text().replace("## Launch", "## Notify\nneeds:: [[#Ship decision]]\n\n## Launch"))
    msg = next(c["msg"] for c in ship(service)["checks"] if c["code"] == "decision-no-question")
    assert "2 tasks wait on the answer" in msg, msg
    assert not JARGON.search(msg)


def test_the_bottleneck_note_says_tasks_not_nodes(svc):
    service, d = svc
    plan = d / P
    extra = "".join(f"## Extra {i}\nneeds:: [[#Ship decision]]\n\n" for i in range(3))
    plan.write_text(plan.read_text().replace("## Launch", extra + "## Launch"))
    n = ship(service)
    note = next(c["msg"] for c in n["checks"] if c["code"] == "decision-bottleneck")
    assert re.search(r"holds up \d+ later tasks", note), note
    assert not JARGON.search(note)


def test_options_reach_the_client_unaltered_so_saving_an_answer_stays_exact(svc):
    """The API must not 'tidy' option text: the sheet humanises for display, and Decide saves what the author wrote."""
    service, d = svc
    plan = d / P
    raw = "work overnight on plan nodes only, no contact until 07:00, budget rail at 50% five_hour"
    plan.write_text(plan.read_text().replace("kind:: decision\n", f"kind:: decision\noption:: {raw}\noption:: Wait for me\n"))
    n = ship(service)
    assert [o["text"] for o in n["options"]] == [raw, "Wait for me"]
    # and this is exactly why the client must humanise: the raw text does carry the internals
    assert SNAKE.search(n["options"][0]["text"]) and "plan nodes" in n["options"][0]["text"]
