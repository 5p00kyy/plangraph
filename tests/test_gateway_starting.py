"""A gateway whose process is up but not answering yet (right after `hermes gateway install`) is "starting", not "isn't
running": no install command, the form and Getting started agree, and Check again always asks afresh.
The gateway is faked: the pid file says a process is up, the attach grant or the socket fails."""
import pytest
from fastapi.testclient import TestClient

from test_doctor import env  # noqa: F401  (a fake Hermes home with a live gateway.pid)

from plangraph import agent_config, getting_started, hermes_gateway, registry


@pytest.fixture()
def up(env, monkeypatch, tmp_path):  # noqa: F811
    """A live gateway pid, a doctor that is otherwise healthy, and a clock the tests can move."""
    from plangraph import api, service
    monkeypatch.setenv("PLANGRAPH_CONFIG", str(tmp_path / "plangraph.yaml"))
    monkeypatch.setattr(service, "VAULT", tmp_path / "plans")
    (tmp_path / "plans").mkdir()
    getting_started.forget()
    monkeypatch.setattr(registry, "hermes_available", lambda: True)
    clock = {"t": 1000.0}
    monkeypatch.setattr(agent_config.time, "monotonic", lambda: clock["t"])
    state = type("S", (), {"clock": clock, "client": TestClient(api.app, client=("127.0.0.1", 50000)), "env": env})()
    return state


def _silent(monkeypatch):
    """The process is up but the attach step fails, as when `hermes gateway attach` finds no socket yet."""
    def grant(*a, **k):
        raise hermes_gateway.GatewayError("Hermes isn't running or refused to attach (`hermes gateway attach` failed)")
    monkeypatch.setattr(hermes_gateway, "grant", grant)


def _refused_socket(monkeypatch):
    """The attach step works but nothing listens at the address yet (connection refused)."""
    monkeypatch.setattr(hermes_gateway, "grant", lambda *a, **k: {"url": "ws://127.0.0.1:9/x", "protocols": []})


def _gateway_step(client, refresh=True):
    doc = client.get("/api/getting-started" + ("?refresh=true" if refresh else "")).json()
    return next(s for s in doc["steps"] if s["id"] == "gateway")


# ----------------------------------------------------------------- (1) no process: today's message and command
def test_no_gateway_process_still_says_it_is_not_running_with_the_install_command(up, monkeypatch):
    (up.env.home / "gateway.pid").unlink()
    j = up.client.get("/api/settings/providers?refresh=true").json()
    gw = j["gateway"]
    assert gw["up"] is False and gw["fix"] == "hermes gateway install" and "isn't running" in gw["say"]
    assert not gw.get("starting") and not gw.get("stalled")


# ----------------------------------------------------------------- (2) process up, not answering yet
@pytest.mark.parametrize("fake", [_silent, _refused_socket])
def test_a_live_process_that_does_not_answer_is_starting_not_not_running(up, monkeypatch, fake):
    fake(monkeypatch)
    gw = up.client.get("/api/settings/providers?refresh=true").json()["gateway"]
    assert gw["up"] is False and gw["starting"] is True
    assert "starting" in gw["say"] and "isn't running" not in gw["say"]
    assert gw["fix"] == "" and 1 <= gw["retry"] <= 10          # no install command; ask again soon


def test_a_gateway_that_never_answers_becomes_a_plain_still_not_answering_message(up, monkeypatch):
    _silent(monkeypatch)
    assert agent_config.gateway_state(True)["starting"] is True
    up.clock["t"] += agent_config.STARTING_SECONDS - 5
    assert agent_config.gateway_state(True).get("starting") is True
    up.clock["t"] += 10                                         # past about two minutes
    gw = agent_config.gateway_state(True)
    assert gw["up"] is False and not gw.get("starting") and gw["stalled"] is True
    assert "still isn't answering" in gw["say"] and "isn't running" not in gw["say"]
    assert gw["fix"] == "hermes gateway restart" and "hermes logs gateway" in gw["say"]


def test_an_error_the_gateway_answered_with_is_not_called_starting(up, monkeypatch):
    def refuse(*a, **k):
        raise agent_config.GatewayRefused("Hermes refused model.options: boom", 5000)
    monkeypatch.setattr(agent_config, "_gateway_call", refuse)
    gw = agent_config.gateway_state(True)
    assert gw["up"] is False and not gw.get("starting") and "refused" in gw["say"]


def test_a_dead_pid_after_waiting_is_down_not_starting(up, monkeypatch):
    _silent(monkeypatch)
    assert agent_config.gateway_state(True)["starting"] is True
    (up.env.home / "gateway.pid").unlink()
    gw = agent_config.gateway_state(True)
    assert gw["fix"] == "hermes gateway install" and not gw.get("starting")


