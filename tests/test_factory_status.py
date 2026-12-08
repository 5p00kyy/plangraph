"""plangraph factory status <path>: one plain line with the plan's autonomy mode, flow (lane or old)
and pause level (running, stopped sending, stopped now), read from factory.autopilot(path).

The render tests fake factory.autopilot (the pattern test_pause_wire.py uses for the factory CLI);
the last tests run the real autopilot against a scratch-vault plan, walking running -> stopped sending
-> stopped now -> running. Stop now is exercised through the real set_paused with the card-stopping
side effect (_stop_now) stubbed, so no Kanban card or process is touched.
"""
import pytest

from plangraph import cli, factory, service


def run(capsys, *argv):
    code = cli.main(list(argv))
    cap = capsys.readouterr()
    assert "Traceback" not in cap.out + cap.err
    return code, cap.out.strip()


class Fake:
    """Answers factory.autopilot with a chosen mode, flow and pause level, recording the path."""

    def __init__(self, monkeypatch, mode="auto", lane=True, level=None):
        self.paths = []
        state = {"mode": mode, "paused": bool(level)}
        if lane:
            state["flow"] = "lane"
        if level == "now":
            state["pause"] = "now"
        monkeypatch.setattr(factory, "autopilot", lambda path: self.paths.append(path) or state)


@pytest.mark.parametrize("mode,lane,level,expected", [
    ("off", False, None, "mode off, flow old, running"),
    ("shadow", False, None, "mode shadow, flow old, running"),
    ("auto", True, None, "mode auto, flow lane, running"),
    ("auto", False, "sending", "mode auto, flow old, stopped sending"),
    ("shadow", True, "sending", "mode shadow, flow lane, stopped sending"),
    ("auto", True, "now", "mode auto, flow lane, stopped now"),
    ("shadow", True, "now", "mode shadow, flow lane, stopped now"),
])
def test_status_is_one_line_with_mode_flow_and_pause_level(monkeypatch, capsys, mode, lane, level, expected):
    Fake(monkeypatch, mode=mode, lane=lane, level=level)
    code, out = run(capsys, "factory", "status", "P/x.md")
    assert code == 0
    assert out == expected
    assert "\n" not in out


def test_status_reads_from_factory_autopilot(monkeypatch, capsys):
    fake = Fake(monkeypatch)
    run(capsys, "factory", "status", "P/plan.md")
    assert fake.paths == ["P/plan.md"]


def test_status_reports_an_old_flow_plan(tmp_path, monkeypatch, capsys):
    """The 'flow' word is read from the real autopilot: no lane plan says 'old'."""
    monkeypatch.setattr(service, "VAULT", tmp_path)
    monkeypatch.setenv("PLANGRAPH_JOURNAL_DIR", str(tmp_path / "journal"))
    (tmp_path / "p.md").write_text("---\ntype: plan\nautonomy: shadow\n---\n# P\n\n## One\nid:: one\n")
    code, out = run(capsys, "factory", "status", "p.md")
    assert code == 0 and out == "mode shadow, flow old, running", out


def test_status_running_and_each_pause_level_on_a_lane_plan(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(service, "VAULT", tmp_path)
    monkeypatch.setenv("PLANGRAPH_JOURNAL_DIR", str(tmp_path / "journal"))
    (tmp_path / "P").mkdir(parents=True)
    plan = "P/one.md"
    (tmp_path / plan).write_text("---\ntype: plan\nautonomy: shadow\nflow: lane\n---\n# One\n\n## T\nid:: t\n")
    # Stop now parks cards and stops their workers; the status test only needs the state it records.
    monkeypatch.setattr(factory, "_stop_now", lambda *a, **k: {"parked": []})

    code, out = run(capsys, "factory", "status", plan)
    assert code == 0 and out == "mode shadow, flow lane, running", out

    factory.set_paused(plan, "sending")
    code, out = run(capsys, "factory", "status", plan)
    assert code == 0 and out == "mode shadow, flow lane, stopped sending", out

    factory.set_paused(plan, "now")
    code, out = run(capsys, "factory", "status", plan)
    assert code == 0 and out == "mode shadow, flow lane, stopped now", out

    factory.set_paused(plan, False)
    code, out = run(capsys, "factory", "status", plan)
    assert code == 0 and out == "mode shadow, flow lane, running", out
