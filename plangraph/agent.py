"""Talk to an agent from inside plangraph: one chat thread per plan, any CLI agent.

Configure in $PLANGRAPH_AGENT or $XDG_CONFIG_HOME/plangraph/agent.yaml (default ~/.config/plangraph/agent.yaml). Without a config the chat is off.

    name: Helper                       # what the UI calls it
    command: [hermes, -p, planner, chat, --query-file, "-", --format, stream-json]   # -p planner: the profile setup gave a model
    resume: [--resume, "{session}"]    # optional: appended on later turns to keep context
    format: stream-json                # stream-json (tool steps + result) or text (stdout is the reply)
    cwd: ~/vault                       # optional working directory
    timeout: 900                       # seconds per turn, then the run is killed
    instructions: |                    # optional, added to the first message of every thread
      Keep replies short and in plain words.
    allow_from: [127.0.0.1/32, 192.0.2.0/24]   # who may use the chat (default: this machine only)
    planner_folder: Projects           # optional: where new plans go ({folder}/<project name>/)
    planner_instructions: |            # optional: replaces the default "start a new plan" brief; {vault} and {folder} are filled in
      ...

A thread whose path is empty or `new:<id>` is outside any plan: its first message carries the planner instructions.
When a reply has a line `PLAN: <vault-relative path>` naming an existing `type: plan` file, the thread is
handed over to that plan (the reply is returned as `plan`, the conversation so far becomes the plan's thread).

The prompt goes to the command on stdin. stream-json lines understood: {"type": "tool_use", name, input},
{"type": "tool_result", name, output, is_error}, {"type": "result", text, session_id, error}.
"""
from __future__ import annotations

import hashlib
import ipaddress
import json
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
from pathlib import Path

import yaml

from . import journal, paths
from .registry import HermesMissing
from .model import split_frontmatter
from .procs import kill_tree

_LOCK = threading.Lock()
_RUNS: dict[str, dict] = {}  # thread key -> live run {started, steps, proc}
DEFAULT_ALLOW = ["127.0.0.0/8", "::1/128"]
DEFAULT_FOLDER = "Projects"
PLANNER = (
    "Start a new plan from the goal below. Write it as a plangraph plan file (markdown with `type: plan` in its "
    "frontmatter) in the vault ({vault}), in a new "
    "folder {folder}/<project name>/ (for example {folder}/<project name>/Plan.md), with a short project name taken "
    "from the goal. Use the `plangraph-planner` skill: follow it for how the plan is written, then run "
    "`plangraph check` on the file and fix everything until it comes back clean. Ask me at most 5 questions, "
    "only ones that need my taste, and only if you can't go on without them. When the plan file is written and "
    "clean, end your reply with a line `PLAN: <path relative to the vault>`; don't write that line before then."
)
_PLAN_LINE = re.compile(r"^[ \t>*`]*PLAN:[ \t]*`?([^`\n]+?)`?[ \t*]*$", re.M)


def config_path() -> Path:
    env = os.environ.get("PLANGRAPH_AGENT", "").strip()
    return Path(env).expanduser() if env else paths.config_dir() / "agent.yaml"


def config() -> dict | None:
    p = config_path()
    if not p.is_file():
        return None
    try:
        c = yaml.safe_load(p.read_text()) or {}
    except (OSError, yaml.YAMLError):
        return None
    c["via"] = str(c.get("via") or "command")
    cmd = c.get("command") or (["hermes"] if c["via"] == "gateway" else None)
    if isinstance(cmd, str):
        cmd = cmd.split()
    if not cmd:
        return None
    c["command"] = [str(x) for x in cmd]
    c["name"] = str(c.get("name") or "Agent")
    c["format"] = str(c.get("format") or "text")
    c["timeout"] = int(c.get("timeout") or 900)
    return c


def _check_command(c: dict) -> None:
    """Say plainly when the agent's program isn't installed, before a message is recorded."""
    prog = c["command"][0]
    if shutil.which(prog):
        return
    if Path(prog).name == "hermes":
        raise HermesMissing()
    raise ValueError(f"the agent program `{prog}` was not found; check {config_path()}")


def public() -> dict:
    c = config()
    return {"enabled": bool(c), "name": c["name"] if c else "Agent"}


def allowed(host: str | None) -> bool:
    c = config() or {}
    try:
        ip = ipaddress.ip_address((host or "").split("%")[0])
    except ValueError:
        return False
    for net in c.get("allow_from") or DEFAULT_ALLOW:
        try:
            if ip in ipaddress.ip_network(str(net), strict=False):
                return True
        except ValueError:
            continue
    return False


# ---------------------------------------------------------------- threads --
def is_new(plan: str) -> bool:
    """A thread outside any plan: the path is empty or `new:<id>`."""
    return not plan or plan.startswith("new:")