# ----------------------------------------------------------------- (3) answering: the form works
def test_once_it_answers_the_state_is_up_and_the_list_is_the_catalogue(up, monkeypatch):
    _silent(monkeypatch)
    assert agent_config.gateway_state(True)["starting"] is True
    cat = {"providers": [{"slug": "deepseek", "name": "DeepSeek", "models": ["m"], "authenticated": False,
                          "auth_type": "api_key", "key_env": "DEEPSEEK_API_KEY"}]}
    monkeypatch.setattr(agent_config, "_gateway_call", lambda *a, **k: cat)
    j = up.client.get("/api/settings/providers?refresh=true").json()
    assert j["gateway"] == {"up": True, "say": "", "fix": ""}
    assert [p["id"] for p in j["providers"]] == ["deepseek"]


# ----------------------------------------------------------------- Check again never serves a kept failure
def test_check_again_asks_afresh_instead_of_returning_a_kept_failure(up, monkeypatch):
    calls = []

    def down(*a, **k):
        calls.append("down")
        raise agent_config.GatewayNotAnswering("not yet")
    monkeypatch.setattr(agent_config, "_gateway_call", down)
    assert up.client.get("/api/settings/providers").json()["gateway"]["starting"] is True
    # a plain read within the keep window may repeat the failure, but Check again (refresh) must ask again
    monkeypatch.setattr(agent_config, "_gateway_call", lambda *a, **k: {"providers": []})
    j = up.client.get("/api/settings/providers?refresh=true").json()
    assert j["gateway"]["up"] is True


def test_a_starting_answer_is_never_kept_so_the_next_ask_sees_the_gateway_come_up(up, monkeypatch):
    monkeypatch.setattr(agent_config, "_gateway_call", lambda *a, **k: (_ for _ in ()).throw(agent_config.GatewayNotAnswering("x")))
    assert up.client.get("/api/settings/providers").json()["gateway"]["starting"] is True
    monkeypatch.setattr(agent_config, "_gateway_call", lambda *a, **k: {"providers": []})
    assert up.client.get("/api/settings/providers").json()["gateway"]["up"] is True       # no refresh, still fresh


def test_the_real_call_turns_connect_failures_into_not_answering(up, monkeypatch):
    _refused_socket(monkeypatch)
    with pytest.raises(agent_config.GatewayNotAnswering):
        agent_config._gateway_call("model.options", {}, timeout=2)


def test_the_real_call_with_no_process_still_says_not_running(up, monkeypatch):
    (up.env.home / "gateway.pid").unlink()
    with pytest.raises(agent_config.ConfigError, match="isn't running") as e:
        agent_config._gateway_call("model.options", {})
    assert not isinstance(e.value, agent_config.GatewayNotAnswering)


# ----------------------------------------------------------------- Getting started and the form agree
def test_getting_started_does_not_tick_a_gateway_that_does_not_answer(up, monkeypatch):
    _silent(monkeypatch)
    s = _gateway_step(up.client)
    assert s["ok"] is False and "starting" in s["say"] and s["fix"] == "" and s["retry"] >= 1
    gw = up.client.get("/api/settings/providers").json()["gateway"]
    assert gw["starting"] is True and gw["say"] == s["say"]          # the same sentence on both screens


def test_getting_started_ticks_the_gateway_once_it_answers_and_stops_asking(up, monkeypatch):
    _silent(monkeypatch)
    assert _gateway_step(up.client)["ok"] is False
    monkeypatch.setattr(agent_config, "_gateway_call", lambda *a, **k: {"providers": []})
    s = _gateway_step(up.client)
    assert s["ok"] is True and "retry" not in s


def test_getting_started_after_two_minutes_offers_the_restart_command(up, monkeypatch):
    _silent(monkeypatch)
    assert _gateway_step(up.client)["ok"] is False
    up.clock["t"] += agent_config.STARTING_SECONDS + 1
    s = _gateway_step(up.client)
    assert s["ok"] is False and s["fix"] == "hermes gateway restart" and "retry" not in s


def test_a_quick_read_makes_no_gateway_call(up, monkeypatch):
    monkeypatch.setattr(agent_config, "_gateway_call", lambda *a, **k: (_ for _ in ()).throw(AssertionError("called")))
    doc = up.client.get("/api/getting-started?quick=true").json()
    assert next(s for s in doc["steps"] if s["id"] == "gateway")["ok"] is True      # the process is all a quick read knows
