"""Status has one owner: while a task has an open card plangraph never writes status:: and the view shows the
card's state; status:: done is written once, at landing."""
import pytest

from plangraph import overlays, service
from plangraph.ops import OpError

PLAN = "P/plan.md"


class Board:
    def __init__(self, tmp_path, monkeypatch, plan_status="idea", card="t_c1"):
        self.vault = tmp_path / "vault"
        (self.vault / "P").mkdir(parents=True)
        cardline = f"card:: {card}\n" if card else ""
        (self.vault / PLAN).write_text(
            "---\ntype: plan\nboard: game\nassignee: builder\n---\n# Game\n\n"
            f"## Ship\nid:: ship\nstatus:: {plan_status}\n{cardline}\n"
            "## After\nid:: after\nstatus:: idea\nneeds:: ship\n")
        monkeypatch.setattr(service, "VAULT", self.vault)
        monkeypatch.setenv("PLANGRAPH_JOURNAL_DIR", str(tmp_path / "journal"))
        self.card = None
        monkeypatch.setattr(overlays, "kanban_lookup",
                            lambda ids: {"t_c1": {"board": "game", "status": self.card, "assignee": "builder",
                                                  "result": "", "last_run": None}} if self.card and "t_c1" in ids else {})

    def text(self):
        return (self.vault / PLAN).read_text()

    def node(self, nid="ship"):
        return next(n for n in service.view(PLAN)["nodes"] if n["id"] == nid)

    def set_status(self, value, actor="web"):
        return service.apply(PLAN, [{"op": "status", "node": "ship", "value": value}], actor=actor)


@pytest.fixture()
def board(tmp_path, monkeypatch):
    return Board(tmp_path, monkeypatch)


@pytest.mark.parametrize("card,eff", [("running", "active"), ("review", "review"), ("ready", "next"),
                                      ("todo", "next"), ("blocked", "blocked"), ("done", "review"),
                                      ("archived", "review")])
def test_view_shows_the_cards_state_while_the_card_is_open(board, card, eff):
    board.card = card
    n = board.node()
    assert n["eff"] == eff and n["status"] == "idea" and n["card_state"] == card
    assert n["ready"] is False
    assert "status:: idea" in board.text()  # the plan is untouched by looking


def test_plan_status_not_written_while_card_open(board):
    board.card = "running"
    before = board.text()
    for op in ({"op": "status", "node": "ship", "value": "active"},
               {"op": "status", "node": "ship", "value": "next"},
               {"op": "set", "node": "ship", "field": "status", "value": "review"}):
        with pytest.raises(OpError, match="open ticket"):
            service.apply(PLAN, [op])
    assert board.text() == before


def test_dry_run_is_refused_too(board):
    board.card = "ready"
    with pytest.raises(OpError):
        service.apply(PLAN, [{"op": "status", "node": "ship", "value": "active"}], dry_run=True)


def test_no_drift_while_plan_lags_the_card(board):
    board.card = "running"
    assert "drift" not in (board.node().get("live") or {})
    board.card = "done"
    n = board.node()
    assert "drift" not in n["live"] and n["live"]["worker_done"] is True


def test_done_is_written_once_at_landing_and_unlocks_downstream(board):
    board.card = "done"
    assert board.node("after")["eff"] != "ready" and board.node("after")["ready"] is False
    board.set_status("done", actor="factory")
    assert board.text().count("status:: done") == 1
    assert board.node()["eff"] == "done" and board.node("after")["ready"] is True


def test_accept_lands_a_finished_card(board):
    board.card = "done"
    service.accept(PLAN, "ship")
    assert "status:: done" in board.text()


def test_undo_batch_that_clears_the_card_may_reset_status(board):
    board.card = "done"
    board.set_status("done")
    board.card = "done"  # card still on the board, but the plan has landed it: not open
    service.apply(PLAN, [{"op": "status", "node": "ship", "value": "next"},
                         {"op": "set", "node": "ship", "field": "card", "value": None}], actor="web")
    assert "status:: next" in board.text() and "card::" not in board.text()


def test_status_is_free_without_a_card_or_when_the_card_is_gone(tmp_path, monkeypatch):
    b = Board(tmp_path, monkeypatch, card=None)
    b.set_status("active")
    assert "status:: active" in b.text()
    b2 = Board(tmp_path / "x", monkeypatch)  # card named in the plan but on no board
    b2.card = None
    b2.set_status("next")
    assert "status:: next" in b2.text()


def test_dropping_is_always_allowed(board):
    board.card = "running"
    board.set_status("dropped")
    assert "status:: dropped" in board.text()


def test_plan_says_done_but_card_open_is_still_drift(board):
    board.card = "running"
    board.set_status("done")  # landing
    assert "Plan says done" in board.node()["live"]["drift"]