def _key(plan: str) -> str:
    return hashlib.sha1((plan or "~new").encode()).hexdigest()[:16]


def _file(plan: str) -> Path:
    d = journal.journal_dir() / "chats"
    d.mkdir(parents=True, exist_ok=True)
    return d / f"{_key(plan)}.jsonl"


def messages(plan: str) -> list[dict]:
    f = _file(plan)
    if not f.exists():
        return []
    out = []
    for line in f.read_text(encoding="utf-8").splitlines():
        try:
            out.append(json.loads(line))
        except ValueError:
            continue
    return out


def _append(plan: str, msg: dict) -> dict:
    msg.setdefault("ts", time.time())
    with _LOCK, _file(plan).open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(msg, ensure_ascii=False) + "\n")
    return msg


def thread(plan: str) -> dict:
    run = _RUNS.get(_key(plan))
    live = None
    if run:
        live = {"started": run["started"], "steps": run["steps"][-40:], "text": "".join(run.get("parts") or []),
                "prompts": list(run.get("prompts") or [])}
    msgs = [m for m in messages(plan) if m.get("role") in ("you", "agent")]
    out = {"agent": public(), "messages": msgs, "running": live}
    if is_new(plan):
        out["plan"] = msgs[-1].get("plan") if msgs and msgs[-1]["role"] == "agent" else None
    return out


def clear(plan: str) -> dict:
    if _key(plan) in _RUNS:
        raise ValueError("wait for the current reply first")
    f = _file(plan)
    if f.exists():
        f.rename(f.with_suffix(f".{int(time.time())}.old"))
    return {"ok": True}


def _session(plan: str) -> str | None:
    for m in reversed(messages(plan)):
        if m.get("session"):
            return m["session"]
    return None


def planner_brief(c: dict, vault: Path) -> str:
    folder = str(c.get("planner_folder") or DEFAULT_FOLDER).strip().strip("/") or DEFAULT_FOLDER
    text = str(c.get("planner_instructions") or "").strip() or PLANNER
    return text.replace("{vault}", str(vault)).replace("{folder}", folder)


def _preamble(c: dict, plan: str, node: str | None, vault: Path) -> str:
    if is_new(plan):
        extra = str(c.get("instructions") or "").strip()
        return "\n\n".join(x for x in (planner_brief(c, vault), extra) if x)
    where = f"You're talking to me from plangraph, inside the plan `{plan}` (file: {vault / plan}). "
    rules = ("Work through the plangraph tools if you have them, otherwise edit the plan's markdown directly. "
             "What you change shows up in plangraph by itself. Reply in a few short plain sentences: say what you "
             "did or found, and the one thing you need from me if anything.")
    extra = str(c.get("instructions") or "").strip()
    return "\n\n".join(x for x in (where + rules, extra) if x)



def _about(plan: str, node: str) -> str:
    """What the owner is looking at, attached to his message: the item, its state, its checks and what
    last happened to it. Small and plain, so the agent starts from what he sees instead of re-reading."""
    head = f"(About the task `{node}`.)\n\n"
    try:
        from . import service
        d = service.node_detail(plan, node)
    except Exception:  # noqa: BLE001 - context is a bonus; the message still goes
        return head
    n = d["node"]
    lines = [f"I'm looking at “{n.get('title')}” (`{node}`, {n.get('kind') or 'task'}), state: {n.get('eff') or n.get('status')}."]
    if n.get("waiting_on"):
        lines.append("Waiting on: " + ", ".join(n["waiting_on"]))
    if n.get("accept"):
        lines.append("Its checks: " + "; ".join(n["accept"])[:600])
    if n.get("code"):
        lines.append("Files it owns: " + ", ".join(n["code"])[:300])
    if n.get("card"):
        lines.append(f"Kanban card: {n['card']}")
    if n.get("answer"):
        lines.append("Answer recorded: " + str(n["answer"])[:300])
    try:
        recent = [e for e in journal.read_entries(plan, ("verify.result", "review.verdict", "decision.made",
                                                          "factory.landed", "factory.raised", "card.dispatched"))
                  if e.get("node") == node][-4:]
    except Exception:  # noqa: BLE001
        recent = []
    for e in recent:
        k = e.get("kind") or e.get("type")
        what = ("passed" if e.get("ok") else "failed") if k == "verify.result" else (e.get("verdict") or e.get("action") or "")
        why = str(e.get("summary") or e.get("reason") or "")[:200]
        lines.append(f"- {str(e.get('time', ''))[:16]} {k} {what} {why}".rstrip())
    return "(What I'm looking at in plangraph:\n" + "\n".join(lines) + ")\n\n"

