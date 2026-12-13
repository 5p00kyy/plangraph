"""The pause-wire CLI commands run the same whatever vault the environment points at.

A `plangraph verify --gate` run happens in a worker whose environment has PLANGRAPH_VAULT set to a
scratch copy of the vault — a directory carrying the .plangraph-scratch marker. The live-action guard
(cli._scratch_live_refusal, which reads service.VAULT) then refuses `autopilot` and `factory run`
before they reach the fakes tests/test_pause_wire.py installs, and the gate reports a REGRESSION for
tests that exercise nothing live. This file holds both halves of the fix:

* `gate_env` starts as that test process does — PLANGRAPH_VAULT and the engine's own vault are the
  scratch vault — and then applies `isolate_vault`, the isolation tests/test_pause_wire.py's
  `plain_vault` fixture uses (imported from there, so weakening it fails here too). The three commands
  then reach the very same fake that file uses.
* `test_the_guard_still_refuses_those_live_actions_on_a_scratch_vault` leaves the isolation off: with
  the engine's vault marked, every one of the three is still refused, so nothing here weakens the guard.
"""
import pytest

from plangraph import cli, factory, service
from test_pause_wire import Fake, isolate_vault, run

MSG = "scratch vault: refusing live action"


def _bomb(*a, **k):
    raise AssertionError("a live action reached the engine from a scratch vault")


@pytest.fixture()
def scratch_vault(tmp_path):
    """A scratch vault: a directory carrying the .plangraph-scratch marker."""
    v = tmp_path / "scratch"
    v.mkdir()
    (v / ".plangraph-scratch").write_text("")
    return v


@pytest.fixture()
def gate_env(tmp_path, monkeypatch, scratch_vault):
    """What the gate's test process starts as: PLANGRAPH_VAULT points at a scratch vault, and so does
    service.VAULT — the vault the guard reads, set from the variable when the process imports. The
    last line is the isolation tests/test_pause_wire.py applies, so these commands behave exactly as
    they do there."""
    monkeypatch.setenv("PLANGRAPH_VAULT", str(scratch_vault))
    monkeypatch.setattr(service, "VAULT", scratch_vault)
    monkeypatch.setenv("PLANGRAPH_JOURNAL_DIR", str(tmp_path / "journal"))
    monkeypatch.delenv("PLANGRAPH_ALLOW_SCRATCH_LIVE", raising=False)
    return isolate_vault(monkeypatch, tmp_path / "plain")


def test_old_autopilot_flags_reach_the_fake_under_a_scratch_vault(gate_env, monkeypatch, capsys):
    """The pause levels tests/test_pause_wire.py asserts, with the environment pointing at a scratch vault."""
    fake = Fake(monkeypatch)
    code, out = run(capsys, "autopilot", "P/x.md", "--pause")
    assert code == 0 and "not sending new work" in out and MSG not in out
    code, out = run(capsys, "autopilot", "P/x.md", "--resume")
    assert code == 0 and out.endswith("running") and MSG not in out
    code, out = run(capsys, "autopilot", "P/x.md", "--pause", "--now")
    assert code == 0 and "stopped now" in out and MSG not in out
    code, out = run(capsys, "autopilot", "P/x.md")
    assert code == 0 and out.endswith("running") and MSG not in out
    assert fake.calls == [("P/x.md", True), ("P/x.md", False), ("P/x.md", "now")]


def test_now_without_pause_is_still_the_error_line_under_a_scratch_vault(gate_env, monkeypatch, capsys):
    fake = Fake(monkeypatch)
    code, out = run(capsys, "autopilot", "P/x.md", "--now")
    assert code == 1 and out.startswith("ERROR: ") and "--pause" in out and fake.calls == []
    assert MSG not in out


def test_factory_run_still_reaches_the_runner_under_a_scratch_vault(gate_env, monkeypatch):
    from plangraph import runner
    seen = []
    monkeypatch.setattr(runner, "run", lambda plans, every, once: seen.append((plans, every, once)) or 0)
    assert cli.main(["factory", "run", "--once", "--every", "5"]) == 0
    assert seen == [("", 5.0, True)]


@pytest.mark.parametrize("argv", [["autopilot", "P/x.md", "--pause"],
                                  ["autopilot", "P/x.md", "--now"],
                                  ["factory", "run", "--once", "--every", "5"]])
def test_the_guard_still_refuses_those_live_actions_on_a_scratch_vault(scratch_vault, monkeypatch, capsys, argv):
    """The half that must not weaken: no isolation, the engine's own vault is the scratch vault, and
    each of the three commands is refused before it reaches anything."""
    from plangraph import runner
    monkeypatch.setenv("PLANGRAPH_VAULT", str(scratch_vault))
    monkeypatch.setenv("PLANGRAPH_JOURNAL_DIR", str(scratch_vault / "journal"))
    monkeypatch.delenv("PLANGRAPH_ALLOW_SCRATCH_LIVE", raising=False)
    monkeypatch.setattr(service, "VAULT", scratch_vault)
    monkeypatch.setattr(factory, "set_paused", _bomb)
    monkeypatch.setattr(factory, "autopilot", _bomb)
    monkeypatch.setattr(runner, "run", _bomb)
    code = cli.main(argv)
    assert code == 2, argv
    assert capsys.readouterr().out.strip() == MSG, argv
