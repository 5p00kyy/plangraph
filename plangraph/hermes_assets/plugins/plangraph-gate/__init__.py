"""plangraph-gate: a Hermes `pre_tool_call` plugin for lane-flow plangraph cards.

What it does, for a dispatcher-spawned worker on a card whose idempotency key is
`plangraph:<plan>:<node>` and whose plan says `flow: lane`:

* builder run, `kanban_request_review`: run `plangraph verify` for the node in the card's workspace (its accept
  lines, the scoped tests and, when the plan declares `ci_check:`, the project's own lint, typecheck and tests).
  Red -> veto; the failing report is the tool result, so the builder fixes it in the same session.
  Green -> `modify` the call: the report hash is stamped into the hand-off metadata, and the plan's
  `reviewer:` is filled in when the builder forgot to name one.
* builder run, `kanban_complete`: with a plan reviewer it is vetoed with "request review instead"
  (nothing is run; the checks run on the kanban_request_review call). Without one it is gated exactly
  like kanban_request_review.
* reviewer run (claimed out of `review`): untouched. The reviewer's verdict is `kanban_complete`.
* anything else (no HERMES_KANBAN_TASK, a delegate_task child, a card that is not a plangraph lane
  card, an unreadable board or plan): untouched.

If the card IS a lane card and verify cannot run (bad workspace, crash, timeout) the call is vetoed
with a plain message: a gate that fails open is no gate.

Install it into the ASSIGNEE profile only (`<profile_home>/plugins/plangraph-gate/` plus
`plugins.enabled`); a root/global install never sees worker calls.

This file must import nothing from plangraph or Hermes at module level: it runs inside the Hermes
worker's Python. plangraph runs as a subprocess:
    <python> -m plangraph.verify --gate <plan> <node> [--workspace <dir>]
Environment: PLANGRAPH_HOME (plangraph checkout, on PYTHONPATH), PLANGRAPH_GATE_PYTHON (interpreter),
PLANGRAPH_GATE_CMD (replaces "<python> -m plangraph.verify"), PLANGRAPH_GATE_TIMEOUT (seconds, default
900; clamped to just under Hermes's own hook timeout), PLANGRAPH_VAULT (the plans folder; else `vault:` in the plangraph config file; default ~/plangraph).

Hermes runs this hook under `plugins.hook_callback_timeout` (profile config.yaml; default 30 s, max 600) and
vetoes with an opaque "callback timed out" when it overruns. The gate reads that value from
HERMES_HOME/config.yaml and stops its own checks a little before it, so the builder gets a plain veto.
"""
from __future__ import annotations

import json
import os
import re
import shlex
import signal
import sqlite3
import subprocess
import sys
from pathlib import Path

HANDOFF = ("kanban_request_review", "kanban_complete")
DEFAULT_TIMEOUT = 900.0
HOOK_TIMEOUT_DEFAULT = 30.0       # Hermes's default plugins.hook_callback_timeout
HOOK_TIMEOUT_MAX = 600.0          # Hermes clamps the setting to this
HOOK_MARGIN = 5.0                 # the gate stops this long before Hermes would
MAX_MESSAGE = 4000
_SCRUB_PREFIXES = ("HERMES_KANBAN_", "HERMES_DELEGATED_CHILD")


# ---- identity: is this a lane-flow plangraph card, and which role is calling? ------------------------

def _owned_task() -> str:
    """The card this process owns as a dispatcher worker, else ''."""
    try:
        from agent.delegation_context import owned_kanban_task  # inside a Hermes worker
        return owned_kanban_task()
    except Exception:
        pass
    if os.environ.get("HERMES_DELEGATED_CHILD_CONTEXT"):
        return ""
    return (os.environ.get("HERMES_KANBAN_TASK") or "").strip()


def _db_path() -> str | None:
    p = (os.environ.get("HERMES_KANBAN_DB") or "").strip()
    if p:
        return p
    try:
        from hermes_cli import kanban_db
        return str(kanban_db.kanban_db_path())
    except Exception:
        return None


