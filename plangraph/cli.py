"""plangraph CLI: same tools as the MCP server, for the terminal and scripts."""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path

# m (mcp_server) and svc (service) are imported inside main(), not at module level: they pull
# third-party packages in (mcp -> pydantic -> pydantic_core), and a leaked PYTHONPATH can put
# versions of those that do not import ahead of the installed ones. Importing them here would
# kill the process before main() can re-exec on a clean environment; main() binds both names
# as module globals before anything uses them.

_CLEAN_ENV_MARKER = "PLANGRAPH_CLEAN_ENV"
_KEEP_PYTHONPATH = "PLANGRAPH_KEEP_PYTHONPATH"

_SCRATCH_MARKER = ".plangraph-scratch"


def _scratch_live_refusal() -> str | None:
    """'scratch vault: refusing live action' when a live action would run against a scratch vault.
    A scratch copy's plans still point their workspaces at live repos and their boards at live
    Kanban: `plangraph tick` once ran from a scratch copy and it verified inside a live
    builder worktree. So tick, autopilot, factory run and dispatch --go refuse a vault that carries
    the .plangraph-scratch marker — one line, exit 2 — unless PLANGRAPH_ALLOW_SCRATCH_LIVE=1,
    which the tests set where they need a real tick. Reads and dry runs (dispatch without --go)
    are unaffected. The vault checked is service.VAULT — the vault the engine actually operates
    on (read at import from PLANGRAPH_VAULT, or re-pointed by the tests' monkeypatch), so a stale
    or inherited PLANGRAPH_VAULT cannot refuse or unrefuse the wrong directory."""
    if os.environ.get("PLANGRAPH_ALLOW_SCRATCH_LIVE", "").strip() == "1":
        return None
    if (Path(svc.VAULT) / _SCRATCH_MARKER).is_file():
        return "scratch vault: refusing live action"
    return None


_OPS_EXPECTED = "a JSON list of ops, like [{\"op\": \"set\", \"node\": \"id\", \"field\": \"size\", \"value\": \"S\"}]"


def _read_ops(arg: str) -> list:
    """`apply`'s ops argument: `-` reads stdin, an existing file is read, anything else is the JSON itself."""
    if arg == "-":
        text, src = sys.stdin.read(), "stdin"
        if not text.strip():
            raise ValueError(f"stdin was empty: expected {_OPS_EXPECTED}")
    elif os.path.isfile(os.path.expanduser(arg)):
        with open(os.path.expanduser(arg), encoding="utf-8") as fh:
            text, src = fh.read(), f"file {arg}"
    else:
        text, src = arg, ""
        if not arg.lstrip().startswith(("[", "{")) and re.search(r"\.json\s*$|[/\\]", arg):
            raise ValueError(f"no such file: {arg} (apply takes {_OPS_EXPECTED}, as a file path, - for stdin, or inline)")
    try:
        ops = json.loads(text)
    except ValueError as e:
        where = f" in {src}" if src else ""
        hint = "" if src else " (give a file path, - to read stdin, or the JSON itself)"
        raise ValueError(f"could not read the ops{where}: {e}. apply expects {_OPS_EXPECTED}{hint}") from None
    if not isinstance(ops, list):
        raise ValueError(f"apply expects {_OPS_EXPECTED}, got a JSON {type(ops).__name__}"
                         + (f" in {src}" if src else ""))
    return ops


def _entry_argv() -> list[str]:
    """The command line that runs this same entry again after a re-exec: the console script's own
    path when it was started as one, `-m <module>` when started with -m — under -m, sys.argv[0] is
    the module's file path, which would break the package's relative imports if re-run as a plain
    file."""
    args = list(sys.argv[1:])
    if __name__ == "__main__":
        mod = getattr(__spec__, "name", None) or "plangraph.cli"
        return [sys.executable, "-m", mod, *args]
    script = sys.argv[0] if sys.argv else ""
    if script:
        return [sys.executable, script, *args]
    return [sys.executable, "-m", "plangraph.cli", *args]


def _installed_under_site_packages() -> bool:
    """True when this plangraph package lives under a site-packages folder — a real install that
    the clean environment still finds. A source checkout (development, a worktree, an editable
    install mapped at the repo) skips the re-exec: there PYTHONPATH may be the only way the code
    is found, so dropping it could leave plangraph unimportable."""
    return any(part == "site-packages" for part in Path(__file__).parts)


