"""Talk to a running Hermes as a chat client, the way its desktop app does.

One turn = attach (a single-use ticket from `hermes gateway attach --json`; never logged), open or
resume the session, submit the message, then stream events until the reply is complete. The reply's
words and tool steps arrive as they happen, so plangraph can show them live instead of waiting for
a whole `hermes chat` run to finish.

Questions and approvals the agent raises mid-turn come out as 'prompt' events; the caller answers them
through the `answers` queue ({prompt_id, choice} for an approval, {prompt_id, answer} for a question).
"""
from __future__ import annotations

import asyncio
import json
import queue
import subprocess
import threading
import time
from typing import Callable

from . import __version__

CLIENT = {"name": "plangraph", "version": __version__}


class GatewayError(RuntimeError):
    pass


def grant(cmd: list[str] | None = None) -> dict:
    """A fresh attach grant. The ticket inside it is single-use and never leaves this process."""
    try:
        out = subprocess.run(cmd or ["hermes", "gateway", "attach", "--json"], capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired) as e:
        raise GatewayError(f"could not reach Hermes: {e}") from None
    if out.returncode:
        raise GatewayError("Hermes isn't running or refused to attach (`hermes gateway attach` failed)")
    try:
        g = json.loads(out.stdout)
        return {"url": g["url"], "protocols": list(g["protocols"])}
    except (ValueError, KeyError, TypeError):
        raise GatewayError("Hermes gave an attach answer plangraph doesn't understand") from None


def run_turn(text: str, *, session: str | None = None, title: str | None = None, cwd: str | None = None,
             on_event: Callable[[str, dict], None] = lambda t, p: None, timeout: float = 900,
             get_grant: Callable[[], dict] = grant, cancel: threading.Event | None = None,
             answers: "queue.Queue | None" = None) -> dict:
    """Send one message and block until the reply is complete.

    `session` is a stored Hermes session id from an earlier turn (resumed), or None for a new one.
    `on_event(kind, payload)` gets 'delta' {text}, 'tool' {name, text}, 'tool_done' {name, ok},
    'prompt' {prompt_id, kind: approval|clarify, command|question, description, choices} and 'settled' {prompt_id}.
    Setting `cancel` stops the turn (Hermes is told to interrupt it).
    Returns {text, session, error}.
    """
    return asyncio.run(_turn(text, session, title, cwd, on_event, timeout, get_grant, cancel or threading.Event(),
                             answers or queue.Queue()))