# -------------------------------------------------------------------- run --
def send(plan: str, text: str, node: str | None = None, vault: Path | None = None) -> dict:
    c = config()
    if not c:
        raise ValueError(f"no agent is configured (see {config_path()})")
    text = (text or "").strip()
    if not text:
        raise ValueError("empty message")
    _check_command(c)
    k = _key(plan)
    with _LOCK:
        if k in _RUNS:
            raise ValueError("still working on the last message")
        import queue
        _RUNS[k] = {"started": time.time(), "steps": [], "parts": [], "proc": None, "vault": vault,
                    "cancel": threading.Event(), "answers": queue.Queue(), "prompts": []}
    before = messages(plan)
    _append(plan, {"role": "you", "text": text, "node": node})
    sess = _session(plan) if (c.get("resume") or c["via"] == "gateway") else None
    about = _about(plan, node) if node else ""
    if sess:
        prompt = about + text
    else:
        prompt = _preamble(c, plan, node, vault or Path(".")) + "\n\n---\n\n" + about
        if is_new(plan) and before:     # no session to resume: carry the conversation so far
            prompt += "The conversation so far:\n" + "\n".join(
                f"{'Me' if m.get('role') == 'you' else 'You'}: {m.get('text') or ''}" for m in before if m.get("text")) + "\n\nMy next message:\n"
        prompt += text
    target = _run_gateway if c["via"] == "gateway" else _run
    threading.Thread(target=target, args=(plan, c, prompt, sess), daemon=True).start()
    return thread(plan)


def _run(plan: str, c: dict, prompt: str, sess: str | None) -> None:
    k = _key(plan)
    run = _RUNS[k]
    cmd = list(c["command"])
    if sess:
        cmd += [a.replace("{session}", sess) for a in c.get("resume") or []]
    cwd = str(Path(c["cwd"]).expanduser()) if c.get("cwd") else None
    reply, new_sess, err = "", None, None
    try:
        errf = tempfile.TemporaryFile(mode="w+")
        proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=errf,
                                text=True, cwd=cwd, start_new_session=True)
        run["proc"] = proc
        timer = threading.Timer(c["timeout"], kill_tree, args=(proc,))
        timer.start()
        try:
            proc.stdin.write(prompt)
            proc.stdin.close()
            out_lines = []
            for line in proc.stdout:
                if c["format"] != "stream-json":
                    out_lines.append(line)
                    continue
                try:
                    ev = json.loads(line)
                except ValueError:
                    continue
                t = ev.get("type")
                if t == "tool_use":
                    run["steps"].append({"t": time.time(), "tool": ev.get("name"), "text": _brief(ev.get("input"))})
                elif t == "tool_result" and run["steps"]:
                    run["steps"][-1]["ok"] = not ev.get("is_error")
                elif t == "result":
                    reply = ev.get("text") or ""
                    new_sess = ev.get("session_id") or None
                    err = ev.get("error") or None
            proc.wait()
        finally:
            timer.cancel()
        if c["format"] != "stream-json":
            reply = "".join(out_lines).strip()
        if proc.returncode and not reply:
            errf.seek(0)
            err = err or (errf.read() or "").strip()[-400:] or f"exited with {proc.returncode}"
            if proc.returncode < 0:
                err = f"stopped after {c['timeout']} s without an answer"
    except OSError as e:
        err = f"could not start the agent: {e}"
    _finish(plan, run, reply, new_sess or sess, err)


def _run_gateway(plan: str, c: dict, prompt: str, sess: str | None) -> None:
    """The same turn through Hermes's gateway: words and steps stream in while it works."""
    from . import hermes_gateway

    k = _key(plan)
    run = _RUNS[k]

    def on_event(kind: str, p: dict) -> None:
        if kind == "delta":
            run["parts"].append(p.get("text") or "")
        elif kind == "tool":
            run["steps"].append({"t": time.time(), "tool": p.get("name"), "text": p.get("text") or ""})
        elif kind == "prompt":
            run["prompts"].append(p)
        elif kind == "settled":
            run["prompts"] = [x for x in run["prompts"] if x.get("prompt_id") != p.get("prompt_id")]
        elif kind == "tool_done":
            for s in reversed(run["steps"]):
                if s.get("tool") == p.get("name") and "ok" not in s:
                    s["ok"] = p.get("ok")
                    break

    title = None if sess else ("plangraph: " + (Path(plan).parent.name or "new plan") if plan and not is_new(plan) else "plangraph: new plan")
    cwd = str(Path(c["cwd"]).expanduser()) if c.get("cwd") else None
    try:
        r = hermes_gateway.run_turn(prompt, session=sess, title=title, cwd=cwd, on_event=on_event,
                                    timeout=c["timeout"], cancel=run["cancel"], answers=run["answers"])
    except Exception as e:  # noqa: BLE001 - a broken socket must still end the run and say so
        r = {"text": "", "session": sess, "error": f"lost the connection to Hermes: {e}"}
    _finish(plan, run, r.get("text") or "", r.get("session") or sess, r.get("error"))