def _clean_env_reexec() -> None:
    """A leaked PYTHONPATH (the worker shell's, another virtualenv's) puts the wrong versions on
    sys.path ahead of the installed ones, and plangraph dies on import. When one is set, re-exec
    once with PYTHONPATH and PYTHONHOME removed and PLANGRAPH_CLEAN_ENV set, so the process runs
    plangraph's own installed code and every child process it starts inherits the clean
    environment. PLANGRAPH_KEEP_PYTHONPATH opts out, and the marker makes a second re-exec
    impossible, so the pair cannot loop."""
    env = os.environ
    if env.get(_CLEAN_ENV_MARKER) or env.get(_KEEP_PYTHONPATH):
        return
    if not env.get("PYTHONPATH"):
        return
    if not _installed_under_site_packages():
        return
    clean = {k: v for k, v in env.items() if k not in ("PYTHONPATH", "PYTHONHOME")}
    clean[_CLEAN_ENV_MARKER] = "1"
    os.execve(sys.executable, _entry_argv(), clean)


def main(argv: list[str] | None = None) -> int:
    """Every command ends in one plain line on failure, never a traceback: the same ERROR:/CONFLICT:
    wording the MCP tools return (mcp_server._safe), because several commands call past that wrapper."""
    _clean_env_reexec()
    global m, svc
    from . import mcp_server as m
    from . import service as svc
    from .ops import Conflict, OpError
    from .registry import HermesMissing
    from . import registry, settings
    settings.ensure_plans_dir()
    registry.add_hermes_to_path()
    try:
        return _main(argv)
    except Conflict as e:
        print(f"CONFLICT: {_msg(e)}")
        return 1
    except (HermesMissing, OpError, ValueError, KeyError, FileNotFoundError, FileExistsError) as e:
        print(f"ERROR: {_msg(e)}")
        return 1


def _msg(e: Exception) -> str:
    # str(KeyError('x')) is "'x'" with the quotes; the bare message reads better
    return str(e.args[0]) if isinstance(e, KeyError) and e.args else str(e)


def _when(ts) -> str:
    import time
    try:
        return time.strftime("%Y-%m-%d %H:%M", time.localtime(float(ts)))
    except (TypeError, ValueError):
        return "-"


def _render_list(d: dict) -> str:
    c = d["counts"]
    head = f"{c['open']} open, {c['accepted']} accepted, {c['dropped']} dropped"
    rows = []
    for p in d["items"]:
        flags = ("  STALE" if p.get("stale") else "") + ("  PROBLEMS" if p.get("problems") else "")
        rows.append(f"{p['id']}  {p['status']}  {_when(p.get('created'))}  {p.get('actor') or '-'}  "
                    f"{(p.get('reason') or '').splitlines()[0][:100] if p.get('reason') else ''}{flags}")
    return "\n".join([head] + rows)


def _render_proposal(pv: dict) -> str:
    p = pv["proposal"]
    out = [f"{p['id']}  {p['status']}  by {p.get('actor') or '-'}  {_when(p.get('created'))}", f"Why: {p.get('reason') or '-'}"]
    if p["status"] == "accepted":
        out.append(f"Accepted by {p.get('decided_by')} as revision {p.get('rev')}" + (" (overridden)" if p.get("overridden") else ""))
    if p["status"] == "dropped":
        out.append(f"Dropped by {p.get('decided_by')}: {p.get('drop_reason')}")
    for g in pv["gates"]:
        out.append(f"Held because: {g}")
    for x in pv["impact"]:
        out.append(f"Impact: {x}")
    for x in pv["problems"]:
        out.append(f"Problem: {x}")
    if pv["stale"]:
        out.append("STALE: the plan changed since this was drafted. " + (
            f"Re-draft it: plangraph proposal {p['plan']} {p['id']} --redraft" if p.get("request")
            else "It cannot be re-drafted (made by hand); drop it and propose again."))
    elif p["status"] == "open":
        out.append(("Accept with: plangraph proposal %s %s --accept" % (p["plan"], p["id"]))
                   + (" --override (it has unresolved problems)" if pv["needs_override"] else ""))
    out.append("\nDiff:\n" + (pv.get("diff") or "")[:4000])
    return "\n".join(out)


def _proposal_command(a) -> str:
    from . import proposals
    if a.accept:
        try:
            r = svc.proposal_accept(a.path, a.id, "cli", a.override)
        except proposals.StaleProposal as e:
            raise ValueError(str(e) + (f" Re-draft it: plangraph proposal {a.path} {a.id} --redraft" if e.can_redraft else "")) from None
        res = r["result"]
        return f"accepted {a.id}: WRITTEN {', '.join(res.get('written', []))} (revision {res.get('revision')})"
    if a.drop is not None:
        r = svc.proposal_drop(a.path, a.id, a.drop, "cli")
        return f"dropped {a.id}: {r['drop_reason']}"
    if a.redraft:
        new = proposals.redraft(a.path, a.id)
        return f"re-drafted {a.id} as {new['id']} against the plan as it is now; review it: plangraph proposal {a.path} {new['id']}"
    pv = svc.proposal_preview(a.path, a.id)
    return json.dumps(pv, indent=1) if a.json else _render_proposal(pv)