def _read_card(task_id: str) -> dict | None:
    """{key, kind, workspace, role} for the card, read-only; None when it cannot be read."""
    path = _db_path()
    if not path or not os.path.exists(path):
        return None
    try:
        conn = sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro", uri=True, timeout=5)
    except sqlite3.Error:
        return None
    try:
        conn.row_factory = sqlite3.Row
        row = conn.execute("SELECT idempotency_key, workspace_kind, workspace_path, current_run_id "
                           "FROM tasks WHERE id = ?", (task_id,)).fetchone()
        if row is None:
            return None
        run = (os.environ.get("HERMES_KANBAN_RUN_ID") or "").strip()
        run_id = int(run) if run.isdigit() else row["current_run_id"]
        role = "build"
        if run_id is not None:
            ev = conn.execute("SELECT payload FROM task_events WHERE task_id = ? AND run_id = ? "
                              "AND kind = 'claimed' ORDER BY id DESC LIMIT 1", (task_id, run_id)).fetchone()
            try:
                payload = json.loads(ev["payload"]) if ev and ev["payload"] else {}
            except ValueError:
                payload = {}
            if isinstance(payload, dict) and payload.get("source_status") == "review":
                role = "review"    # the dispatcher claimed this run out of the review lane
        return {"key": row["idempotency_key"] or "", "kind": row["workspace_kind"] or "",
                "workspace": row["workspace_path"] or "", "role": role}
    except (sqlite3.Error, ValueError):
        return None
    finally:
        conn.close()


def _lane_key(key: str) -> tuple[str, str] | None:
    """`plangraph:<plan>.md:<node>` -> (plan, node). The old flow's `...:<node>:build:<n>` and
    `...:<node>:review-retry:<card>` keys do not end in `.md:<node>`, so they are not lane cards."""
    if not key or not key.startswith("plangraph:"):
        return None
    plan, _, node = key[len("plangraph:"):].rpartition(":")
    if not plan.endswith(".md") or not node:
        return None
    return plan, node


def _plans_dir() -> Path:
    """The plans folder, resolved like plangraph does (env, then the config file's `vault:`, then ~/plangraph) without
    importing plangraph: this file runs inside the Hermes worker."""
    v = os.environ.get("PLANGRAPH_VAULT") or ""
    if not v:
        try:
            import yaml
            cfg = Path(os.environ.get("PLANGRAPH_CONFIG") or "~/.config/plangraph/config.yaml").expanduser()
            d = yaml.safe_load(cfg.read_text(encoding="utf-8")) if cfg.is_file() else None
            v = str((d or {}).get("vault") or "") if isinstance(d, dict) else ""
        except Exception:
            v = ""
    return Path(v or "~/plangraph").expanduser().resolve()


def _frontmatter(plan: str) -> dict:
    vault = _plans_dir()
    try:
        p = (vault / plan).resolve()
        if vault not in p.parents or p.suffix != ".md":
            return {}
        lines = p.read_text(errors="replace").split("\n")
    except OSError:
        return {}
    if not lines or lines[0].strip() != "---":
        return {}
    meta: dict[str, str] = {}
    for ln in lines[1:]:
        if ln.strip() == "---":
            return meta
        k, sep, v = ln.partition(":")
        if sep and k.strip().replace("_", "").replace("-", "").isalnum():
            v = v.strip()
            if len(v) >= 2 and v[0] == v[-1] and v[0] in "\"'":
                v = v[1:-1]
            meta[k.strip()] = v
    return {}


# ---- running plangraph verify -----------------------------------------------------------------------

def _gate_cmd() -> list[str]:
    custom = (os.environ.get("PLANGRAPH_GATE_CMD") or "").strip()
    if custom:
        return shlex.split(custom)
    raw = (os.environ.get("PLANGRAPH_HOME") or "").strip()
    home = Path(raw).expanduser() if raw else None
    py = os.environ.get("PLANGRAPH_GATE_PYTHON") or (str(home / ".venv" / "bin" / "python")
                                                      if home and (home / ".venv" / "bin" / "python").exists() else sys.executable)
    return [py, "-m", "plangraph.verify"]


