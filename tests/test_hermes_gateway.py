"""hermes_gateway.py + agent.py `via: gateway`: a turn against a fake Hermes gateway (a local websocket
server speaking the same JSON-RPC), so the streaming path is tested without a running Hermes."""
import asyncio
import json
import threading
import time

import pytest
import websockets

from plangraph import agent, hermes_gateway


class FakeGateway:
    """Accepts one connection per turn; streams two deltas, one tool step, then message.complete."""

    def __init__(self):
        self.seen: list[tuple[str, dict]] = []
        self.loop = asyncio.new_event_loop()
        self.ready = threading.Event()
        self.port = None
        self.slow = False
        threading.Thread(target=self._serve, daemon=True).start()
        self.ready.wait(5)

    def _serve(self):
        asyncio.set_event_loop(self.loop)

        async def handler(ws):
            turns = []

            async def ev(t, p):
                await ws.send(json.dumps({"jsonrpc": "2.0", "method": "event", "params": {"type": t, "payload": p}}))
            async for raw in ws:
                m = json.loads(raw)
                self.seen.append((m["method"], m.get("params") or {}))
                meth, mid = m["method"], m["id"]
                if meth in ("session.create", "session.resume"):
                    await ws.send(json.dumps({"jsonrpc": "2.0", "id": mid, "result": {"session_id": "live-1", "stored_session_id": "stored-1"}}))
                elif meth == "prompt.submit":
                    if "input_id" not in m["params"]:
                        await ws.send(json.dumps({"jsonrpc": "2.0", "id": mid, "error": {"code": 4001, "message": "invalid_params"}}))
                        continue
                    await ws.send(json.dumps({"jsonrpc": "2.0", "id": mid, "result": {"status": "admitted"}}))

                    if "ASK " in m["params"]["text"]:
                        async def ask():
                            await ev("approval.request", {"prompt_id": "p1", "execution_generation": 3, "kind": "approval",
                                                          "command": "rm -rf build", "description": "delete build", "choices": ["once", "deny"]})
                            await self.answered.wait()
                            await ev("message.delta", {"text": "Done."})
                            await ev("message.complete", {"text": "Done."})
                        self.answered = asyncio.Event()
                        turns.append(asyncio.create_task(ask()))
                        continue

                    async def stream():  # a turn runs beside the socket, as in Hermes, so interrupt still gets read
                        await ev("message.start", {})
                        await ev("tool.start", {"tool_id": "1", "name": "plan_show", "preview": "Projects/a.md"})
                        await ev("tool.complete", {"tool_id": "1", "name": "plan_show"})
                        await ev("message.delta", {"text": "Two tasks "})
                        if self.slow:
                            await asyncio.sleep(30)
                        await ev("message.delta", {"text": "are ready."})
                        await ev("message.complete", {"text": "Two tasks are ready."})
                    turns.append(asyncio.create_task(stream()))
                elif meth == "approval.respond":
                    await ws.send(json.dumps({"jsonrpc": "2.0", "id": mid, "result": {"status": "resolved", "prompt_id": "p1"}}))
                    self.answered.set()
                elif meth == "session.interrupt":
                    for x in turns:
                        x.cancel()
                    await ws.send(json.dumps({"jsonrpc": "2.0", "id": mid, "result": {"status": "interrupted"}}))

        async def main():
            async with websockets.serve(handler, "127.0.0.1", 0) as srv:
                self.port = srv.sockets[0].getsockname()[1]
                self.ready.set()
                await asyncio.Future()

        self.loop.run_until_complete(main())

    def grant(self):
        return {"url": f"ws://127.0.0.1:{self.port}", "protocols": []}


@pytest.fixture(scope="module")
def gw():
    return FakeGateway()


def test_turn_streams_and_returns_stored_session(gw):
    events = []
    r = hermes_gateway.run_turn("what's ready?", on_event=lambda k, p: events.append((k, p)), get_grant=gw.grant, timeout=10)
    assert r == {"text": "Two tasks are ready.", "session": "stored-1", "error": None}
    assert [k for k, _ in events] == ["tool", "tool_done", "delta", "delta"]
    create = [p for m, p in gw.seen if m == "session.create"][-1]
    assert create["client"]["name"] == "plangraph" and create["source"] == "gui"


def test_second_turn_resumes(gw):
    hermes_gateway.run_turn("and now?", session="stored-1", get_grant=gw.grant, timeout=10)
    assert [p for m, p in gw.seen if m == "session.resume"][-1] == {"session_id": "stored-1"}