def answer(plan: str, prompt_id: str, choice: str | None = None, text: str | None = None) -> dict:
    """The owner answered a question or approval the agent raised mid-reply."""
    run = _RUNS.get(_key(plan))
    if not run or "answers" not in run:
        raise ValueError("nothing is waiting for an answer")
    pr = next((x for x in run["prompts"] if x.get("prompt_id") == prompt_id), None)
    if not pr:
        raise ValueError("that question was already answered")
    if pr["kind"] == "approval" and choice not in (pr.get("choices") or []):
        raise ValueError(f"choose one of: {', '.join(pr.get('choices') or [])}")
    run["answers"].put({"prompt_id": prompt_id, "choice": choice, "answer": text if text is not None else choice})
    run["steps"].append({"t": time.time(), "tool": "you", "text": (choice or text or "")[:140], "ok": True})
    return {"ok": True}


def _edits_since(plan: str, since: float) -> list[dict]:
    """Plan edits written while the agent was replying (any actor but the web app), newest last, so the
    chat can show each one with its own Undo."""
    if not plan or is_new(plan):
        return []
    try:
        es = journal.read_entries(plan, ("plan.apply",))
    except Exception:  # noqa: BLE001
        return []
    out = []
    for e in es:
        if (e.get("ts") or 0) < since - 1 or e.get("actor") == "web" or e.get("undoes"):
            continue
        ops = e.get("ops") or []
        titles = [str(o.get("title") or o.get("node") or o.get("parent") or "") for o in ops if isinstance(o, dict)]
        out.append({"rev": e.get("rev"), "reason": str(e.get("reason") or "")[:200],
                    "what": f"{len(ops)} change{'s' if len(ops) != 1 else ''}" + (f": {', '.join(dict.fromkeys(x for x in titles if x))}"[:160] if titles else "")})
    return out[-10:]


def _finish(plan: str, run: dict, reply: str, sess: str | None, err: str | None) -> None:
    k = _key(plan)
    steps = [{"tool": s.get("tool"), "text": s.get("text"), "ok": s.get("ok")} for s in run["steps"]]
    msg = {"role": "agent", "text": reply or "", "error": err, "steps": steps[-60:],
           "session": sess, "secs": round(time.time() - run["started"])}
    edits = _edits_since(plan, run["started"])
    if edits:
        msg["edits"] = edits
    made = written_plan(reply, run.get("vault")) if is_new(plan) and not err else None
    if made:
        msg["plan"] = made
        _adopt(plan, made, msg)
    _append(plan, msg)
    journal.emit("agent.reply", plan, "agent", None, ok=not err, steps=len(steps))
    _RUNS.pop(k, None)


def written_plan(reply: str, vault: Path | None) -> str | None:
    """The vault-relative path from the last `PLAN: <path>` line of a reply, if it names an existing plan file in the vault."""
    if not vault:
        return None
    root = Path(vault).resolve()
    for raw in reversed(_PLAN_LINE.findall(reply or "")):
        raw = raw.strip()
        if not raw or "\n" in raw:
            continue
        f = Path(raw)
        try:
            f = (f if f.is_absolute() else root / f).resolve()
            rel = f.relative_to(root)
            if f.suffix != ".md" or not f.is_file() or ".obsidian" in rel.parts or "Archive" in rel.parts:
                continue
            with f.open(encoding="utf-8") as fh:
                head = fh.read(1200)
        except (OSError, ValueError, UnicodeDecodeError):
            continue
        if head.startswith("---") and split_frontmatter(head + "\n---" if head.count("---") < 2 else head)[0].get("type") == "plan":
            return str(rel)
    return None


def _adopt(new: str, plan: str, last: dict) -> None:
    """The plan now exists: its thread starts with the conversation so far (unless it already has one)."""
    if messages(plan):
        return
    for m in [*messages(new), last]:
        if m.get("role") in ("you", "agent"):
            _append(plan, {k: v for k, v in m.items() if k != "plan"})


def stop(plan: str) -> dict:
    run = _RUNS.get(_key(plan))
    proc = run.get("proc") if run else None
    if proc and proc.poll() is None:        # one that has ended is left alone: its pid may belong to something else
        kill_tree(proc)
    if run and run.get("cancel"):
        run["cancel"].set()
    return {"ok": True}


def _brief(inp) -> str:
    if isinstance(inp, dict):
        for f in ("command", "path", "query", "pattern", "url", "name", "code"):
            if inp.get(f):
                s = str(inp[f]).strip().splitlines()[0] if str(inp[f]).strip() else ""
                return s[:140]
        return ", ".join(f"{k}" for k in list(inp)[:4])
    return str(inp or "")[:140]