def _relink_command(a) -> str:
    """`plangraph relink <plan> <section>`: the suggested links for a new or merged section,
    and with --propose one proposal holding them all. Never writes the plan itself."""
    from . import proposals, relink
    from .model import load_plan, resolve_need
    rel = svc._require_plan(a.path)
    plan = load_plan(svc.VAULT, rel)
    section = resolve_need(plan, a.section)
    if section is None:
        raise ValueError(f"no node '{a.section}' in {rel}")
    ops, dropped = relink.examine(plan, section)
    proposal = None
    line = ""
    if a.propose:
        if not ops:
            line = "nothing to propose: no suggested links"
        else:
            p = proposals.create(rel, ops,
                                 reason=f"relink: {len(ops)} suggested link(s) for {section}",
                                 actor="relink")
            proposal = p["id"]
            line = (f"proposal {p['id']}: {len(ops)} link(s) stored as one proposal for {section}; "
                    f"the plan is unchanged until the owner accepts or drops it")
    if a.json:
        return json.dumps({"plan": rel, "section": section, "ops": ops,
                           "dropped": dropped, "proposal": proposal}, indent=1)
    lines = [f"link: {o['from']} -> {o['to']}    {o['reason']}" for o in ops]
    if not ops:
        lines.append(f"no suggested links for {section}")
    lines += [f"dropped: {d['from']} -> {d['to']}    {d['why']}" for d in dropped]
    if line:
        lines.append(line)
    return "\n".join(lines)


def _accept_line(nid: str, r: dict) -> str:
    """One plain answer for an acceptance: the node is done, and what happened to its files."""
    lines = [f"accepted {nid}: status done (revision {r.get('revision')})"]
    c = r.get("commit")
    if c is None:
        lines.append("nothing committed: the plan does not opt in with commit_on_accept: true, or the task owns no files")
    elif isinstance(c, dict):
        lines.append(f"commit problem: {c.get('error')}")
    else:
        lines.append(f"commit {c}")
    return "\n".join(lines)


def _pause_line(st: dict) -> str:
    """One plain line for a factory state: which pause level is on, if any."""
    if not st["paused"]:
        return f"mode {st['mode']}, running"
    if st.get("pause") == "now":
        return f"mode {st['mode']}, paused: stopped now (running tasks parked, their builders stopped)"
    return f"mode {st['mode']}, paused: not sending new work (running tasks finish)"


def _status_line(st: dict) -> str:
    """The plan's autonomy mode, flow (lane or old) and pause level, read from factory.autopilot -- then,
    on the next line, why nothing is moving when the factory has nothing it can send (`st["idle"]`: the
    task waiting on the owner and the reason it waits). The mode line is unchanged, on its own, when
    there is nothing idle to report."""
    flow = "lane" if st.get("flow") == "lane" else "old"
    if not st["paused"]:
        pause = "running"
    elif st.get("pause") == "now":
        pause = "stopped now"
    else:
        pause = "stopped sending"
    line = f"mode {st['mode']}, flow {flow}, {pause}"
    idle = st.get("idle")
    if not idle:
        return line
    from . import factory
    return line + "\n" + factory.idle_text(idle)


def _config_cmd(action: str, key: str, value: str | None) -> str:
    """`plangraph config [list|get KEY|set KEY VALUE|path]`: the Settings screen from a terminal."""
    from . import settings
    if action == "path":
        return str(settings.path())
    rows = [e for e in settings.effective() if not e.get("secret")]
    if action == "list":
        w = max(len(e["key"]) for e in rows)
        return "\n".join(f"{e['key']:<{w}}  {e['value'] if e['value'] != '' else '(unset)'}  [{e['source']}]" for e in rows)
    if not key:
        raise ValueError(f"config {action} needs a key; `plangraph config list` shows them")
    row = next((e for e in rows if e["key"] == key), None)
    if row is None:
        raise KeyError(f"no setting called {key!r}; `plangraph config list` shows them")
    if action == "get":
        return str(row["value"])
    if value is None:
        raise ValueError("config set needs a value (an empty one resets the key to its default)")
    res = settings.save({key: value})
    note = " (takes effect after plangraph restarts)" if res.get("restart") else ""
    return f"{key} = {value or '(default)'}{note}"


def _update_check() -> str:
    """`plangraph update --check`: one plain line — up to date, or the newer release and how to get it."""
    from . import update
    from . import __version__
    d = update.latest()
    if d is None or not update.is_newer(d, __version__):
        return "up to date"
    newer = str(d.get("version") or d.get("tag") or "")
    return f"{__version__} -> {newer} ({update.how_installed()}): plangraph update"