def _hook_timeout() -> float:
    """Hermes's plugins.hook_callback_timeout for this profile (HERMES_HOME/config.yaml), as Hermes resolves
    it: unset / unreadable / negative -> 30, above 600 -> 600. 0 means Hermes does not time hooks out: inf."""
    home = Path(os.environ.get("HERMES_HOME") or "~/.hermes").expanduser()
    try:
        text = (home / "config.yaml").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return HOOK_TIMEOUT_DEFAULT
    raw = None
    try:
        import yaml
        plugins = (yaml.safe_load(text) or {}).get("plugins")
        if isinstance(plugins, dict):
            raw = plugins.get("hook_callback_timeout")
    except Exception:
        m = re.search(r"^plugins:[ \t]*(?:#.*)?\n((?:[ \t]+.*\n?|[ \t]*\n|[ \t]*#.*\n)*)", text, re.M)
        k = re.search(r"^[ \t]+hook_callback_timeout:[ \t]*['\"]?([-+0-9.eE]+)", m.group(1), re.M) if m else None
        raw = k.group(1) if k else None
    if raw is None or isinstance(raw, bool):
        return HOOK_TIMEOUT_DEFAULT
    try:
        v = float(raw)
    except (TypeError, ValueError):
        return HOOK_TIMEOUT_DEFAULT
    if v != v or v < 0:
        return HOOK_TIMEOUT_DEFAULT
    return float("inf") if v == 0 else min(v, HOOK_TIMEOUT_MAX)


def _timeout() -> float:
    """The gate's own limit: PLANGRAPH_GATE_TIMEOUT (default 900), clamped to a little under the hook timeout."""
    try:
        want = float(os.environ.get("PLANGRAPH_GATE_TIMEOUT") or DEFAULT_TIMEOUT)
    except ValueError:
        want = DEFAULT_TIMEOUT
    hook = _hook_timeout()
    return max(1.0, min(want, hook - min(HOOK_MARGIN, hook / 2))) if hook != float("inf") else want


def _timeout_error(limit: float) -> str:
    hook = _hook_timeout()
    if hook != float("inf") and limit < _own_limit():
        return (f"the checks took longer than Hermes allows plugins ({hook:g} s); raise "
                f"plugins.hook_callback_timeout in the builder profile (max {HOOK_TIMEOUT_MAX:g})")
    return f"timed out after {limit:g}s"


def _own_limit() -> float:
    try:
        return float(os.environ.get("PLANGRAPH_GATE_TIMEOUT") or DEFAULT_TIMEOUT)
    except ValueError:
        return DEFAULT_TIMEOUT


def _kill_tree(p: subprocess.Popen) -> None:
    """Kill the checks and everything below them. Each check runs in a process group of its own, and so does a
    test runner's web server, so the group of `p` is not enough. The same as plangraph/procs.py, which this
    file cannot import."""
    try:
        table = subprocess.run(["ps", "-A", "-o", "pid=,ppid="], capture_output=True, text=True, timeout=10).stdout
    except (OSError, subprocess.SubprocessError):
        table = ""
    children: dict[int, list[int]] = {}
    for line in table.splitlines():
        cols = line.split()
        if len(cols) == 2 and cols[0].isdigit() and cols[1].isdigit():
            children.setdefault(int(cols[1]), []).append(int(cols[0]))
    below, todo = [], [p.pid]
    while todo:
        kids = children.get(todo.pop(0), [])
        below += kids
        todo += kids
    try:
        os.killpg(p.pid, signal.SIGKILL)
    except OSError:
        p.kill()
    for pid in below:
        try:
            os.kill(pid, signal.SIGKILL)
        except OSError:
            pass