async def _turn(text, session, title, cwd, on_event, timeout, get_grant, cancel, answers) -> dict:
    import websockets  # uvicorn[standard] brings it

    g = get_grant()
    parts: list[str] = []
    out = {"text": "", "session": session, "error": None}
    done = asyncio.Event()
    pending: dict[int, asyncio.Future] = {}
    prompts: dict[str, dict] = {}  # prompt_id -> the prompt as Hermes sent it
    nid = 0
    async with websockets.connect(g["url"], subprotocols=g["protocols"] or None, max_size=16 * 2**20, open_timeout=20) as ws:

        async def reader():
            async for raw in ws:
                try:
                    m = json.loads(raw)
                except ValueError:
                    continue
                if "id" in m and m["id"] in pending and ("result" in m or "error" in m):
                    pending.pop(m["id"]).set_result(m)
                elif m.get("method") == "event":
                    ev = m.get("params") or {}
                    typ, pl = ev.get("type"), ev.get("payload") or {}
                    if typ in ("approval.request", "clarify.request") and isinstance(pl.get("prompt_id"), str):
                        prompts[pl["prompt_id"]] = pl
                        on_event("prompt", {"prompt_id": pl["prompt_id"], "kind": "approval" if typ.startswith("approval") else "clarify",
                                            "command": pl.get("command"), "question": pl.get("question"),
                                            "description": pl.get("description"), "choices": pl.get("choices") or [],
                                            "multi_select": bool(pl.get("multi_select"))})
                    elif typ in ("approval.settled", "clarify.settled") and isinstance(pl.get("prompt_id"), str):
                        prompts.pop(pl["prompt_id"], None)
                        on_event("settled", {"prompt_id": pl["prompt_id"]})
                    else:
                        _event(typ, pl, parts, out, on_event, done)
                elif "id" in m and "method" in m:
                    # approval.request / clarify.request and friends: not shown in plangraph yet
                    await ws.send(json.dumps({"jsonrpc": "2.0", "id": m["id"],
                                              "error": {"code": -32601, "message": "plangraph can't answer this yet"}}))
            done.set()  # socket closed

        task = asyncio.create_task(reader())

        async def call(method, params, wait=60):
            nonlocal nid
            nid += 1
            fut = asyncio.get_running_loop().create_future()
            pending[nid] = fut
            await ws.send(json.dumps({"jsonrpc": "2.0", "id": nid, "method": method, "params": params}))
            r = await asyncio.wait_for(fut, wait)
            if "error" in r:
                e = r["error"] or {}
                raise GatewayError(f"{method} refused: {e.get('message') or e}")
            return r.get("result") or {}

        try:
            if session:
                res = await call("session.resume", {"session_id": session})
            else:
                p = {"source": "gui", "client": CLIENT, "request_id": f"pg-{time.time_ns()}"}
                if title:
                    p["title"] = title
                if cwd:
                    p["cwd"] = cwd
                res = await call("session.create", p)
            live = res.get("session_id")
            out["session"] = res.get("stored_session_id") or session or live
            if not live:
                raise GatewayError("Hermes didn't open a session")
            await call("prompt.submit", {"session_id": live, "text": text, "input_id": f"pg-in-{time.time_ns()}"})
            end = time.monotonic() + timeout
            while not done.is_set():
                while True:
                    try:
                        a = answers.get_nowait()
                    except queue.Empty:
                        break
                    pr = prompts.get(a.get("prompt_id"))
                    if not pr:
                        continue
                    base = {"session_id": live, "execution_generation": pr.get("execution_generation"), "prompt_id": pr["prompt_id"]}
                    try:
                        if pr.get("kind") == "clarify" or "question" in pr:
                            await call("clarify.respond", {**base, "answer": str(a.get("answer") or a.get("choice") or "")}, wait=15)
                        else:
                            await call("approval.respond", {**base, "choice": a.get("choice") or "deny"}, wait=15)
                        prompts.pop(pr["prompt_id"], None)
                        on_event("settled", {"prompt_id": pr["prompt_id"]})
                    except (GatewayError, asyncio.TimeoutError) as e:
                        on_event("tool", {"name": "answer", "text": f"Hermes didn't take the answer: {e}"})
                if cancel.is_set() or time.monotonic() > end:
                    out["error"] = "stopped" if cancel.is_set() else f"stopped after {int(timeout)} s without an answer"
                    try:
                        await call("session.interrupt", {"session_id": live}, wait=10)
                    except (GatewayError, asyncio.TimeoutError):
                        pass
                    break
                try:
                    await asyncio.wait_for(done.wait(), 0.5)
                except asyncio.TimeoutError:
                    pass
        except GatewayError as e:
            out["error"] = str(e)
        except asyncio.TimeoutError:
            out["error"] = "Hermes stopped answering"
        finally:
            task.cancel()
    if not out["text"]:
        out["text"] = "".join(parts).strip()
    return out


def _event(typ, pl, parts, out, on_event, done) -> None:
    if typ == "message.delta":
        t = pl.get("text") or ""
        if t:
            parts.append(t)
            on_event("delta", {"text": t})
    elif typ == "tool.start":
        on_event("tool", {"name": pl.get("name"), "text": str(pl.get("preview") or pl.get("context") or pl.get("args_text") or "")[:140]})
    elif typ == "tool.complete":
        on_event("tool_done", {"name": pl.get("name"), "ok": not pl.get("error")})
    elif typ == "message.complete":
        final = pl.get("text")
        out["text"] = (final if isinstance(final, str) and final.strip() else "".join(parts)).strip()
        if pl.get("failure_reason") and not out["text"]:
            out["error"] = str(pl.get("failure_reason"))
        done.set()