def test_cancel_interrupts(gw):
    gw.slow = True
    try:
        cancel = threading.Event()
        threading.Timer(0.5, cancel.set).start()
        t0 = time.time()
        r = hermes_gateway.run_turn("long one", get_grant=gw.grant, timeout=20, cancel=cancel)
        assert r["error"] == "stopped" and time.time() - t0 < 5
        assert any(m == "session.interrupt" for m, _ in gw.seen)
    finally:
        gw.slow = False


def test_no_hermes_says_so():
    with pytest.raises(hermes_gateway.GatewayError, match="Hermes"):
        hermes_gateway.grant(["false"])


def test_agent_via_gateway_streams_into_thread(gw, tmp_path, monkeypatch):
    cfg = tmp_path / "agent.yaml"
    cfg.write_text("name: Helper\nvia: gateway\n")
    monkeypatch.setenv("PLANGRAPH_AGENT", str(cfg))
    monkeypatch.setenv("PLANGRAPH_JOURNAL_DIR", str(tmp_path / "j"))
    monkeypatch.setattr(agent, "_check_command", lambda c: None)
    real = hermes_gateway.run_turn
    monkeypatch.setattr(hermes_gateway, "run_turn", lambda *a, **k: real(*a, **{**k, "get_grant": gw.grant}))
    agent.send("P/a.md", "what's ready?", vault=tmp_path)
    for _ in range(100):
        if not agent.thread("P/a.md")["running"]:
            break
        time.sleep(0.05)
    msgs = agent.thread("P/a.md")["messages"]
    assert msgs[-1]["text"] == "Two tasks are ready." and msgs[-1]["session"] == "stored-1"
    assert msgs[-1]["steps"][0]["tool"] == "plan_show" and msgs[-1]["steps"][0]["ok"] is True
    agent.send("P/a.md", "and now?", vault=tmp_path)
    for _ in range(100):
        if not agent.thread("P/a.md")["running"]:
            break
        time.sleep(0.05)
    assert [p for m, p in gw.seen if m == "session.resume"][-1] == {"session_id": "stored-1"}


def test_approval_reaches_the_owner_and_back(gw, tmp_path, monkeypatch):
    cfg = tmp_path / "agent.yaml"
    cfg.write_text("name: Helper\nvia: gateway\n")
    monkeypatch.setenv("PLANGRAPH_AGENT", str(cfg))
    monkeypatch.setenv("PLANGRAPH_JOURNAL_DIR", str(tmp_path / "j"))
    monkeypatch.setattr(agent, "_check_command", lambda c: None)
    real = hermes_gateway.run_turn
    monkeypatch.setattr(hermes_gateway, "run_turn", lambda *a, **k: real(*a, **{**k, "get_grant": gw.grant}))
    agent.send("P/b.md", "ASK clean up", vault=tmp_path)
    for _ in range(100):
        r = agent.thread("P/b.md")["running"]
        if r and r["prompts"]:
            break
        time.sleep(0.05)
    th = agent.thread("P/b.md")
    assert th["running"], th["messages"][-1:]
    q = th["running"]["prompts"][0]
    assert q["kind"] == "approval" and q["command"] == "rm -rf build"
    with pytest.raises(ValueError, match="choose one of"):
        agent.answer("P/b.md", "p1", "always")
    agent.answer("P/b.md", "p1", "once")
    for _ in range(100):
        if not agent.thread("P/b.md")["running"]:
            break
        time.sleep(0.05)
    assert agent.thread("P/b.md")["messages"][-1]["text"] == "Done."
    resp = [p for m, p in gw.seen if m == "approval.respond"][-1]
    assert resp == {"session_id": "live-1", "execution_generation": 3, "prompt_id": "p1", "choice": "once"}


def test_edits_during_reply_are_listed_for_undo(tmp_path, monkeypatch):
    monkeypatch.setenv("PLANGRAPH_JOURNAL_DIR", str(tmp_path / "j"))
    from plangraph import journal
    t0 = time.time()
    journal.append(journal.envelope("plan.apply", "P/c.md", "mcp", ops=[{"op": "set", "node": "sound", "field": "size", "value": "M"}],
                                    rev="r_1", reason="test", undoes=None))
    journal.append(journal.envelope("plan.apply", "P/c.md", "web", ops=[{"op": "set", "node": "x"}], rev="r_2", undoes=None))
    got = agent._edits_since("P/c.md", t0)
    assert [e["rev"] for e in got] == ["r_1"] and "sound" in got[0]["what"]