def _run_gate(plan: str, node: str, workspace: str, summary: str | None = None) -> dict:
    """Run `plangraph verify --gate`; {"lane":..,"ok":..,"text":..,"hash":..,"report":..} or {"error": why}.
    `summary` (the hand-off text) goes on stdin so verify can check the commit message the builder wrote."""
    cmd = _gate_cmd() + ["--gate", plan, node] + (["--workspace", workspace] if workspace else []) \
        + (["--summary-stdin"] if summary is not None else [])
    env = {k: v for k, v in os.environ.items() if not k.startswith(_SCRUB_PREFIXES)}
    home = os.path.expanduser((os.environ.get("PLANGRAPH_HOME") or "").strip())     # empty: plangraph is installed, not a checkout
    if home:
        env["PYTHONPATH"] = home + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
    limit = _timeout()
    env["PLANGRAPH_GATE_BUDGET"] = f"{limit:g}"    # verify's project CI check (plan `ci_check:`) must end inside this
    try:
        p = subprocess.Popen(cmd, cwd=home if home and os.path.isdir(home) else None, env=env,
                             stdin=subprocess.PIPE if summary is not None else subprocess.DEVNULL,
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, errors="replace",
                             start_new_session=True)
    except OSError as e:
        return {"error": f"could not start {cmd[0]}: {e}"}
    try:
        out, err = p.communicate(input=summary, timeout=limit)
    except subprocess.TimeoutExpired:
        _kill_tree(p)
        p.communicate()
        return {"error": _timeout_error(limit)}
    lines = [ln for ln in (out or "").strip().splitlines() if ln.startswith("{")]
    if not lines:
        return {"error": f"no result (exit {p.returncode}): {((err or out) or '').strip()[-400:]}"}
    try:
        return json.loads(lines[-1])
    except ValueError:
        return {"error": "unreadable result: " + lines[-1][:200]}


# ---- the hook ---------------------------------------------------------------------------------------------

def _block(message: str) -> dict:
    return {"action": "block", "message": message[:MAX_MESSAGE]}


def _pre_tool_call(tool_name: str = "", args: dict | None = None, **_kw) -> dict | None:
    if tool_name not in HANDOFF:
        return None
    task_id = _owned_task()
    if not task_id:
        return None
    card = _read_card(task_id)
    if not card or card["role"] != "build":
        return None            # unreadable, or a reviewer's verdict
    lane = _lane_key(card["key"])
    if not lane:
        return None
    plan, node = lane
    meta = _frontmatter(plan)
    if (meta.get("flow") or "").strip().lower() != "lane":
        return None
    reviewer = (meta.get("reviewer") or "").strip()
    args = args if isinstance(args, dict) else {}

    if tool_name == "kanban_complete" and reviewer:
        return _block(
            f"GATE: this is a lane card with a reviewer, so a builder does not finish it. Call "
            f"kanban_request_review(summary=<what you built and how you checked it>, reviewer={reviewer!r}) "
            f"instead of kanban_complete. The plan's checks run on that call; if they fail you get the "
            f"failing output back and can fix it in this session.")

    workspace = card["workspace"] if card["kind"] in ("dir", "worktree") else ""
    summary = args.get("summary") if isinstance(args.get("summary"), str) else ""
    res = _run_gate(plan, node, workspace, summary)
    if "error" in res or "lane" not in res:
        return _block(
            f"GATE: could not run plangraph verify for {node} ({res.get('error', 'bad result')}). Nothing was "
            f"checked, so the hand-off is held. Fix what the error names if you can and call {tool_name} again; "
            f"if it is not yours to fix, call kanban_block with that reason.")
    if not res["lane"]:
        return None            # plangraph does not know this node as a lane card
    if not res.get("ok"):
        return _block(
            f"GATE: plangraph verify is red for {node}. Fix this in your workspace (or your summary's COMMIT: and "
            f"TESTING: blocks), then call {tool_name} again (do not edit the plan or existing tests to get past "
            f"it).\n\n{res.get('text', '')}")

    metadata = args.get("metadata")
    if metadata is not None and not isinstance(metadata, dict):
        return None            # the tool will reject this itself; do not guess
    stamped = dict(metadata or {})
    stamped["plangraph"] = {"verify": "pass", "plan": plan, "node": node, "report_hash": res.get("hash", ""),
                            "at": (res.get("report") or {}).get("at", "")}
    change: dict = {"metadata": stamped}
    if reviewer and not (args.get("reviewer") or "").strip() and tool_name == "kanban_request_review":
        change["reviewer"] = reviewer
    return {"action": "modify", "args": change}


def register(ctx) -> None:
    ctx.register_hook("pre_tool_call", _pre_tool_call)
