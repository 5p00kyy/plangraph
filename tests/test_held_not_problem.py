"""A card sent held and not started yet is queued, never a problem on the Needs list."""
from tests.test_lane_stage import Lane  # noqa: F401  (fixture helper)
import pytest


@pytest.fixture()
def lane(tmp_path, monkeypatch):
    return Lane(tmp_path, monkeypatch)


def _node(lane):
    from plangraph import service
    return next(n for n in service.view(lane.plan)["nodes"] if n["id"] == "ship")


def test_a_card_sent_held_is_not_a_problem(lane):
    lane.ev("created")
    lane.ev("blocked", {"reason": "initial_status"})
    lane.to("blocked")
    n = _node(lane)
    assert n["pipeline"]["stage"] == "queued"
    assert n.get("need") is None


def test_a_held_card_whose_event_is_missing_is_not_a_problem(lane):
    lane.to("blocked")
    assert _node(lane).get("need") is None


def test_a_card_that_stopped_is_still_a_problem(lane):
    lane.ev("blocked", {"kind": "needs_input", "reason": "which colour?"})
    lane.to("blocked")
    assert _node(lane)["need"] == {"class": "problem"}


def test_a_held_card_on_a_plan_with_no_factory_is_not_a_problem(tmp_path, monkeypatch):
    plain = Lane(tmp_path, monkeypatch, meta="")
    plain.to("blocked")
    n = _node(plain)
    assert n.get("pipeline") is None and n.get("need") is None
    plain.run("crashed", "pid gone")
    assert _node(plain)["need"] == {"class": "problem"}