def _main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="plangraph")
    from . import __version__
    p.add_argument("--version", action="version", version=f"plangraph {__version__}")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("list")
    for name in ("show", "next", "check", "gaps", "spec", "canvas", "refresh", "json", "retro", "critique"):
        s = sub.add_parser(name)
        s.add_argument("path")
        if name == "show":
            s.add_argument("--focus", default="")
            s.add_argument("--depth", type=int, default=3)
    for name in ("tick", "digest"):
        sub.add_parser(name).add_argument("path")
    s = sub.add_parser("ledger", help="what each task's build loop cost: rounds, worker time, reviews, waits")
    s.add_argument("path")
    s.add_argument("--json", action="store_true", help="the same data as JSON")
    s = sub.add_parser("replay", help="decide every recorded hold again with today's rules (read-only): false alarms that clear, real problems that must still stop")
    s.add_argument("path")
    s.add_argument("--json", action="store_true", help="every replayed hold as JSON")
    s.add_argument("--meta", action="append", default=[], help="try a frontmatter value, e.g. --meta reviewer_heavy=reviewer")
    s = sub.add_parser("recheck", help="rerun held cards' checks without a model (accept lines, suite, typecheck); a newer verify lets the next tick decide them again")
    s.add_argument("path")
    s.add_argument("id", nargs="?", default="", help="one task (always rerun); omit for every card held only on a reason a rerun can clear")
    s.add_argument("--json", action="store_true")
    s = sub.add_parser("undo")
    s.add_argument("path")
    s.add_argument("id")
    s = sub.add_parser("autopilot")
    s.add_argument("path")
    s.add_argument("--pause", action="store_true", help="Stop sending new work (running work finishes)")
    s.add_argument("--now", action="store_true", help="with --pause: also park running tasks and stop their builders (lane plans only)")
    s.add_argument("--resume", action="store_true")
    for name in ("node", "brief", "suggest", "verify"):
        s = sub.add_parser(name)
        s.add_argument("path")
        s.add_argument("id")
        if name == "suggest":
            s.add_argument("person", nargs="?", default="",
                           help="GitHub name to suggest for the task; omit to ask the planner for a split instead")
    s = sub.add_parser("take", help="take a task on a shared plan so the other person sees it is yours")
    s.add_argument("path")
    s.add_argument("task", help="task id or title")
    s = sub.add_parser("hand-back", help="hand back a task you hold on a shared plan")
    s.add_argument("path")
    s.add_argument("task", help="task id or title")
    s = sub.add_parser("relink", help="Suggest links for a new or merged section; --propose stores them as one proposal")
    s.add_argument("path", help="the plan file (vault-relative)")
    s.add_argument("section", help="the section (node id or title) to suggest links for")
    s.add_argument("--propose", action="store_true",
                   help="store the suggestions as one proposal (actor: relink) for the owner to accept or drop")
    s.add_argument("--json", action="store_true", help="the same data as JSON")
    s = sub.add_parser("survey", help="the context pack a spec writer starts from: the components a goal or the plan's open anchors touch, with hubs, edges, churn, tasks, decisions and proving commands")
    s.add_argument("path")
    s.add_argument("--goal", default="", help="the goal text, matched against the map's component titles and file names")
    s.add_argument("--budget", type=int, default=9000, help="max characters (default 9000)")
    s = sub.add_parser("new", help="a goal paragraph becomes a drafted plan: the plan file is created and the spec writer's body comes back as a proposal")
    s.add_argument("path", help="vault-relative .md path of the new plan")
    s.add_argument("--goal", required=True, help="the goal paragraph the plan is drafted from")
    s.add_argument("--repo", default="", help="the repo checkout the plan's builders work in")
    s.add_argument("--repo-host", default="", help="the host the repo checkout lives on (frontmatter repo_host:)")
    s.add_argument("--project", default="", help="the project the plan belongs to")
    s.add_argument("--profile", default="", help="the Hermes profile that drafts the body (frontmatter spec_writer:); the default is Settings > Plan writer, else the first of planner, reviewer that exists")
    s.add_argument("--title", default="", help="the plan's name (default: a short title cut from the goal)")
    s.add_argument("--new-repo", action="store_true", help="--repo is a folder name to create under the repos root (git init plus a README commit)")
    s = sub.add_parser("accept", help="the owner accepts finished work: the same service path as the web's Accept (POST /api/accept)")
    s.add_argument("path")
    s.add_argument("id")
    s.add_argument("--json", action="store_true", help="the same data as JSON")
    s = sub.add_parser("add")
    s.add_argument("path")
    s.add_argument("parent", help="node id to add under; root for a top-level task")
    s.add_argument("title")
    s.add_argument("--accept", action="append", default=[], help="acceptance line (repeatable)")
    s.add_argument("--code", action="append", default=[], help="code anchor (repeatable)")
    s.add_argument("--needs", action="append", default=[], help="node this needs first (repeatable)")
    s.add_argument("--size", default="", help="S|M|L|XL")
    s.add_argument("--write", action="store_true", help="write (default is dry run)")
    s = sub.add_parser("apply")
    s.add_argument("path")
    s.add_argument("ops", help="a JSON list of ops: the path of a .json file, - for stdin, or the JSON itself")
    s.add_argument("--write", action="store_true", help="write (default is dry run)")
    s = sub.add_parser("proposals", help="a plan's proposals: edits held for the owner to accept or drop")
    s.add_argument("path")
    s.add_argument("--status", default="", help="open (default) | accepted | dropped | all")
    s.add_argument("--json", action="store_true", help="the same data as JSON")
    s = sub.add_parser("proposal", help="show one proposal with a fresh preview; decide it with --accept, --drop or --redraft")
    s.add_argument("path")
    s.add_argument("id")
    act = s.add_mutually_exclusive_group()
    act.add_argument("--accept", action="store_true", help="apply it as one revision")
    act.add_argument("--drop", metavar="REASON", default=None, help="drop it; the reason is required and kept")
    act.add_argument("--redraft", action="store_true", help="ask the planner again against the plan as it is now")
    s.add_argument("--override", action="store_true", help="with --accept: accept even though it has unresolved problems")
    s.add_argument("--json", action="store_true", help="show: the same data as JSON")
    s = sub.add_parser("dispatch")
    s.add_argument("path")
    s.add_argument("--board", required=True, help="board to send tasks to (required; dispatch has no default board and does not read the plans.board setting)")
    s.add_argument("--assignee", required=True, help="profile that builds the tasks (required)")
    s.add_argument("--wave", type=int, default=1)
    s.add_argument("--node", action="append", default=[])
    s.add_argument("--skill", action="append", default=[], help="skill to load on the cards (repeatable, max 3 with plan/node skills)")
    s.add_argument("--go", action="store_true", help="create cards (default is dry run)")
    s.add_argument("--release", action="store_true", help="create cards ready to run (default: held as blocked)")
    s.add_argument("--force", action="store_true", help="send a leaf an auto plan would refuse as too big or uncheckable")
    s = sub.add_parser("see", help="screenshot the plan's preview: file at desktop and phone size and measure it")
    s.add_argument("path")
    s.add_argument("--node", default="", help="also judge this node's screen: accept lines")
    s.add_argument("--out", default="", help="folder for the PNGs and facts.json (default: a new temp folder)")
    s = sub.add_parser("factory", help="the factory runner")
    fsub = s.add_subparsers(dest="fcmd", required=True)
    f = fsub.add_parser("pause", help="Stop sending new work for a plan; --now also parks running tasks and stops their builders")
    f.add_argument("path")
    f.add_argument("--now", action="store_true", help="Stop now: park running tasks and stop their builders (lane plans only)")
    f = fsub.add_parser("resume", help="let a paused plan send work again (parked tasks are unblocked)")
    f.add_argument("path")
    f = fsub.add_parser("status", help="one line: the plan's autonomy mode, flow and pause level")
    f.add_argument("path")
    f = fsub.add_parser("run", help="tick every shadow/auto plan that is not paused, on a loop")
    f.add_argument("--plans", default="", help="only plans whose vault path matches this glob")
    f.add_argument("--every", type=float, default=20.0, help="seconds between passes (default 20)")
    f.add_argument("--once", action="store_true", help="one pass, then exit")
    s = sub.add_parser("ci-watch", help="turn a failed GitHub CI run on a plan's integration branch into a held fix card "
                                        "(dry run unless --go; --arm first)")
    s.add_argument("--go", action="store_true", help="create the cards and record state (default is a dry run)")
    s.add_argument("--arm", action="store_true", help="record now as the cut-off: only runs created after it are acted on")
    s.add_argument("--release", action="store_true", help="create the card ready to run (default: held as blocked)")
    s.add_argument("--run", default="", metavar="ID", help="dry run: show the card one given run id would have produced")
    s.add_argument("--branch", default="", help="only this integration branch")
    s = sub.add_parser("lessons", help="evidence-cited lessons from failed cards: scan, review, accept into a skill file")
    lsub = s.add_subparsers(dest="lcmd", required=True)
    l = lsub.add_parser("scan", help="failed cards (and `finding: lesson:` comments) in a plan's last hours; --draft asks a model")
    l.add_argument("path")
    l.add_argument("--since", type=float, default=24.0, metavar="HOURS", help="look back this many hours (default 24)")
    l.add_argument("--draft", action="store_true", help="draft one lesson per new failure and queue it as proposed")
    l.add_argument("--profile", default="", help="Hermes profile that drafts (default: the plan's lessons_profile:, else its planner:)")
    l.add_argument("--json", action="store_true", help="the same data as JSON")
    l = lsub.add_parser("list", help="the lesson queue, every plan")
    l.add_argument("--status", default="", help="proposed | accepted | rejected | none (default: all)")
    l.add_argument("--json", action="store_true", help="the same data as JSON")
    l = lsub.add_parser("accept", help="append a proposed lesson to the lessons skill file")
    l.add_argument("id")
    l.add_argument("--into", default="", metavar="PATH", help="markdown file (default: $PLANGRAPH_LESSONS_FILE, else the builder profile's plangraph-lessons skill)")
    l = lsub.add_parser("reject", help="drop a proposed lesson")
    l.add_argument("id")
    s = sub.add_parser("serve", help="run the web UI; the port is --port, else PLANGRAPH_PORT, else Settings, else 8470")
    s.add_argument("--port", type=int, default=None, help="port to listen on (beats PLANGRAPH_PORT and Settings)")
    s = sub.add_parser("share", help="put a plan on a new plan branch of its repository so someone else can open it")
    s.add_argument("path", help="the plan file (vault-relative)")
    s = sub.add_parser("open", help="open a plan someone shared: registers Shared/<repo>.md in your plans folder, autonomy off")
    s.add_argument("repo", help="owner/repo or a repository url")
    s.add_argument("--checkout", default="", metavar="PATH", help="where your clone of the repository is")
    s = sub.add_parser("config", help="show or change plangraph's settings (the same ones as the Settings screen)")
    s.add_argument("action", nargs="?", choices=("list", "get", "set", "path"), default="list")
    s.add_argument("key", nargs="?", default="")
    s.add_argument("value", nargs="?", default=None, help="with set: the new value (empty resets the key to its default)")
    s = sub.add_parser("update", help="keep this plangraph install current")
    s.add_argument("--check", action="store_true",
                   help="one line: whether a newer release exists, and how to install it")
    s.add_argument("--yes", action="store_true",
                   help="skip the one confirmation and update now")
    s = sub.add_parser("hermes", help="manage the Hermes side of plangraph")
    hsub = s.add_subparsers(dest="hcmd", required=True)
    h = hsub.add_parser("install", help="link the plangraph worker skills into Hermes profiles")
    h.add_argument("--profile", action="append", default=[], help="profile to link into (repeatable; default: builder and reviewer)")
    h.add_argument("--write", action="store_true", help="create the symlinks (default is dry run)")
    h = hsub.add_parser("doctor", help="what is missing before a plan can run, in plain words, with a fix for each")
    h.add_argument("plan", nargs="?", default="", help="vault-relative plan path (omit to check only the host)")
    h.add_argument("--json", action="store_true", help="machine-readable items")
    h = hsub.add_parser("setup", help="create the Hermes profiles, skills and gate plugin a plan needs (dry run unless --apply)")
    h.add_argument("--preset", required=True, choices=["local", "cheap-api", "subscription"],
                   help="local: your local server does every role; cheap-api: a cheap model builds, a stronger one reviews; "
                        "subscription: your default model does every role")
    h.add_argument("--apply", action="store_true", help="make the changes (default is a dry run that only prints the plan)")
    h.add_argument("--base-url", metavar="URL", help="with --preset local: your model server's address, e.g. http://10.0.1.20:8080/v1; added to Hermes for you")
    h.add_argument("--model", metavar="ID", help="with --base-url: the model id the server runs")
    h.add_argument("--provider-name", default="local", metavar="NAME", help="with --base-url: what Hermes calls the server (default: local)")
    h.add_argument("--api-key-env", metavar="VAR", help="with --base-url: the NAME of an environment variable holding the server's key; "
                                                          "handed to Hermes, never printed or kept by plangraph")
    for role in ("builder", "reviewer", "planner"):
        h.add_argument(f"--{role}", default=role, metavar="PROFILE", help=f"name of the {role} profile (default: {role})")
    a = p.parse_args(argv)
    live_action = (a.cmd in ("tick", "autopilot")
                   or (a.cmd == "factory" and a.fcmd == "run")
                   or (a.cmd == "ci-watch" and (a.go or a.arm))
                   or (a.cmd == "dispatch" and a.go))
    if live_action:
        refusal = _scratch_live_refusal()
        if refusal:
            print(refusal)
            return 2
    out: str = ""

    if a.cmd == "list":
        out = m.plan_list(for_cli=True)
    elif a.cmd == "show":
        out = m.plan_show(a.path, a.focus, a.depth)
    elif a.cmd == "next":
        out = m.plan_next(a.path)
        # why nothing is moving, the sentence `factory status` shows: an approved card waiting on the owner
        # is not ready work, it is the owner's turn
        from . import factory
        idle = factory.autopilot(a.path).get("idle")
        if idle:
            out += "\n\nWaiting on you: " + factory.idle_text(idle)
    elif a.cmd == "check":
        out = m.plan_check(a.path)
    elif a.cmd == "critique":
        from . import critique
        out = critique.critique_cli(a.path)
    elif a.cmd == "gaps":
        out = m.plan_gaps(a.path)
    elif a.cmd == "spec":
        out = svc.export_spec(a.path)
    elif a.cmd == "canvas":
        out = json.dumps(svc.export_canvas(a.path))
    elif a.cmd == "refresh":
        out = json.dumps(svc.refresh_code_graph(a.path))
    elif a.cmd == "json":
        out = json.dumps(svc.view(a.path), indent=1)
    elif a.cmd == "retro":
        from . import retro as retro_mod
        out = retro_mod.report(a.path)
    elif a.cmd == "ledger":
        from . import retro as retro_mod
        d = retro_mod.ledger(a.path)
        out = json.dumps(d, indent=1) if a.json else retro_mod.render_ledger(d)
    elif a.cmd in ("tick", "digest", "undo", "autopilot"):
        from . import factory
        if a.cmd == "tick":
            out = json.dumps(factory.tick(a.path), indent=1)
        elif a.cmd == "digest":
            d = factory.digest(a.path)
            out = "\n".join(f"{i['at']}  {i['title']}  {i['commit'] or '-'}  {i['summary'] or ''}"
                            + ("  (undone)" if i["undone"] else "") for i in d["items"]) or "Nothing landed yet."
        elif a.cmd == "undo":
            out = json.dumps(factory.undo(a.path, a.id))
        else:
            if a.now and not a.pause:
                raise ValueError("--now goes with --pause")
            st = factory.set_paused(a.path, "now" if a.now else True) if a.pause else factory.set_paused(a.path, False) if a.resume \
                else factory.autopilot(a.path)
            out = _pause_line(st)
    elif a.cmd == "node":
        out = m.plan_node(a.path, a.id)
    elif a.cmd == "brief":
        out = m.plan_brief(a.path, a.id)
    elif a.cmd == "suggest":
        out = m.plan_suggest(a.path, a.id, a.person) if a.person else m.plan_suggest_split(a.path, a.id)
    elif a.cmd == "take":
        out = m.plan_take(a.path, a.task)
    elif a.cmd == "hand-back":
        out = m.plan_hand_back(a.path, a.task)
    elif a.cmd == "relink":
        out = _relink_command(a)
    elif a.cmd == "verify":
        out = m.plan_verify(a.path, a.id)
    elif a.cmd == "survey":
        from . import survey
        out = survey.command(a.path, a.goal, a.budget)
    elif a.cmd == "new":
        from . import intake
        d = intake.draft_plan(a.path, a.goal, None, repo=a.repo, repo_host=a.repo_host,
                              project=a.project, profile=a.profile, title=a.title, new_repo=a.new_repo)
        if d["ok"]:
            pid = d["proposal"]["id"]
            summary = intake.draft_summary(a.path, d["ops"])
            out = (f"drafted {a.path}: proposal {pid} - {len(d['ops'])} op(s) by "
                   f"{d['profile']} in {d['attempts']} attempt(s)\n"
                   + (summary + "\n" if summary else "") +
                   f"Review it: plangraph proposal {a.path} {pid}\n"
                   f"Accept it: plangraph proposal {a.path} {pid} --accept")
        else:
            if d.get("hermes_missing"):
                out = (f"ERROR: {a.path}: {intake.NO_HERMES_DRAFT} "
                       f"(profile {d['profile']}, {d['attempts']} attempt(s))")
            else:
                made = ("it was not kept (nothing in it), so you can run the command again" if d.get("stub_removed")
                        else "the plan file was kept with its goal")
                out = (f"ERROR: {a.path}: no proposal was drafted, {made}: {d['error']} "
                       f"(profile {d['profile']}, {d['attempts']} attempt(s))")
    elif a.cmd == "replay":
        from . import replay as rp
        over = dict(x.split("=", 1) for x in a.meta if "=" in x)
        r = rp.replay(a.path, over)
        out = rp.main_json(r) if a.json else rp.text(r)
        if r["summary"]["unsafe"]:
            print(out)
            return 1
    elif a.cmd == "recheck":
        from . import factory
        done = factory.recheck_held(a.path, a.id, actor="cli", force=bool(a.id))
        if a.json:
            out = json.dumps(done, indent=1)
        else:
            out = "\n".join(f"{d['node']}: {'green' if d['ok'] else 'still red'}"
                            + (f" ({', '.join(d['now'])})" if d["now"] else "") + f"  was: {', '.join(d['was'])}"
                            for d in done) or "Nothing is held on a reason a rerun can clear."
    elif a.cmd == "accept":
        r = svc.accept(a.path, a.id, actor="cli")
        out = json.dumps(r, indent=1) if a.json else _accept_line(a.id, r)
    elif a.cmd == "add":
        out = m._add_text(a.path, a.parent, a.title, a.accept or None, a.code or None,
                          a.needs or None, a.size, dry_run=not a.write, actor="cli")
    elif a.cmd == "apply":
        ops = _read_ops(a.ops)
        out = m._apply_text(a.path, ops, dry_run=not a.write, actor="cli")
    elif a.cmd == "proposals":
        d = svc.proposals_list(a.path, a.status or None)
        out = json.dumps(d, indent=1) if a.json else _render_list(d)
    elif a.cmd == "proposal":
        if a.override and not a.accept:
            raise ValueError("--override goes with --accept")
        out = _proposal_command(a)
    elif a.cmd == "dispatch":
        out = m.plan_dispatch(a.path, a.board, a.assignee, a.wave, a.node or None, not a.go, not a.release,
                              skills=a.skill or None, force=a.force)
    elif a.cmd == "see":
        from . import see
        out, code = see.command(a.path, a.node or None, a.out or None)
        print(out)
        return code
    elif a.cmd == "hermes":
        from . import registry
        if a.hcmd == "doctor":
            items = registry.doctor(a.plan or None, svc.VAULT)
            print(json.dumps(items, indent=1) if a.json else registry.render_doctor(items))
            return 1 if any(i["state"] == "fix" for i in items) else 0
        if a.hcmd == "setup":
            prov = None
            if a.base_url or a.model:
                key = ""
                if a.api_key_env:
                    key = os.environ.get(a.api_key_env, "")
                    if not key:
                        print(f"ERROR: --api-key-env {a.api_key_env} names an environment variable that is not set or is empty")
                        return 1
                prov = {"name": a.provider_name, "url": a.base_url or "", "model": a.model or "", "key": key}
            acts = registry.setup(a.preset, apply=a.apply, names={r: getattr(a, r) for r in registry.SETUP_ROLES}, provider=prov)
            print(registry.render_setup(acts, a.preset, a.apply))
            return 1 if any(i["state"] == "problem" for i in acts) else 0
        out = "\n".join(registry.install_skills(a.profile or ["builder", "reviewer"], write=a.write))
    elif a.cmd == "factory":
        if a.fcmd in ("pause", "resume"):
            from . import factory
            if a.fcmd == "pause":
                st = factory.set_paused(a.path, "now" if a.now else "sending")
            else:
                st = factory.set_paused(a.path, False)
            print(_pause_line(st))
            return 0
        if a.fcmd == "status":
            from . import factory
            print(_status_line(factory.autopilot(a.path)))
            return 0
        from . import runner
        return runner.run(a.plans, a.every, a.once)
    elif a.cmd == "ci-watch":
        from . import cifix
        only = [t for t in cifix.load_targets() if not a.branch or t["branch"] == a.branch]
        res = cifix.watch(go=a.go, release=a.release, arm=a.arm, only=only, run_id=a.run)
        print(cifix.render(res, a.go))
        if a.run:
            for x in res["actions"]:
                if x.get("body"):
                    print("\n--- card body ---\n" + x["body"])
        return 1 if res["errors"] else 0
    elif a.cmd == "lessons":
        from . import lessons
        if a.lcmd == "scan":
            r = lessons.scan(a.path, a.since, draft_it=a.draft, profile=a.profile or None)
            out = json.dumps(r, indent=1) if a.json else lessons.render_scan(r, a.draft)
        elif a.lcmd == "list":
            es = lessons.read_queue(None, a.status or None)
            out = json.dumps(es, indent=1) if a.json else lessons.render_list(es)
        elif a.lcmd == "accept":
            r = lessons.accept(a.id, a.into or None)
            out = f"accepted {r['id']} into {r['file']} ({r['bullets']} bullets)" + (
                f"; rolled off: {', '.join(r['rolled_off'])}" if r["rolled_off"] else "")
        else:
            out = f"rejected {lessons.reject(a.id)['id']}"
    elif a.cmd == "share":
        from . import sharing
        out = sharing.render_share(sharing.share(a.path))
    elif a.cmd == "open":
        from . import sharing
        out = sharing.render_open(sharing.open_shared(a.repo, a.checkout))
    elif a.cmd == "config":
        out = _config_cmd(a.action, a.key, a.value)
    elif a.cmd == "update":
        if a.check:
            out = _update_check()
        else:
            from . import update
            out, code = update.run(yes=a.yes)
            print(out)
            return code
    elif a.cmd == "serve":
        if a.port is not None:      # flag > env var > Settings > default: api.main resolves the rest
            os.environ["PLANGRAPH_PORT"] = str(a.port)
        from .api import main as serve
        serve()
        return 0
    print(out)
    if a.cmd == "verify":
        return 0 if out.startswith("PASS") else 1
    if a.cmd == "check":
        return 1 if any(line.startswith("[error]") for line in out.splitlines()) else 0
    return 1 if isinstance(out, str) and out.startswith(("ERROR", "CONFLICT")) else 0


if __name__ == "__main__":
    sys.exit(main())
