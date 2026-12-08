"""`plangraph serve` runs the factory loop by default, so finished cards don't sit at review for a stranger."""
import asyncio

import pytest

from plangraph import api, runner, service


@pytest.fixture()
def vault(tmp_path, monkeypatch):
    monkeypatch.setattr(service, "VAULT", tmp_path)
    monkeypatch.setenv("PLANGRAPH_CONFIG", str(tmp_path / "config.yaml"))
    monkeypatch.delenv("PLANGRAPH_AUTOPILOT", raising=False)
    return tmp_path


def test_on_by_default(vault):
    assert api.runner_on_serve() is True


@pytest.mark.parametrize("v", ["0", "false", "no", "off"])
def test_env_turns_it_off(vault, monkeypatch, v):
    monkeypatch.setenv("PLANGRAPH_AUTOPILOT", v)
    assert api.runner_on_serve() is False


def test_setting_turns_it_off(vault):
    from plangraph import settings
    settings.save({"advanced.runner": False})
    assert api.runner_on_serve() is False


def test_never_on_a_scratch_vault(vault, monkeypatch):
    (vault / ".plangraph-scratch").write_text("")
    assert api.runner_on_serve() is False
    monkeypatch.setenv("PLANGRAPH_ALLOW_SCRATCH_LIVE", "1")
    assert api.runner_on_serve() is True


def test_startup_starts_the_loop_and_it_runs_a_pass(vault, monkeypatch):
    passes = []
    monkeypatch.setattr(runner, "DEFAULT_EVERY", 0.01)
    monkeypatch.setattr(runner, "run_pass", lambda pattern="", every=20: passes.append(1) or [])

    async def go():
        await api._start_autopilot()
        await asyncio.sleep(0.2)
        for t in asyncio.all_tasks():
            if "_autopilot_loop" in repr(t):
                t.cancel()

    asyncio.run(go())
    assert passes


def test_off_starts_nothing(vault, monkeypatch):
    monkeypatch.setenv("PLANGRAPH_AUTOPILOT", "0")
    seen = []
    monkeypatch.setattr(runner, "run_pass", lambda *a, **k: seen.append(1) or [])
    monkeypatch.setattr(runner, "DEFAULT_EVERY", 0.01)

    async def go():
        await api._start_autopilot()
        await asyncio.sleep(0.1)

    asyncio.run(go())
    assert not seen
