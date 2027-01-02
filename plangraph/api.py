"""HTTP API + static web UI. Bind to localhost; expose on the tailnet with Tailscale Serve.

GET  /api/plans                         list plans (frontmatter type: plan)
GET  /api/plan?path=...                 full view (nodes, edges, waves, checks, overlays)
GET  /api/node?path=...&id=...          node detail (impact, upstream/downstream, conflicts)
GET  /api/brief?path=...&id=...         worker brief (markdown)
GET  /api/spec?path=...                 flattened spec (markdown)
POST /api/apply  {path, ops, base, dry_run, source?, reason?}   edit ops -> markdown (409 on stale base). When the
                                        proposal gate fires (reopens finished work, crosses plans, model draft) nothing is
                                        written: 202 {applied: false, proposal_id, proposal, gates, message}. A dry run
                                        never writes and carries `gates` (why a real apply would be held; [] if none).
GET  /api/proposals?path=...&status=... the plan's proposals (beside its journal): open ones, or status=all|accepted|dropped
GET  /api/proposal?path=...&id=...      one proposal with a fresh preview against the plan as it stands now
POST /api/proposal/accept {path, id, override?, note?}   apply it as ONE revision (409 {detail, can_redraft} when stale)
POST /api/proposal/drop {path, id, reason}               drop it; the reason is required and kept
POST /api/proposal/redraft {path, id}   ask the planner again for a stale proposal that kept its request (slow; blocks)
POST /api/proposal/refine {path, id|proposal, feedback}   redraft an open intake draft with the owner's words: {job};
GET  /api/proposal/refine/{job}         {state: refining|checking|ready|failed, proposal?, error?, seconds}
POST /api/canvas {path}                 write the Obsidian canvas view
POST /api/new/questions {goal, kind?, repo?, notes?, answers?, planner?, context_exclude?, include_projects?}   {questions: [{id, q, suggestions, prefill?: {answer, source}}], context: [{path, name, chars, why}], title}, one planner call
                                        (`title`: a short plan name proposed in the same call, a clause-cut fallback when the reply has none)
POST /api/new/title {path, title}        set a plan's title (its H1) once its draft is accepted; the folder keeps its name
GET  /api/new/repo-check?name=...        {path, exists, is_git, creatable, empty_scaffold, why}: does a typed repo path exist, or can it be created under the repos root
                                        ({questions: [{id, q, suggestions}]}; [] when the reply can't be read). With
                                        `answers` it is the one follow-up round: 0-3 questions, [] means go draft
GET  /api/new/repos                     git repos under PLANGRAPH_REPOS_ROOT (default ~/projects): [{name, path, last_commit_age}]
POST /api/new {path, goal, repo?, repo_host?, project?, kind?, notes?, answers?, planner?, title?, include_projects?, new_repo?}   (new_repo: `repo` is a
                                        folder name to create under the repos root with git init + a README commit; a clash is a 400)  start an intake job: draft the plan for the goal, then check and
                                        critique the draft, in a background thread ({plan, job}); a second POST for the same
                                        path while the job runs returns that job
GET  /api/new/{job}                    the job: {state: drafting|checking|critiquing|ready|failed, proposal?, error?, seconds}
POST /api/refresh-graph {path}          re-extract the Graphify code graph (AST only)
POST /api/verify {path, node}           run the node's acceptance checks; returns the verify report
POST /api/suggest {path, id, hint?}     local-model draft for splitting a node (never applied; the dialog's Apply is the owner's decision)
POST /api/suggest {path, id, person}    suggest a person for a free task on a shared plan (taking.suggest; 409 when refused)
GET  /api/together?path=...             the shared plan's board: people and their held tasks, free, waiting, outside work, sync state
                                        ({shared: false} for any other plan; assembly in together.py)
POST /api/take {path, id}               take a task on a shared plan (taking.take; 409 on NotFree or Offline)
POST /api/hand-back {path, id}          hand back a task you hold (taking.hand_back; 409 on NotFree or Offline)
POST /api/commands-seen {path, id}      mark the commands a held task runs as seen (taking.seen; 409 when refused)
GET  /api/getting-started?refresh=&quick=  the first-run checklist: [{id, title, ok, say, fix, action}], all_ok, dismissed (read-only, cached a few seconds)
GET  /api/needs                         (agent address gate) every plan's open owner items (decision | check | stopped | stalled | split | unready), oldest first
GET  /api/inbox?path=...&status=...     the plan's inbox (beside its journal, not in the plan): open items, or status=all
POST /api/inbox {path, text, note?, source?}              add an item
POST /api/inbox/{accept|decline|duplicate|snooze} {path, id, ...}   decide one (decline needs `reason`)
GET  /api/shot?path=...&file=x.png      a .png the plan's journal recorded (screenshots a worker or lead reported)
POST /api/task/run {path, node}        run a task for your agent / a researcher, read-only: {job}
GET  /api/task/run/{job}               {state: running|ready|failed, finding_path?, error?, seconds}
GET  /api/timeline?path=...&node=...    rounds of one task (built, looked, checked, lead, you), card comments
GET  /version                           the build id of the UI being served ({build}); the app compares it with its own
GET  /api/liveness?path=...             is the factory still checking? last heartbeat, age, last error, the one problem to show
GET  /api/floor                         the factory floor: one row per live plan - workers by stage, last heartbeat,
                                        recent landings, what waits on you. A read of existing records; never writes
GET  /api/envelope?path=...             the safety envelope for one plan, in one screen's data: what runs unattended, what always stops, the trust ledger and the live line state
GET /api/events?path=...               SSE: 'changed' when the plan's files change, a card moves, or the
                                        plan's code map starts/finishes a rebuild (events carry the map's
                                        rev and a rebuilding flag in `data.map`)
GET  /api/roles                         the roles a task can be built by (Settings > Who does what), each with its
                                        carrier profile and what that profile bills
PUT  /api/roles  {roles: [...]}          replace that list (roles.validate; the builder cannot be removed): 200 with the
                                        GET body, or 400 {error} and nothing written

Writes answer only the app's own pages (see `WriteGuard`): every POST/PUT/PATCH/DELETE must come from the
served origin (Origin, else Referer; the request's own Host or X-Forwarded-Host, so Tailscale Serve works),
must be Content-Type application/json, and when PLANGRAPH_HOST is not loopback must carry PLANGRAPH_TOKEN as
the X-Plangraph-Token header (the served index hands it to the web app in a SameSite=Strict cookie).
GET reads and the SSE stream stay open.
"""
from __future__ import annotations

# The clean-environment guard must run before the third-party imports below. `plangraph-serve`
# (this module's main) pulls fastapi -> pydantic -> pydantic_core in at module import time, so a
# leaked PYTHONPATH (a worker shell's, another virtualenv's) would kill the entry point on import,
# before main() could act. cli imports only the standard library at module level, so importing it
# this early is safe; the guard re-execs once onto a clean environment
# (PLANGRAPH_KEEP_PYTHONPATH opts out, the marker stops a second re-exec).
import sys

from . import cli as _cli


def _clean_env_reexec() -> None:
    """cli._clean_env_reexec, replaying this module's own name under `python -m`.

    cli._entry_argv only knows cli's own `-m` case — it tests `__name__ == "__main__"` in cli's
    globals — so under `python -m plangraph.api` it falls back to replaying sys.argv[0], this
    file's path, as a plain script, and the package's relative imports then fail ("attempted
    relative import with no known parent package", exit 1). Running the module by name is what -m
    means, so that one argv is built here; every other rule — the PLANGRAPH_KEEP_PYTHONPATH
    opt-out, the marker, the site-packages guard — stays cli's, and the console-script entry point
    (argv[0] is the script) is cli's case unchanged.
    """
    if __name__ != "__main__":
        _cli._clean_env_reexec()
        return
    replay = _cli._entry_argv
    module: str = getattr(__spec__, "name", None) or "plangraph.api"

    def _replay_argv() -> list[str]:
        return [sys.executable, "-m", module, *sys.argv[1:]]

    _cli._entry_argv = _replay_argv  # ty: ignore[invalid-assignment]
    try:
        _cli._clean_env_reexec()
    finally:
        _cli._entry_argv = replay


_clean_env_reexec()

import asyncio
import hmac
import json
import os
import re
import threading
import time
import uuid
from pathlib import Path
from urllib.parse import urlsplit

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import (FileResponse, HTMLResponse, JSONResponse, RedirectResponse, PlainTextResponse,
                               StreamingResponse)
from fastapi.staticfiles import StaticFiles

from . import see
from . import service as svc
from . import shared
from .ops import Conflict, OpError
from .registry import HermesMissing

app = FastAPI(title="plangraph", docs_url="/api/docs", openapi_url="/api/openapi.json")

# ---------------------------------------------------------------------------------------------- write guard --
# 2026: any page the owner's browser opened could POST /api/create, /api/apply an `accept:: run:` line and
# /api/verify it, i.e. run a command on this host. These rules close that; tests/test_api_auth.py replays it.
SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})
LOOPBACK = frozenset({"127.0.0.1", "localhost", "::1"})
TOKEN_HEADER = "x-plangraph-token"
TOKEN_COOKIE = "plangraph_token"
_DEFAULT_PORT = {"http": 80, "https": 443}


def token_required() -> bool:
    """Off loopback (anything but 127.0.0.1/localhost/::1) every write needs PLANGRAPH_TOKEN."""
    return os.environ.get("PLANGRAPH_HOST", "127.0.0.1").strip().lower() not in LOOPBACK


def _hostport(netloc: str, scheme: str) -> tuple[str, int] | None:
    """('host', port) of a Host-style authority, the port defaulted from the scheme; None if unparseable."""
    try:
        u = urlsplit("//" + netloc.strip())
        host, port = (u.hostname or "").lower(), u.port
    except ValueError:
        return None
    if not host:
        return None
    return host, port if port is not None else _DEFAULT_PORT.get(scheme, 80)


def _origin_of(value: str) -> tuple[str, int] | None:
    """('host', port) of an Origin or Referer value; None for 'null', file:, or anything without an http(s) host."""
    try:
        u = urlsplit(value.strip())
    except ValueError:
        return None
    if u.scheme not in _DEFAULT_PORT:
        return None
    return _hostport(u.netloc, u.scheme)


def _served(headers: dict[str, str], scope_scheme: str) -> set[tuple[str, int]]:
    """Where this request says it was served: its Host and, behind a proxy, X-Forwarded-Host (first hop).
    The scheme only fills in a default port; a proxy that terminates TLS (Tailscale Serve) sends http here."""
    scheme = (headers.get("x-forwarded-proto", "").split(",")[0].strip().lower() or scope_scheme)
    out = set()
    for raw in (headers.get("host", ""), headers.get("x-forwarded-host", "").split(",")[0]):
        hp = _hostport(raw, scheme) if raw.strip() else None
        if hp:
            out.add(hp)
    return out


def write_refusal(method: str, headers: dict[str, str], scope_scheme: str = "http") -> tuple[int, str] | None:
    """Why a request may not write, as (status, detail), or None when it may. `headers` keys are lower-case.

    Sec-Fetch-Site (a cross-site value is refused outright), then Origin, Referer as fallback. Neither present is a non-browser client (curl, a script): browsers always
    send Origin on a cross-origin POST, and a form post is stopped by the Content-Type rule anyway."""
    if method.upper() in SAFE_METHODS:
        return None
    # A browser says where a request came from even when it sends no Origin or Referer (a stripped Referer-Policy):
    # anything but same-origin / same-site-less `none` (typed URL, bookmark) is a page that is not ours.
    fetch_site = headers.get("sec-fetch-site", "").strip().lower()
    if fetch_site and fetch_site not in ("same-origin", "none"):
        return 403, "cross-site write refused: this API only answers its own pages (Sec-Fetch-Site)"
    claimed = headers.get("origin") or headers.get("referer")
    if claimed is not None:
        src = _origin_of(claimed)
        if src is None or src not in _served(headers, scope_scheme):
            return 403, "cross-origin write refused: this API only answers its own pages (origin check)"
    if token_required():
        want = os.environ.get("PLANGRAPH_TOKEN", "")
        if not want:
            return 403, "writes are off: PLANGRAPH_HOST is not loopback and PLANGRAPH_TOKEN is not set"
        if not hmac.compare_digest(headers.get(TOKEN_HEADER, "").encode(), want.encode()):
            return 403, "missing or wrong X-Plangraph-Token"
    ctype = headers.get("content-type", "").split(";")[0].strip().lower()
    if ctype != "application/json":
        return 415, "writes must be Content-Type: application/json"
    return None


class WriteGuard:
    """Pure ASGI (no response buffering, so the SSE stream is untouched); applies write_refusal to every request."""

    def __init__(self, inner):
        self.inner = inner

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http" and scope["method"] not in SAFE_METHODS:
            headers = {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in scope.get("headers") or []}
            why = write_refusal(scope["method"], headers, scope.get("scheme", "http"))
            if why:
                return await JSONResponse({"detail": why[1]}, status_code=why[0])(scope, receive, send)
        return await self.inner(scope, receive, send)


app.add_middleware(WriteGuard)


def _index(f: Path, req: Request) -> FileResponse:
    """The web app's page. Off loopback it carries the token in a same-site cookie (readable by the app, which
    sends it back as X-Plangraph-Token; a cross-site form carries the cookie but cannot set the header)."""
    r = FileResponse(f, headers={"Cache-Control": "no-cache"})
    tok = os.environ.get("PLANGRAPH_TOKEN", "")
    if token_required() and tok:
        https = (req.headers.get("x-forwarded-proto", "").split(",")[0].strip() or req.url.scheme) == "https"
        r.set_cookie(TOKEN_COOKIE, tok, path="/", samesite="strict", httponly=False, secure=https)
    return r


def find_web() -> Path | None:
    """The built UI: the copy shipped inside the package first, then the source tree's web/dist."""
    here = Path(__file__).resolve().parent
    for d in (here / "web_dist", here.parent / "web" / "dist"):
        if (d / "index.html").is_file() and (d / "assets").is_dir():
            return d
    return None


WEB = find_web()


def _err(e: Exception) -> HTTPException:
    if isinstance(e, HermesMissing):
        return HTTPException(503, str(e))
    if isinstance(e, Conflict):
        return HTTPException(409, str(e))
    if isinstance(e, (OpError, ValueError, KeyError, FileExistsError)):
        return HTTPException(400, str(e))
    if isinstance(e, FileNotFoundError):
        return HTTPException(404, str(e))
    return HTTPException(500, f"{type(e).__name__}: {e}")


def _run(fn, *a, **kw):
    try:
        return fn(*a, **kw)
    except HTTPException:
        raise
    except Exception as e:  # noqa: BLE001
        raise _err(e) from e


def _shared_plan(path: str) -> bool:
    """True when `path` names a shared plan, so a write to it can wait on `shared.locked`."""
    try:
        return shared.entry(svc._safe_rel(path)) is not None
    except Exception:  # noqa: BLE001 - an unusable path or damaged shared.json is refused by the write itself
        return False


async def _write_off_loop_if_shared(path: str, fn, *a, **kw):
    """Run a write off the event loop when it is for a shared plan, else on it as before.

    A write to a shared plan takes the plan lock and pulls and pushes, so it can wait a whole
    `shared.TIMEOUT` while a background refresh pull holds the lock or the remote hangs. A worker
    thread keeps the event loop answering requests, SSE and shutdown meanwhile. Unshared writes
    stay on the event loop, serialised as they always were.
    """
    if _shared_plan(path):
        return await asyncio.to_thread(fn, *a, **kw)
    return fn(*a, **kw)


@app.get("/api/version")
def api_version():
    """The plangraph release this server runs (pyproject.toml is the one source) and the UI build id.

    With `updates.check` on, `latest` too: the newest stable release newer than this one, read from
    update.latest()'s 24 h cache. Absent when the check is off, GitHub is unreachable or malformed,
    or this install is already current - the home screen's quiet notice answers only to `latest`
    being there."""
    from . import __version__
    out = {"version": __version__, "build": web_version()}
    from . import settings, update
    if settings.get("updates.check"):
        latest = update.latest()
        if update.is_newer(latest, __version__):
            out["latest"] = latest
    return JSONResponse(out, headers={"Cache-Control": "no-cache"})


@app.get("/api/plans")
def plans():
    return _run(svc.list_plans)


@app.get("/api/plan")
def plan(path: str):
    return _run(svc.view, path, shared=True)


@app.get("/api/node")
def node(path: str, id: str):
    return _run(svc.node_detail, path, id)


@app.get("/api/brief", response_class=PlainTextResponse)
def brief(path: str, id: str):
    return _run(svc.brief, path, id)


@app.get("/api/spec", response_class=PlainTextResponse)
def spec(path: str):
    return _run(svc.export_spec, path)


def _body(b, *keys: str) -> dict:
    """The JSON body as a dict with the named keys present; a plain 400 instead of a 500 when not."""
    if not isinstance(b, dict):
        raise HTTPException(400, "the request body must be a JSON object")
    missing = [k for k in keys if b.get(k) in (None, "")]
    if missing:
        raise HTTPException(400, "missing " + ", ".join(missing))
    return b


@app.post("/api/apply")
async def apply(req: Request):
    """Edit ops. A dry run previews (and says in `gates` whether a real apply would be held). A real apply goes
    through the proposal gate: when it fires nothing is written and the stored proposal comes back with 202."""
    body = _body(await req.json(), "path")
    path, ops, base = body["path"], body.get("ops") or [], body.get("base")
    if body.get("dry_run"):
        def dry():
            res = _run(svc.apply, path, ops, base, True, "web")
            gates = _run(svc.needs_proposal, path, ops, str(body.get("source") or ""), "web")
            return {**res, "gates": gates}
        return await _write_off_loop_if_shared(path, dry)
    r = await _write_off_loop_if_shared(
        path, _run, svc.apply_or_propose, path, ops, base, "web",
        str(body.get("source") or ""), str(body.get("reason") or ""))
    if r["applied"]:
        return r["result"]
    pid = r["proposal"]["id"]
    return JSONResponse({"applied": False, "proposal_id": pid, "proposal": r["proposal"], "gates": r["gates"],
                         "message": f"Held as proposal {pid}, nothing was written: " + "; ".join(r["gates"])},
                        status_code=202)


@app.post("/api/canvas")
async def canvas(req: Request):
    body = await req.json()
    return _run(svc.export_canvas, body["path"])


# ------------------------------------------------------------------ map rebuilds --
# The plan files and the cards don't move when the code map rebuilds, so /api/events would never
# tell the page a rebuild started or finished. The stamp below therefore also carries the map's
# rev (overlays.graph_rev's sidecar) and a rebuilding flag. The flag is in-process: the web
# button's refresh runs in this process (tracked below), and the factory's landing refresh runs
# on dispatch's background thread (ticked from this process too). A rebuild started elsewhere
# (a CLI tick on another machine) is not flagged — its end still shows, when the new sidecar
# lands and the rev half of the stamp moves.
_MAP_REBUILDING: set[str] = set()           # realpath keys of repos whose map is rebuilding in this process
_MAP_REBUILD_LOCK = threading.Lock()


def _map_repo_key(path: str) -> str | None:
    """The key the map's rebuild is tracked under (the realpath of the plan's repo — the same key
    dispatch uses for its one-refresh-per-repo guard), or None when the plan has no local repo."""
    try:
        plan = svc.load_plan(svc.VAULT, svc._safe_rel(path))
        repo = svc._repo(plan)
    except Exception:  # noqa: BLE001
        return None
    if not repo:
        return None
    key = os.path.realpath(os.path.expanduser(repo))
    return key if os.path.isdir(key) else None


@app.post("/api/refresh-graph")
async def refresh_graph(req: Request):
    body = await req.json()
    key = _map_repo_key(str(body.get("path") or ""))
    if key:
        with _MAP_REBUILD_LOCK:
            _MAP_REBUILDING.add(key)
    try:
        return await asyncio.to_thread(_run, svc.refresh_code_graph, body["path"])
    finally:
        if key:
            with _MAP_REBUILD_LOCK:
                _MAP_REBUILDING.discard(key)


@app.post("/api/suggest")
async def suggest(req: Request):
    """A person for a free task on a shared plan (`person` in the body, through `taking.suggest`), or a
    local-model draft for splitting a node (`hint`, never applied: the dialog's Apply is the owner's decision)."""
    body = _body(await req.json(), "path", "id")
    if "person" in body:
        from . import taking
        return await _write_off_loop_if_shared(
            body["path"], _taking_call, taking.suggest, body["path"], str(body["id"]),
            str(body.get("person") or ""))
    from .suggest import suggest_split
    # The web dialog IS the review (editable rows, live preview, owner presses Apply), so no proposal is stored
    # here; the CLI and MCP suggest keep their draft as a proposal instead.
    return await asyncio.to_thread(_run, suggest_split, body["path"], body["id"], body.get("hint", ""))


@app.post("/api/create")
async def create(req: Request):
    b = await req.json()
    return _run(svc.create_plan, b["path"], b["title"], b.get("goal", ""), b.get("repo", ""), b.get("project", ""))


# ------------------------------------------------------------------------------------------------- intake --
# A goal paragraph becomes a plan (Phase 3b). POST /api/new validates the request, records the job
# and answers; the pipeline (intake.draft_plan, then intake.review_draft) runs in a background
# thread so the web can poll the job instead of blocking on the model. Jobs live in a module dict
# guarded by a lock, the way agent._RUNS does it; finished jobs stay, so a late poll still sees
# the result (the web polls every few seconds and may miss the exact moment of completion).
_JOBS: dict[str, dict] = {}   # job id -> {path, goal, repo, repo_host, project, started, state, proposal, error, seconds}
_JOBS_LOCK = threading.Lock()
_JOB_DONE = ("ready", "failed")


def _job_update(jid: str, **fields) -> None:
    with _JOBS_LOCK:
        j = _JOBS.get(jid)
        if j is not None:
            j.update(fields)


def _job_finish(jid: str, state: str, error: str, proposal: dict | None) -> None:
    with _JOBS_LOCK:
        j = _JOBS.get(jid)
        if j is None:
            return
        j.update(state=state, error=error or None, proposal=proposal,
                 seconds=round(time.time() - j["started"], 1))


def _intake_thread(jid: str) -> None:
    """One job's pipeline: draft the plan for the goal, then check and critique the stored draft.
    The draft runs with critic=False - its internal gate checks and repairs but skips the critic,
    so the job's gate pass below is the only critic run (one critic proposal, not two identical
    ones)."""
    from . import intake
    with _JOBS_LOCK:
        j = _JOBS.get(jid)
        if j is None:
            return
        rel, goal, repo, repo_host, project = j["path"], j["goal"], j["repo"], j["repo_host"], j["project"]
        kind, notes, answers, planner, title = j["kind"], j["notes"], j["answers"], j["planner"], j["title"]
        context_exclude = j.get("context_exclude") or []
        include_projects, new_repo = bool(j.get("include_projects")), bool(j.get("new_repo"))
    try:
        d = intake.draft_plan(rel, goal, None, repo=repo, repo_host=repo_host, project=project, critic=False,
                              kind=kind, notes=notes, answers=answers, profile=planner, title=title,
                              context_exclude=context_exclude, include_projects=include_projects, new_repo=new_repo)
    except Exception as e:  # noqa: BLE001
        _job_finish(jid, "failed", str(e) if isinstance(e, intake.RepoError) else f"{type(e).__name__}: {e}", None)
        return
    proposal = d.get("proposal")
    pid = (proposal or {}).get("id") or ""
    if not pid:
        _job_finish(jid, "failed", intake.NO_HERMES_DRAFT if d.get("hermes_missing") else d.get("error") or "the draft produced no proposal", proposal)
        return
    _job_update(jid, state="checking")
    try:
        gate = intake.review_draft(rel, pid)
    except Exception as e:  # noqa: BLE001
        _job_finish(jid, "failed", f"{type(e).__name__}: {e}", proposal)
        return
    final = gate.get("proposal") or proposal
    if gate.get("ok") and final:
        _job_finish(jid, "ready", "", final)
    else:
        _job_finish(jid, "failed", gate.get("error") or "the check did not pass", final)


@app.post("/api/new")
async def new_plan(req: Request):
    """Start an intake job for the goal and answer with {plan, job}. A second POST for the same
    path while the job runs returns that job (not a second draft); a path outside the vault is
    refused with 400 before any thread starts."""
    from . import intake
    body = _body(await req.json(), "path", "goal")
    rel = _run(svc._safe_rel, str(body["path"]))
    kind = _run(intake._norm_kind, str(body.get("kind") or ""))      # optional: a repo means software, none means project
    notes = _str_list(body.get("notes"), "notes")
    context_exclude = _str_list(body.get("context_exclude"), "context_exclude")
    _run(intake.read_notes, intake.context_sources.drop_excluded(notes, context_exclude))            # a note outside the vault is a 400 before any thread starts
    answers = intake.clean_answers(body.get("answers"))
    planner = _planner_arg(body)
    new_repo = bool(body.get("new_repo"))
    if new_repo:      # a clashing or badly named folder is a 400 the form can show, before any thread starts
        try:
            intake.new_repo_path(str(body.get("repo") or ""))
            st = intake.repo_state(str(body.get("repo") or ""))
        except intake.RepoError as e:
            raise HTTPException(400, str(e)) from None
        if st["exists"] and not st["empty_scaffold"]:
            raise HTTPException(400, f"{st['path']} already exists. Pick another name, or choose it as an existing repo")
    with _JOBS_LOCK:
        for j in _JOBS.values():
            if j["path"] == rel and j["state"] not in _JOB_DONE:
                return {"plan": rel, "job": j["id"]}
        jid = uuid.uuid4().hex[:12]
        _JOBS[jid] = {"id": jid, "path": rel, "goal": str(body["goal"]),
                      "repo": str(body.get("repo") or ""), "repo_host": str(body.get("repo_host") or ""),
                      "project": str(body.get("project") or ""), "kind": kind, "notes": notes, "answers": answers, "planner": planner,
                      "context_exclude": context_exclude, "title": str(body.get("title") or "").strip()[:80],
                      "include_projects": bool(body.get("include_projects")), "new_repo": new_repo,
                      "started": time.time(), "state": "drafting", "proposal": None, "error": None,
                      "seconds": None}
    threading.Thread(target=_intake_thread, args=(jid,), daemon=True).start()
    return {"plan": rel, "job": jid}


def _planner_arg(body: dict) -> str:
    """The form's planner picker: '' (the default, resolved at run time) or one of intake.INTAKE_PROFILES that
    exists in Hermes; else a 400."""
    from . import intake
    who = str(body.get("planner") or "").strip()
    bad = intake_bad_profile(who)
    if bad:
        raise HTTPException(400, bad)
    if who and not intake._exists(who) and intake.available_profiles():
        raise HTTPException(400, f"there is no Hermes profile '{who}'. Pick one of: {', '.join(intake.available_profiles())}")
    return who


def intake_bad_profile(who: str) -> str:
    from . import intake
    return intake._bad_profile(who)


def _str_list(v, what: str) -> list[str]:
    if v in (None, ""):
        return []
    if not isinstance(v, list) or not all(isinstance(x, str) for x in v):
        raise HTTPException(400, f"{what} must be a list of strings")
    return [x for x in (x.strip() for x in v) if x]


@app.post("/api/new/questions")
async def new_questions(req: Request):
    """3-5 questions (each with suggested answers) about a rough goal: one planner call, slow-ish (a few seconds
    to a minute), so it runs off the event loop. A reply that cannot be read is an empty list, never an error."""
    from . import intake
    body = _body(await req.json(), "goal")
    kind = _run(intake._norm_kind, str(body.get("kind") or ""))
    notes = _str_list(body.get("notes"), "notes")
    answers = intake.clean_answers(body.get("answers"))
    planner = _planner_arg(body)
    context_exclude = _str_list(body.get("context_exclude"), "context_exclude")
    got = await asyncio.to_thread(_run, intake.questions_with_context, str(body["goal"]), kind,
                                  str(body.get("repo") or ""), notes, None, planner, answers, context_exclude,
                                  bool(body.get("include_projects")))
    return {"questions": got["questions"], "context": got["context"], "title": got.get("title") or ""}


@app.post("/api/new/title")
async def new_title(req: Request):
    """Set a new plan's title (its H1) after the owner edited the name on the review step. The folder keeps its name."""
    from . import intake
    b = _body(await req.json(), "path", "title")
    return _run(intake.set_plan_title, b["path"], str(b["title"]))


@app.get("/api/new/repo-check")
def new_repo_check(name: str = ""):
    """What the form needs about a typed repo path: {path, exists, is_git, creatable, empty_scaffold, why}. A name that
    does not exist and sits under the repos root is `creatable` (the form offers to create it)."""
    from . import intake
    return _run(intake.repo_state, name)


@app.get("/api/new/profiles")
def new_profiles():
    """The planner picker's choices: only profiles that exist in Hermes, and the one used when none is picked."""
    from . import intake
    return {"profiles": intake.available_profiles(), "default": intake.default_profile()}


@app.get("/api/new/repos")
def new_repos():
    """Git repos directly under the repos root (env PLANGRAPH_REPOS_ROOT, default ~/projects), newest commit first."""
    from . import intake
    return [{"name": r["name"], "path": r["path"], "last_commit_age": r["last_commit_age"]} for r in _run(intake.list_repos)]


@app.get("/api/new/{job}")
def new_job(job: str):
    """One intake job: its state (drafting | checking | critiquing | ready | failed), the proposal
    once it is set (kept on a failure too, so the owner can see the held draft), the error when it
    failed, and the seconds so far (live while running, fixed once finished)."""
    with _JOBS_LOCK:
        j = _JOBS.get(job)
        if j is None:
            raise HTTPException(404, f"no intake job {job!r}")
        out = {"state": j["state"], "proposal": j["proposal"], "error": j["error"],
               "seconds": j["seconds"] or round(time.time() - j["started"], 1)}
    return out


# ------------------------------------------------------------------------------------------------ refine --
# Refining a held intake draft with the owner's words takes a planner call or two (30-120 s): like intake it runs as
# a job the web polls, so no HTTP request waits that long.
_REFINES: dict[str, dict] = {}   # job id -> {job, path, pid, feedback, started, state, proposal, error, seconds}
_REFINE_DONE = ("ready", "failed")


def _refine_update(jid: str, **fields) -> None:
    with _JOBS_LOCK:
        j = _REFINES.get(jid)
        if j is not None:
            j.update(fields)


def _refine_thread(jid: str) -> None:
    from . import proposals
    with _JOBS_LOCK:
        j = _REFINES.get(jid)
        if j is None:
            return
        rel, pid, feedback = j["path"], j["pid"], j["feedback"]
    try:
        new = proposals.refine(rel, pid, feedback, on_state=lambda st: _refine_update(jid, state=st))
    except Exception as e:  # noqa: BLE001 - ProposalError is plain words; anything else is named
        msg = str(e) if isinstance(e, (proposals.ProposalError, KeyError, ValueError)) else f"{type(e).__name__}: {e}"
        _refine_update(jid, state="failed", error=msg.strip("'\""), seconds=round(time.time() - j["started"], 1))
        return
    _refine_update(jid, state="ready", proposal=new, seconds=round(time.time() - j["started"], 1))


@app.post("/api/proposal/refine")
async def proposal_refine(req: Request):
    """Start a refine job for an open intake draft: {job}. Takes {path, id (or proposal), feedback}. A second POST
    for the same draft while a job runs returns that job. A decided or unknown proposal is refused before any thread."""
    from . import proposals
    b = await req.json()
    if isinstance(b, dict) and not b.get("id") and b.get("proposal"):
        pr = b["proposal"]                   # the proposal's id, or the proposal object itself
        b["id"] = pr.get("id") if isinstance(pr, dict) else pr
    b = _body(b, "path", "id", "feedback")
    rel = _run(svc._safe_rel, str(b["path"]))
    pid, feedback = str(b["id"]), str(b["feedback"]).strip()
    p = _prun(proposals.get, rel, pid)
    if p["status"] != "open":
        raise HTTPException(400, f"{pid} is already {p['status']}; only an open draft can be refined")
    with _JOBS_LOCK:
        for j in _REFINES.values():
            if j["path"] == rel and j["pid"] == pid and j["state"] not in _REFINE_DONE:
                return {"job": j["job"]}
        jid = uuid.uuid4().hex[:12]
        _REFINES[jid] = {"job": jid, "path": rel, "pid": pid, "feedback": feedback, "started": time.time(),
                         "state": "refining", "proposal": None, "error": None, "seconds": None}
    threading.Thread(target=_refine_thread, args=(jid,), daemon=True).start()
    return {"job": jid}


@app.get("/api/proposal/refine/{job}")
def proposal_refine_job(job: str):
    """One refine job: state (refining | checking | ready | failed), the new proposal when ready, the error when it failed
    (the old draft is then still open), and the seconds so far."""
    with _JOBS_LOCK:
        j = _REFINES.get(job)
        if j is None:
            raise HTTPException(404, f"no refine job {job!r}")
        return {"state": j["state"], "proposal": j["proposal"], "error": j["error"],
                "seconds": j["seconds"] or round(time.time() - j["started"], 1)}


@app.get("/api/events")
async def events(path: str, request: Request):
    """The stream the view subscribes to: a 'changed' event when any of the plan's files change on
    disk — the plan itself or a note it links to edited elsewhere, a Kanban card it points to
    changing state, or the plan's code map starting a rebuild and finishing one. The events carry
    the map's rev and a rebuilding flag in `data.map` so the page can show 'Rebuilding the code
    map…' and reload its view when the rebuild ends."""
    rel = _run(svc._safe_rel, path)

    def map_state() -> dict | None:
        # The map's rev (what the cached graph was built from) and whether a rebuild is in flight
        # in this process — the button's refresh (tracked in _MAP_REBUILDING), or the factory's
        # landing refresh on dispatch's background thread. None when the plan has no repo: the
        # stamp's map half is then constant, so the stream stays quiet about the map.
        try:
            from . import dispatch as dp
            from . import overlays as ov
            plan = svc.load_plan(svc.VAULT, rel)
            repo = svc._repo(plan)
            if not repo:
                return None
            key = os.path.realpath(os.path.expanduser(repo))
            if not os.path.isdir(key):
                return None
            t = dp._MAP_REFRESH_THREADS.get(key)
            with _MAP_REBUILD_LOCK:
                refreshing = key in _MAP_REBUILDING
            gr = ov.graph_rev(repo, ov.plan_base_ref(plan.meta), host=ov.repo_host(plan.meta))
            return {"rev": (gr or {}).get("rev"), "refreshing": refreshing or (t is not None and t.is_alive())}
        except Exception:  # noqa: BLE001
            return None

    def stamp() -> tuple:
        # plan files on disk plus the state of any Kanban cards it points at, so worker progress
        # shows live — plus the map's rev and rebuilding flag, so a map rebuild (button or landing)
        # reaches the page. A plan with no cards falls back to the file hashes and the map state.
        try:
            v = svc.view(rel, overlays=False)
            cards = [n["card"] for n in v["nodes"] if n.get("card")]
            from . import overlays as ov
            k = ov.kanban_lookup(cards) if cards else {}
            ks = tuple(sorted((c, x.get("status")) for c, x in k.items() if c != "_errors"))
            m = map_state()
            return tuple(sorted(v["base"].items())) + ks + (("map_rev", m["rev"] if m else None),
                                                            ("map_refreshing", bool(m and m["refreshing"])))
        except Exception:  # noqa: BLE001
            return ()

    async def gen():
        last = await asyncio.to_thread(stamp)
        yield "event: hello\ndata: " + json.dumps({"map": await asyncio.to_thread(map_state)}) + "\n\n"
        ticks = 0
        while True:
            if await request.is_disconnected():
                return
            await asyncio.sleep(1.5)
            ticks += 1
            cur = await asyncio.to_thread(stamp)
            if cur != last:
                last = cur
                yield "event: changed\ndata: " + json.dumps({"map": await asyncio.to_thread(map_state)}) + "\n\n"
            elif ticks % 10 == 0:
                yield ": keepalive\n\n"

    return StreamingResponse(gen(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@app.get("/api/journal")
def journal_entries(path: str, limit: int = 40):
    from . import journal
    rel = _run(svc._safe_rel, path)
    return [journal.with_who(e) for e in journal.read_entries(rel)[-max(1, min(limit, 500)):][::-1]]


@app.get("/api/inbox")
def inbox_list(path: str, status: str = ""):
    """The plan's inbox (stored beside its journal): open items by default, `status=all` for everything."""
    from . import inbox
    rel = _run(svc._safe_rel, path)
    return {"items": _run(inbox.list_items, rel, status or None), "counts": inbox.counts(rel)}


@app.post("/api/inbox")
async def inbox_add(req: Request):
    from . import inbox
    b = await req.json()
    rel = _run(svc._safe_rel, b["path"])
    return _run(inbox.add, rel, b.get("text", ""), b.get("note", ""), b.get("source", ""), "web")


@app.post("/api/inbox/{action}")
async def inbox_act(action: str, req: Request):
    """action: accept {id, node?, note?} | decline {id, reason} | duplicate {id, of} | snooze {id, until|days}."""
    from . import inbox
    b = await req.json()
    rel = _run(svc._safe_rel, b["path"])
    item = b["id"]
    if action == "accept":
        return _run(inbox.accept, rel, item, b.get("node", ""), b.get("note", ""), "web")
    if action == "decline":
        return _run(inbox.decline, rel, item, b.get("reason", ""), "web")
    if action == "duplicate":
        return _run(inbox.duplicate, rel, item, b.get("of", ""), "web")
    if action == "snooze":
        return _run(inbox.snooze, rel, item, b.get("until"), b.get("days"), "web")
    raise HTTPException(404, f"no inbox action {action!r}")


# ------------------------------------------------------------------------------------------------ proposals --
def _prun(fn, *a, **kw):
    """_run for the proposal routes: a missing proposal is a 404; a stale one is a 409 whose body says whether the
    planner can be asked again ({detail, can_redraft}); any other refusal (ProposalError) is a plain 400."""
    from .proposals import StaleProposal
    try:
        return fn(*a, **kw)
    except StaleProposal as e:
        return JSONResponse({"detail": str(e), "can_redraft": e.can_redraft}, status_code=409)
    except KeyError as e:
        raise HTTPException(404, str(e.args[0]) if e.args else "not found") from e
    except HTTPException:
        raise
    except Exception as e:  # noqa: BLE001
        raise _err(e) from e


@app.get("/api/proposals")
def proposals_list(path: str, status: str = ""):
    """The plan's proposals, oldest first: open ones by default, `status=all` (or accepted | dropped) for more."""
    return _prun(svc.proposals_list, path, status or None)


@app.get("/api/proposal")
def proposal_get(path: str, id: str):
    """One proposal and a fresh preview (diff and impact against the plan as it is now, stale, can_accept)."""
    return _prun(svc.proposal_preview, path, id)


@app.post("/api/proposal/accept")
async def proposal_accept(req: Request):
    b = _body(await req.json(), "path", "id")
    return await _write_off_loop_if_shared(
        b["path"], _prun, svc.proposal_accept, b["path"], b["id"], "web",
        bool(b.get("override")), str(b.get("note") or ""))


@app.post("/api/proposal/drop")
async def proposal_drop(req: Request):
    b = _body(await req.json(), "path", "id")
    # Off the loop for a shared plan too: an accept hanging on a pull holds the proposal store's lock.
    return await _write_off_loop_if_shared(
        b["path"], _prun, svc.proposal_drop, b["path"], b["id"], b.get("reason") or "", "web")


@app.post("/api/proposal/redraft")
async def proposal_redraft(req: Request):
    from . import proposals
    b = _body(await req.json(), "path", "id")
    return await asyncio.to_thread(_prun, proposals.redraft, b["path"], b["id"])


@app.get("/api/needs")
def needs(req: Request):
    from . import needs as _needs
    _agent_gate(req)       # it lists every plan in the vault: same address rule as the agent chat
    return _run(_needs.needs)


@app.get("/api/shot")
def shot(path: str, file: str):
    """Serve one screenshot. Only .png files the plan's journal has recorded, nothing else on disk."""
    from . import shots
    rel = _run(svc._safe_rel, path)
    real = shots.servable(rel, file)
    if not real:
        raise HTTPException(404, "no such screenshot for this plan")
    return FileResponse(real, media_type="image/png", headers={"Cache-Control": "private, max-age=300"})

@app.get("/api/timeline")
def timeline(path: str, node: str):
    """Rounds of one task, oldest first: what was built, looked at, checked, what the lead said, what you did."""
    from . import timeline as tl
    return _run(tl.timeline, path, node)


@app.get("/api/kanban")
def kanban_info():
    from . import overlays as ov
    profiles = ["default"] + sorted(p.name for p in (ov.HERMES / "profiles").iterdir() if p.is_dir()) \
        if (ov.HERMES / "profiles").is_dir() else ["default"]
    from . import registry
    ok = registry.hermes_available()
    return {"boards": [b for b, _ in ov.kanban_dbs()], "assignees": profiles,
            "models": {p: _profile_models(p) for p in profiles},
            "hermes": ok, "hermes_note": "" if ok else registry.MISSING_MESSAGE}


def _profile_models(profile: str) -> list[dict]:
    """Models a worker on this profile can actually run: its own default, plus any extra the operator lists in
    PLANGRAPH_WORKER_MODELS for it. Pinning a model whose provider the profile lacks crashes the worker at start."""
    from . import overlays as ov
    cfg = (ov.HERMES / "config.yaml") if profile == "default" else (ov.HERMES / "profiles" / profile / "config.yaml")
    model = ""
    try:
        import re
        m = re.search(r"^model:\s*\n(?:[ \t]+.*\n)*?[ \t]+default:\s*['\"]?([^'\"\n]+)", cfg.read_text(), re.M)
        model = m.group(1).strip() if m else ""
    except OSError:
        pass
    out = [{"id": "", "provider": "", "label": f"Profile default ({model})" if model else "Profile default"}]
    try:  # every pair the profile can run, from the same registry dispatch's preflight enforces
        from . import registry
        for m in registry.models_for(profile):
            if m["model"] and m["model"] != model:
                out.append({"id": m["model"], "provider": m["provider"], "label": f"{m['model']} ({m['provider'] or 'any'})"})
    except Exception:  # noqa: BLE001
        pass
    extra = json.loads(os.environ.get("PLANGRAPH_WORKER_MODELS", "{}") or "{}")
    return out + list(extra.get(profile, []))


@app.post("/api/dispatch")
async def dispatch_cards(req: Request):
    from .dispatch import dispatch
    b = await req.json()
    return await asyncio.to_thread(_run, dispatch, b["path"], b["board"], b.get("assignee") or "builder", None,
                                   b.get("nodes") or None, bool(b.get("dry_run", True)), bool(b.get("hold", True)),
                                   "", b.get("model") or "", b.get("provider") or "", "", b.get("skills") or None)


@app.get("/api/activity")
def activity(path: str):
    """What each worker on this plan is doing right now (read-only trace from its Hermes session)."""
    from . import overlays as ov
    v = _run(svc.view, path, False)
    cards = {n["card"]: n["id"] for n in v["nodes"] if n.get("card")}
    live = ov.kanban_lookup(list(cards))
    want = [c for c, k in live.items() if c != "_errors" and k.get("status") in ("running", "review", "done", "blocked")]
    acts = ov.worker_activity(want)
    return {cards[c]: {**a, "card": c, "status": live[c]["status"]} for c, a in acts.items() if c in cards}


@app.get("/api/changes")
def node_changes(path: str, id: str):
    return _run(svc.changes, path, id)


@app.post("/api/accept")
async def accept_node(req: Request):
    b = await req.json()
    return await asyncio.to_thread(_run, svc.accept, b["path"], b["id"])


@app.post("/api/verify")
async def verify_node(req: Request):
    b = await req.json()
    return await asyncio.to_thread(_run, svc.verify, b["path"], b.get("node") or b.get("id"))


@app.get("/api/digest")
def digest(path: str, since: float | None = None):
    from . import factory
    return _run(factory.digest, path, since)


@app.post("/api/undo")
async def undo(req: Request):
    from . import factory
    b = await req.json()
    return await asyncio.to_thread(_run, factory.undo, b["path"], b.get("node") or b.get("id"))


@app.get("/api/liveness")
def liveness(path: str):
    """Is the factory still checking this plan? The last heartbeat, how long ago, the last error and the one
    problem to show (what happened, whether it waits on you, the one thing to press)."""
    from . import needs
    return _run(lambda: needs.liveness(svc._safe_rel(path)))


# ------------------------------------------------------------------------------------------------ floor feed --
# The factory floor: one read of what the factory already records. One row per live plan: its workers
# (board cards) grouped by stage, the last factory heartbeat left for the plan, the work that recently
# landed (journal digest) and what waits on the owner. Every line comes from records that exist -
# journal, board cards, the plan - and nothing here writes to disk: the floor stays correct when it is
# not looked at.

FLOOR_COLUMNS = ("queued", "building", "checking", "review", "stopped")

# The factory's per-node stage (`pipeline.stage` in the plan view) onto the floor's columns.
_PIPELINE_COLUMN = {
    "queued": "queued",
    "building": "building", "rework": "building",
    "verifying": "checking",
    "reviewing": "review",
    "stopped": "stopped",
}
# A card's raw board status, when the node has no pipeline stage (a plan the factory does not run:
# autonomy off, or never started).
_CARD_COLUMN = {
    "todo": "queued", "ready": "queued", "scheduled": "queued", "triage": "queued",
    "running": "building",
    "review": "review",
    "blocked": "stopped",
}
_LANDED_CAP = 5


def _floor_column(node: dict, card: dict) -> str | None:
    """The floor column of one card; None when the work is landed and no longer a worker on the floor.

    The factory's own stage wins when the node carries one; the raw board status stands in otherwise."""
    stage = (node.get("pipeline") or {}).get("stage") or ""
    col = _PIPELINE_COLUMN.get(stage)
    if col:
        return col
    if stage == "landed" or node["status"] in ("done", "dropped"):
        return None
    st = card.get("status")
    if st in ("done", "archived"):
        return "review"              # the worker finished: the owner's turn to accept
    return _CARD_COLUMN.get(st or "", "building")


def _landed_digest(nodes: list[dict], rel: str) -> list[dict]:
    """What recently landed on the plan, straight from its journal: the factory's landed/accepted items
    (newest first, capped). Nothing re-derived, nothing written."""
    from . import journal
    titles = {n["id"]: n["title"] for n in nodes}
    undone: set = set()
    out: list[dict] = []
    for e in journal.read_entries(rel):
        k = journal.kind_of(e)
        if k == "factory.undone":
            undone.add((e.get("node"), e.get("commit")))
        elif k == "factory.landed" or (k == "owner.action" and e.get("action") == "accept"):
            nid = e.get("node")
            out.append({"node": nid, "title": titles.get(nid) or nid or "", "commit": e.get("commit"),
                        "by": "factory" if k == "factory.landed" else "you", "at": e.get("time"),
                        "who": journal.who_label(e.get("actor")),
                        "undone": (nid, e.get("commit")) in undone, "_ts": float(e.get("ts") or 0)})
    out.sort(key=lambda i: i.pop("_ts"), reverse=True)
    return out[:_LANDED_CAP]


def floor_feed(now: float | None = None) -> dict:
    """One row per live plan: workers grouped by stage, the last heartbeat the factory left for the plan,
    what recently landed and what waits on the owner. A read of what the factory already records -
    journal, board cards, heartbeats - no new state, no per-plan setup, nothing written to disk.

    A plan is live while any leaf is not done/dropped; a live plan with no workers on any board still
    gets its row (empty stages), so the floor says "quiet", not "gone"."""
    from . import needs, overlays as ov
    now = time.time() if now is None else float(now)
    waiting: dict[str, list[dict]] = {}
    for it in needs.needs():
        waiting.setdefault(it.get("plan") or "", []).append(
            {"kind": it.get("kind"), "title": it.get("title"), "reason": it.get("reason"), "url": it.get("url")})
    rows = []
    for p in svc.list_plans():
        leaves, done = p.get("leaves"), p.get("done")
        if p.get("error") or not leaves or done >= leaves:
            continue                   # unreadable, or nothing left to do: not live
        rel = p["path"]
        v = svc.view(rel, shared=True)   # read only: skip the deep copy of a big cached view
        kan = ov.kanban_lookup([n["card"] for n in v["nodes"] if n.get("card")])
        stages = {c: [] for c in FLOOR_COLUMNS}
        for n in v["nodes"]:
            card = n.get("card")
            k = kan.get(card) if card else None
            if not card or n.get("children") or not k:
                continue               # no card, or a card on no board: not a worker on the floor
            col = _floor_column(n, k)
            if col is None:
                continue               # landed
            stages[col].append({"card": card, "node": n["id"], "title": n["title"], "status": k.get("status"),
                                "assignee": k.get("assignee") or "", "board": k.get("board")})
        hb = needs.last_heartbeat(rel)
        rows.append({
            "path": rel, "title": v["title"],
            "stages": stages, "workers": sum(len(w) for w in stages.values()),
            "heartbeat": ({"ts": float(hb["ts"]), "age_s": round(max(0.0, now - float(hb["ts"])), 1)}
                          if hb and hb.get("ts") else None),
            "landed": _landed_digest(v["nodes"], rel),
            "needs_you": waiting.get(rel, []),
        })
    rows.sort(key=lambda r: r["path"])
    return {"rows": rows, "live": len(rows)}


# ---- floor snapshot ----------------------------------------------------------------------------------
# Building the floor reads every plan in full (needs-you items need each plan's analysis), which takes
# seconds whenever the factory has just moved something - and the screen asks every few seconds. In the
# served process the endpoint answers from the last finished snapshot at once and rebuilds it in the
# background when it is older than _FLOOR_FRESH_S: one build at a time, never a queue of them. Only the very
# first request (nothing built yet) waits, and startup builds that one ahead of time. Heartbeat ages are
# recomputed on every answer so "checked 5s ago" stays true while the snapshot is reused. Library callers and
# tests (CACHE_VIEWS off) always get a fresh build.
_FLOOR_FRESH_S = 4.0
_FLOOR: dict = {"feed": None, "at": 0.0, "key": None, "building": False, "error": None}
_FLOOR_LOCK = threading.Lock()
_FLOOR_FIRST = threading.Lock()   # the first build: concurrent first requests wait on one build, not one each


def _floor_key() -> tuple:
    from . import journal
    return (str(svc.VAULT), str(journal.journal_dir()))


def _floor_build(key: tuple) -> None:
    try:
        feed = floor_feed()
        err = None
    except Exception as e:  # noqa: BLE001 - a failed rebuild keeps the last good snapshot
        feed, err = None, e
    with _FLOOR_LOCK:
        if feed is not None:
            _FLOOR.update(feed=feed, at=time.time(), key=key, error=None)
        else:
            _FLOOR["error"] = err
        _FLOOR["building"] = False


def _floor_refresh_async(key: tuple) -> None:
    with _FLOOR_LOCK:
        if _FLOOR["building"]:
            return
        _FLOOR["building"] = True
    threading.Thread(target=_floor_build, args=(key,), daemon=True, name="floor-refresh").start()


def _floor_served(feed: dict, at: float) -> dict:
    """The snapshot as served now: heartbeat ages from this moment, and how old the snapshot itself is."""
    now = time.time()
    rows = []
    for r in feed["rows"]:
        hb = r.get("heartbeat")
        if hb and hb.get("ts"):
            r = {**r, "heartbeat": {**hb, "age_s": round(max(0.0, now - float(hb["ts"])), 1)}}
        rows.append(r)
    return {**feed, "rows": rows, "generated": at, "age_s": round(max(0.0, now - at), 1)}


def floor_snapshot() -> dict:
    if not svc.CACHE_VIEWS:
        return floor_feed()
    key = _floor_key()
    with _FLOOR_LOCK:
        feed, at, same = _FLOOR["feed"], _FLOOR["at"], _FLOOR["key"] == key
    if feed is None or not same:
        with _FLOOR_FIRST:                      # one first build; the others wait for it, then read it
            with _FLOOR_LOCK:
                feed, at, same = _FLOOR["feed"], _FLOOR["at"], _FLOOR["key"] == key
            if feed is None or not same:
                with _FLOOR_LOCK:
                    _FLOOR["building"] = True
                _floor_build(key)   # the startup warm-up holds _FLOOR_FIRST too, so this waits for it instead
                with _FLOOR_LOCK:
                    feed, at, err = _FLOOR["feed"], _FLOOR["at"], _FLOOR["error"]
                if feed is None:
                    raise err or RuntimeError("the floor could not be read")
    elif time.time() - at > _FLOOR_FRESH_S:
        _floor_refresh_async(key)
    return _floor_served(feed, at)


@app.get("/api/floor")
def floor():
    """The factory floor: one row per live plan - workers by stage, last heartbeat, recent landings,
    what waits on you. A read of existing records; it never writes. Answered from a snapshot kept fresh
    in the background (floor_snapshot)."""
    return _run(floor_snapshot)


@app.on_event("startup")
async def _warm_floor() -> None:
    if svc.CACHE_VIEWS:   # the served process: build the first snapshot before anyone opens the Floor
        def warm() -> None:
            try:
                floor_snapshot()
            except Exception:  # noqa: BLE001 - the first request will try again and report it
                pass
        threading.Thread(target=warm, daemon=True, name="floor-warm").start()


@app.get("/api/autopilot")
def autopilot_get(path: str):
    from . import factory
    return _run(factory.autopilot, path)


@app.post("/api/autopilot")
async def autopilot_set(req: Request):
    from . import factory
    b = await req.json()
    # false = resume, true = "sending" (Stop sending), "sending" | "now" (Stop now, lane plans only).
    # A bad level or Stop now on an old-flow plan is the owner's mistake: set_paused raises ValueError, which _run answers with a 400 and its plain sentence.
    paused = b.get("paused")
    if paused is not None and not isinstance(paused, (bool, str)):
        raise HTTPException(400, "paused must be false, true, \"sending\" or \"now\"")
    return await asyncio.to_thread(_run, factory.set_paused, b["path"], False if paused is None else paused)


def _envelope(path: str) -> dict:
    from . import factory, journal, policy, trust
    rel = svc._require_plan(path)
    plan = svc.load_plan(svc.VAULT, rel)
    meta = plan.meta or {}
    autop = factory.autopilot(rel)
    mode = autop.get("mode") or factory.mode_of(meta)

    if mode == "auto":
        unattended = [
            {"id": "t0", "tier": "T0",
             "text": (f"lands itself: reviewer approved with a probe, every machine check green, "
                      f"no existing test changed, nothing protected, risk under {policy.RISK_T0_BELOW}")},
            {"id": "t1", "tier": "T1",
             "text": (f"lands into your digest, undo with one click: risk {policy.RISK_T0_BELOW} to "
                      f"{policy.RISK_T2_FROM - 1}, or not scored yet, or not reviewed yet")},
            {"id": "sample", "tier": "T1",
             "text": f"an audit sample: 1 in {policy.SPOT_CHECK_EVERY} of would-be T0 work is read first"},
        ]
    elif mode == "shadow":
        unattended = [
            {"id": "shadow", "tier": "T1",
             "text": "nothing lands: autonomy is shadow, the factory only records what it would have done"},
        ]
    else:
        unattended = [
            {"id": "off", "tier": None,
             "text": "nothing runs unattended: autonomy is off, every task waits for your accept"},
        ]

    stops = [
        {"id": "red", "text": "red checks the reviewer did not diagnose, a scope violation, tampered or deleted tests, a regression"},
        {"id": "protected", "text": "work that touches a protected: file, and every decision, check of yours and milestone"},
        {"id": "you", "text": "any you: accept line: only you can check it"},
        {"id": "tests", "text": "a build that changed an existing test, even when the checks still pass (adding new tests to a test file without touching a line that was there is not a change)"},
        {"id": "risk", "text": f"risk {policy.RISK_T2_FROM} or above: high-risk work is yours to read"},
        {"id": "verdict", "text": "a reviewer answer without a verdict line, and a reviewer who blocks"},
        {"id": "rounds", "text": f"the reviewer asks for changes {policy.lead_rounds(meta)} times: the lead gives up and it comes to you"},
        {"id": "breach", "text": "a protected-file change or a deleted test: the worker's trust is revoked everywhere until you reinstate it"},
    ]
    ceil = str(meta.get("ceiling") or "").strip().upper()
    if ceil in policy.TIERS:
        stops.append({"id": "ceiling", "text": f"the trust ceiling {ceil}: nothing may land unattended above it"})
    if autop.get("pause") == "now":
        stops.append({"id": "stopped", "text": "everything is stopped now: open tasks are parked, their builders stopped"})
    elif autop.get("paused"):
        stops.append({"id": "paused", "text": "the line is paused: no new work is sent out until you switch it back on"})

    # The ledger is pure state; whoever persists it (policy, service, the owner) writes one JSON
    # file per plan beside the journal, the same home as autopilot.json. Until one exists, the screen
    # shows the rules and an honest empty table.
    led_file = journal.journal_dir() / "trust" / (rel.replace("/", "_") + ".json")
    profiles, recorded, note = [], False, ""
    if led_file.is_file():
        try:
            led = trust.TrustLedger.from_dict(json.loads(led_file.read_text()))
            d = led.to_dict()
            recorded = True
            names = sorted({c["profile"] for c in d["cells"]} | {r["profile"] for r in d["revoked"]})
            profiles = [led.profile(n) for n in names]
        except (ValueError, OSError) as e:
            note = f"the trust ledger file is unreadable ({e}); nothing is shown"
    return {
        "path": rel,
        "autopilot": autop,
        "unattended": unattended,
        "stops": stops,
        "trust": {
            "rules": {"clean_every": trust.CLEAN_EVERY, "step": trust.STEP, "max": trust.MAX_TRUST,
                      "bands": list(trust.RISK_BANDS)},
            "recorded": recorded, "note": note, "profiles": profiles,
        },
    }


@app.get("/api/envelope")
def envelope(path: str):
    """The plan's safety envelope, one screen's data: what runs unattended, what always stops,
    the trust ledger and the live Stop-the-line state. The rules are read off the policy the
    factory actually enforces (policy.decide) and trust.py's constants, not re-stated, so the
    screen and the factory cannot drift apart."""
    return _run(_envelope, path)


def _agent_gate(req: Request) -> None:
    from . import agent
    if not agent.allowed(req.client.host if req.client else None):
        raise HTTPException(403, "this only answers this machine and allow_from addresses")


@app.get("/api/agent")
def agent_info(req: Request):
    from . import agent
    info = agent.public()
    info["allowed"] = agent.allowed(req.client.host if req.client else None)
    return info


def _chat_path(p) -> str:
    """A plan path, or "" / `new:<id>` for a thread outside any plan."""
    from . import agent
    p = str(p or "")
    if agent.is_new(p):
        if p and not re.fullmatch(r"new:[\w-]{1,64}", p):
            raise HTTPException(400, "bad new-plan thread id")
        return p
    return _run(svc._safe_rel, p)


@app.get("/api/chat")
def chat_get(req: Request, path: str = ""):
    from . import agent
    _agent_gate(req)
    return _run(agent.thread, _chat_path(path))


@app.post("/api/chat")
async def chat_post(req: Request):
    from . import agent
    _agent_gate(req)
    b = await req.json()
    p = _chat_path(b.get("path"))
    return _run(agent.send, p, b.get("text") or "", b.get("node") or None, svc.VAULT)


@app.post("/api/chat/stop")
async def chat_stop(req: Request):
    from . import agent
    _agent_gate(req)
    b = await req.json()
    return _run(agent.stop, _chat_path(b.get("path")))


# ---------------------------------------------------------------- settings --
# Plangraph's own settings (settings.py) and the agent side (agent_config.py). Reads are open like every other
# GET; writes go through the write guard (same-origin, JSON, token off loopback) and the owner gate (this
# machine or allow_from), because they change which models run and what the agent may do.

def _settings_gate(req: Request) -> None:
    _agent_gate(req)


@app.get("/api/settings")
def settings_get():
    from . import settings
    return settings.Schema().public()


@app.post("/api/settings")
async def settings_save(req: Request):
    from . import settings
    _settings_gate(req)
    b = await req.json()
    return _run(settings.save, dict(b.get("changes") or {}))


@app.get("/api/getting-started")
def getting_started_get(refresh: bool = False, quick: bool = False):
    """The first-run checklist: six steps, each ticked by a live check (the doctor's, plus the runner setting), with
    one plain sentence and the exact command for a step that is not. Read-only; kept a few seconds, `refresh` skips
    the keep. `quick` reads files only (no `hermes` command) so the list can be shown at once; it says `quick: true`.
    `dismissed` is plangraph's own `ui.getting_started_dismissed` setting, written through POST /api/settings."""
    from . import getting_started
    return _run(getting_started.checklist, refresh, quick)


@app.get("/api/settings/agent")
def settings_agent():
    from . import agent_config
    return _run(agent_config.describe)


@app.get("/api/settings/providers")
def settings_providers(refresh: bool = False):
    from . import agent_config
    provs, gw = _run(agent_config.providers_and_state, refresh)     # one check, so the list and its state agree
    return {"providers": provs, "gateway": gw}


@app.post("/api/settings/roles")
async def settings_roles(req: Request):
    from . import agent_config
    _settings_gate(req)
    b = await req.json()
    changes = dict(b.get("changes") or {})
    if b.get("dry_run"):
        return {"steps": _run(agent_config.plan, changes)}
    return await asyncio.to_thread(_run, agent_config.apply, changes)


@app.post("/api/settings/provider")
async def settings_provider(req: Request):
    """Add a model provider. A server with an address (name, url, model, optional key) or a catalogue provider
    (provider, key). `dry_run` returns the steps only. The key is passed on to Hermes and never echoed."""
    from . import agent_config
    _settings_gate(req)
    b = await req.json()
    if b.get("url"):
        args = (str(b.get("name") or ""), str(b["url"]), str(b.get("model") or ""), str(b.get("key") or ""))
        if b.get("dry_run"):
            return {"steps": _run(agent_config.plan_provider, *args)}
        return await asyncio.to_thread(_run, agent_config.add_provider, *args)
    if b.get("dry_run"):
        return {"steps": _run(agent_config.plan_key, str(b.get("provider") or ""))}
    if b.get("key"):
        return await asyncio.to_thread(_run, agent_config.save_key, str(b.get("provider") or ""), str(b["key"]))
    raise HTTPException(400, "give a server address, or a provider and its key")


@app.post("/api/settings/provider/test")
async def settings_provider_test(req: Request):
    """Ask a server's /models list (with the key when given): reachable, 401, or unreachable, in plain words."""
    from . import agent_config
    _settings_gate(req)
    b = await req.json()
    return await asyncio.to_thread(agent_config.probe, str(b.get("url") or ""), str(b.get("key") or ""))


@app.post("/api/settings/test")
async def settings_test(req: Request):
    from . import agent_config
    _settings_gate(req)
    b = await req.json()
    return await asyncio.to_thread(agent_config.test, str(b.get("role") or "builder"))


@app.post("/api/settings/kanban")
async def settings_kanban(req: Request):
    from . import agent_config
    _settings_gate(req)
    b = await req.json()
    return _run(agent_config.set_kanban, str(b.get("key") or ""), b.get("value"))


@app.post("/api/settings/gate")
async def settings_gate_install(req: Request):
    from . import agent_config
    _settings_gate(req)
    return await asyncio.to_thread(_run, agent_config.install_gate)


# -------------------------------------------------------------------------------------------------- roles --
# Settings > Who does what's roles table over HTTP: the roles a task can be built by (the `roles.list`
# setting), one row each, with what the row's carrier profile costs. `profile` comes from
# roles.carrier_profile -- the one reader of role.carrier. `billing` is the role's own override; the
# billing_kind, may_bill and fallbacks beside it describe the Hermes profile the row's work runs on
# (plangraph.billing), and are read-only here: fallbacks live in the profile's own config.yaml, never in
# this API. PUT replaces the whole list through settings.save_roles, which validates it first, so a list
# that does not pass (the builder dropped, a bad row) is a 400 and writes nothing.
def role_row(role) -> dict:
    """One role as the roles table shows it.

    A carrier plangraph builds nothing for (any kind but 'hermes') leaves `profile` empty instead of
    failing the whole list: roles.validate accepts such a row, and a screen that reads the roles must
    answer rather than 500. The billing fields of such a row are then the unknown profile's:
    'unknown', False and [].
    """
    from . import billing, roles
    try:
        profile = roles.carrier_profile(role)
    except ValueError:
        profile = ""
    return {
        "name": role.name,
        "purpose": role.purpose,
        "profile": profile,
        "parallel": role.parallel,
        "max_size": role.max_size,
        "vision": role.vision,
        "dollar_limit": role.dollar_limit,
        "billing": role.billing,
        "billing_kind": billing.billing_for_profile(profile),
        "may_bill": billing.may_bill(profile),
        "fallbacks": billing.fallbacks_for_profile(profile),
    }


def roles_body() -> dict:
    """The GET body: every role row, in the order the settings file holds them (the builder first).

    Read live on every call, the way settings.all_roles() reads: a role saved while the app runs shows up
    on the next read, with no restart and no cache.
    """
    from . import settings
    return {"roles": [role_row(r) for r in settings.all_roles()]}


@app.get("/api/roles")
def roles_get():
    """The roles a task can be built by, each with its carrier profile and what that profile bills."""
    return _run(roles_body)


@app.put("/api/roles")
async def roles_put(req: Request):
    """Replace the role list with the body's rows ({roles: [...]}).

    settings.save_roles validates the whole list before it writes anything, so a list that does not pass
    (the builder dropped, a bad row) answers 400 {error: its plain sentence} and leaves the settings file
    untouched. A good list is saved and answered with the GET body. `roles` must be there and must be a
    list: settings.save reads None (or "" on a non-str setting) as 'back to the default', so a missing key
    or a null/"" value is a 400 here and never reaches it -- otherwise it would silently wipe the list.
    """
    from . import settings
    b = await req.json()
    if not isinstance(b, dict) or not isinstance(b.get("roles"), list):
        return JSONResponse({"error": "the body must be a JSON object with a roles list"}, status_code=400)
    try:
        settings.save_roles(b["roles"])
    except ValueError as e:
        return JSONResponse({"error": str(e)}, status_code=400)
    return _run(roles_body)


@app.post("/api/chat/answer")
async def chat_answer(req: Request):
    from . import agent
    _agent_gate(req)
    b = await req.json()
    return _run(agent.answer, _chat_path(b.get("path")), str(b.get("prompt_id") or ""), b.get("choice"), b.get("text"))


@app.post("/api/chat/clear")
async def chat_clear(req: Request):
    from . import agent
    _agent_gate(req)
    b = await req.json()
    return _run(agent.clear, _chat_path(b.get("path")))


@app.post("/api/recheck")
async def recheck(req: Request):
    from . import factory
    b = await req.json()
    return await asyncio.to_thread(_run, factory.recheck, b["path"], b.get("node") or b.get("id"))


@app.post("/api/send-back")
async def send_back(req: Request):
    from . import factory
    b = await req.json()
    return await asyncio.to_thread(_run, factory.send_back, b["path"], b.get("node") or b.get("id"), b.get("reason") or "")


@app.post("/api/tick")
async def tick(req: Request):
    from . import factory
    b = await req.json()
    return await asyncio.to_thread(_run, factory.tick, b["path"])


# ------------------------------------------------------------------ together and taking --
# The board for a shared plan and the writes behind it. The assembly is in together.py; these routes read
# the body, keep a shared plan's git work off the event loop, and turn taking's refusals into a 409 whose
# detail is the sentence a person can read (`NotFree`, `shared.Offline`, and the offline refusal a shared
# write raises through service.apply, which `service.is_offline` marks).
def _taking_call(fn, *a, **kw):
    """Run one `taking` call with its refusals as HTTP errors: NotFree and Offline are 409 with the sentence."""
    from . import taking
    try:
        return fn(*a, **kw)
    except HTTPException:
        raise
    except (taking.NotFree, shared.Offline) as e:
        raise HTTPException(409, str(e)) from e
    except Exception as e:  # noqa: BLE001
        if svc.is_offline(e):
            raise HTTPException(409, str(e)) from e
        raise _err(e) from e


@app.get("/api/together")
def together_get(path: str):
    """The shared plan's board: who holds what, what is free, what waits, outside work and sync state.
    `{shared: false}` for a plan that isn't shared; the rest of the board answers with `outside: null`
    when `outside.scan` fails or is slow."""
    from . import together
    return _run(together.board, path)


@app.post("/api/take")
async def take_task(req: Request):
    """Take task `id` as this person (taking.take). 409 with the plain sentence when it isn't free."""
    from . import taking
    b = _body(await req.json(), "path", "id")
    return await _write_off_loop_if_shared(b["path"], _taking_call, taking.take, b["path"], str(b["id"]))


@app.post("/api/hand-back")
async def hand_back_task(req: Request):
    """Hand back task `id` (taking.hand_back). 409 with the plain sentence when it isn't yours to hand back."""
    from . import taking
    b = _body(await req.json(), "path", "id")
    return await _write_off_loop_if_shared(b["path"], _taking_call, taking.hand_back, b["path"], str(b["id"]))


@app.post("/api/commands-seen")
async def commands_seen(req: Request):
    """Mark the commands task `id` runs as seen on this machine (taking.seen); 409 when it isn't yours."""
    from . import taking
    b = _body(await req.json(), "path", "id")
    return await asyncio.to_thread(_taking_call, taking.seen, b["path"], str(b["id"]))


# ------------------------------------------------------------------ shared refresh --
# A shared plan is also edited on another machine. One daemon loop starts a pull for every shared plan
# not checked within REFRESH_EVERY seconds (shared.start_due, one daemon thread per plan); /api/events
# notices the plan file change on disk, so the page needs nothing new. The loop runs whether or not the
# factory runner is on. It is never awaited, and writes to a shared plan run in a worker thread
# (`_write_off_loop_if_shared`): a git call hanging until shared.TIMEOUT holds up neither the event loop
# nor shutdown, and the loop does not wait for a pass to finish, so a hung plan does not delay another.
REFRESH_EVERY = 60.0
# How often the background loop wakes to ask `start_due` which plans are due. Shorter than REFRESH_EVERY:
# each plan is pulled on the first wake at least `every` seconds after its last check. Waking exactly every
# `every` would land just before a plan is due (its check is stamped after the pull) and skip a whole turn.
REFRESH_TICK = 1.0
_REFRESH_LOCK = threading.Lock()
_REFRESH_STOP = threading.Event()
_REFRESH_THREAD: threading.Thread | None = None


def _refresh_loop(stop: threading.Event, every: float) -> None:
    step = max(0.01, min(every / 10.0, REFRESH_TICK))
    while not stop.is_set():
        try:
            shared.start_due(every)
        except Exception:  # noqa: BLE001 - the loop must outlive one bad pass or a damaged shared.json
            pass
        if stop.wait(step):
            return


def start_refresh(every: float | None = None) -> threading.Thread:
    """Start the one background loop that pulls due shared plans; return its daemon thread."""
    global _REFRESH_STOP, _REFRESH_THREAD
    with _REFRESH_LOCK:
        t = _REFRESH_THREAD
        if t is not None and t.is_alive() and not _REFRESH_STOP.is_set():
            return t
        stop = threading.Event()
        _REFRESH_STOP = stop
        t = threading.Thread(target=_refresh_loop,
                             args=(stop, REFRESH_EVERY if every is None else every),
                             daemon=True, name="shared-refresh")
        _REFRESH_THREAD = t
        t.start()
        return t


def stop_refresh() -> None:
    """Ask the background refresh loop to stop. Never waits: a pull may be inside a git timeout."""
    _REFRESH_STOP.set()


@app.on_event("startup")
async def _start_shared_refresh() -> None:
    start_refresh()


@app.on_event("shutdown")
async def _stop_shared_refresh() -> None:
    stop_refresh()


async def _autopilot_loop() -> None:
    """Every 20 s, tick each plan the factory runner would (autonomy shadow or auto, not paused, plus every lane plan's
    housekeeping): the same pass as `plangraph factory run`, so a stranger needs no second command."""
    from . import runner
    while True:
        await asyncio.sleep(runner.DEFAULT_EVERY)
        try:
            await asyncio.to_thread(runner.run_pass, "", runner.DEFAULT_EVERY)   # tick_plan journals its own errors
        except Exception as e:  # noqa: BLE001 - the loop must outlive any one pass
            from . import journal
            journal.emit("factory.error", "", "autopilot", error=str(e)[:300])


def runner_on_serve() -> bool:
    """Whether `plangraph serve` runs the factory loop: Settings > Advanced > Run plans from the app (default on;
    PLANGRAPH_AUTOPILOT=0 turns it off). Never against a scratch vault (its plans point at live boards and repos)."""
    from . import settings
    if not settings.get("advanced.runner"):
        return False
    return not (Path(svc.VAULT) / ".plangraph-scratch").is_file() or os.environ.get("PLANGRAPH_ALLOW_SCRATCH_LIVE", "").strip() == "1"


@app.on_event("startup")
async def _start_autopilot() -> None:
    if runner_on_serve():
        asyncio.get_running_loop().create_task(_autopilot_loop())


@app.post("/api/start")
async def start(req: Request):
    from .dispatch import start_cards
    b = await req.json()
    return await asyncio.to_thread(_run, start_cards, list(b.get("cards") or []))


_HTML_SUFFIXES = (".html", ".htm")
_CSS_SUFFIXES = (".css",)
# A URL that starts at the app's own root (/app.js, url(/img/bg.png)) is what most bundlers emit.
_ROOT_URL_ATTR = re.compile(r"""(\b(?:href|src|poster|action|formaction)\s*=\s*)(["'])(/(?!/)[^"']*)""", re.I)
_ROOT_URL_SRCSET = re.compile(r"""(\bsrcset\s*=\s*)(["'])([^"']*)""", re.I)
_ROOT_URL_CSS = re.compile(r"""(url\(\s*)(["']?)(/(?!/)[^"'\s)]*)""", re.I)


def _try_prefix(plan_file: str) -> str:
    """The plan's own copy of the app: /try/<plan.md>/. Root-relative URLs are moved under this."""
    from urllib.parse import quote
    return "/try/" + quote(plan_file) + "/"


def _root_url(url: str, root: str) -> str:
    """One root-relative URL moved under the plan's copy; already-moved URLs are left alone."""
    return url if url.startswith(root + "/") else root + url


def _rewrite_html(text: str, prefix: str) -> str:
    """Point root-relative URLs at the plan's copy under /try/ (a page's own <base href="/"> too)."""
    root = prefix.rstrip("/")
    out = _ROOT_URL_ATTR.sub(lambda m: m.group(1) + m.group(2) + _root_url(m.group(3), root), text)

    def srcset(m: re.Match) -> str:
        val = re.sub(r"(^|,)(\s*)(?=/(?!/))", lambda t: t.group(1) + t.group(2) + root, m.group(3))
        return m.group(1) + m.group(2) + val

    out = _ROOT_URL_SRCSET.sub(srcset, out)
    # an inline <style> (or a style="") resolves url(/img/bg.png) from the server root too
    return _ROOT_URL_CSS.sub(lambda m: m.group(1) + m.group(2) + _root_url(m.group(3), root), out)


def _rewrite_css(text: str, prefix: str) -> str:
    """A stylesheet's own url(/img/bg.png) resolves from the server root too, not from the sheet."""
    root = prefix.rstrip("/")
    return _ROOT_URL_CSS.sub(lambda m: m.group(1) + m.group(2) + _root_url(m.group(3), root), text)


def _preview_checkout(meta: dict, repo: Path) -> Path:
    """The checkout the owner should try: where the plan's work lands, not always `repo:`. A `workspace:
    worktrees:<base>` plan lands on <base>; a `dir:`/`worktree:` workspace is that folder.
    Falls back to `repo:` when that checkout can't be found."""
    ws = str(meta.get("workspace") or "").strip()
    where: str | None = None
    if ws.startswith("worktrees:"):
        base = ws[len("worktrees:"):].strip()
        where = svc._worktree_path_of_branch(str(repo), base) if base else None
    elif ws.startswith(("dir:", "worktree:")):
        where = os.path.expanduser(ws.split(":", 1)[1].strip())
    p = Path(where) if where else None
    return p if p is not None and p.is_dir() else repo


def _try_referer(req: Request) -> str | None:
    """The /try/<plan.md>/ prefix of the page that made this request, when that page is a plan's preview on this
    same host. An app's own JavaScript fetches root-relative URLs (fetch("/dev/fixtures/x.json")) that no HTML
    rewrite can reach, so they arrive here instead of under /try/."""
    ref = req.headers.get("referer") or ""
    if not ref:
        return None
    try:
        u = urlsplit(ref)
    except ValueError:
        return None
    host = (req.headers.get("x-forwarded-host") or req.headers.get("host") or "").split(",")[0].strip()
    if u.netloc and host and u.netloc.lower() != host.lower():
        return None
    path = u.path or ""
    i = path.find(".md/")
    if not path.startswith("/try/") or i < 0:
        return None
    return path[:i + 4]


@app.get("/try/{plan_path:path}")
def try_it(plan_path: str, req: Request):
    """Serve a plan's project so the owner can try it: /try/<plan.md>/<file>. Only plans that opt in with
    `preview:` in their frontmatter, only files inside the repo (or its `preview_root`), never dotfiles
    (.git, .env). A plan's `preview_query:` is honoured the way `see` loads the app: a page opened without
    it is redirected to carry it (?fixtures=1), so an app's absolute asset paths and fixture data work."""
    from .model import load_plan
    rel, sep, rest = plan_path.partition(".md/")
    if not sep:  # relative links in the page need the trailing slash
        from urllib.parse import quote
        qs = "?" + req.url.query if req.url.query else ""
        return RedirectResponse("/try/" + quote(plan_path) + "/" + qs, status_code=307)
    rel = svc._safe_rel(rel + ".md")
    meta = load_plan(svc.VAULT, rel).meta
    entry = str(meta.get("preview") or "").strip()
    # preview_root: where the app lives inside the repo (/try/ once ignored it,
    # so a plan previewing repo/web/index.html served a 404 from repo/index.html). see.serve_base applies
    # the same escape and hidden-file rules to the folder itself, so preview_root cannot name a hidden
    # folder or walk outside the repo.
    root = str(meta.get("preview_root") or "").strip().strip("/")
    repo = Path(str(meta.get("repo") or "")).expanduser()
    if not entry or not repo.is_dir():
        raise HTTPException(404, "this plan has no preview: line")
    repo = _preview_checkout(meta, repo)
    try:
        served = see.serve_base(str(repo), root)
    except ValueError:
        raise HTTPException(404, "not found")
    if rest:
        f = (served / rest).resolve()
        if served not in f.parents or any(p.startswith(".") for p in f.relative_to(served).parts):
            raise HTTPException(404, "not found")
        if f.is_dir():
            f = f / "index.html"
        if not f.is_file():
            raise HTTPException(404, "not found")
    else:
        try:
            f = (served / see.preview_target(str(repo), entry, root)).resolve()
        except ValueError:
            raise HTTPException(404, "not found")
    kind = f.suffix.lower()
    # preview_query: the app may only run with its query on the page URL (the way see loads it). A page
    # opened without it is sent back with it merged in; the request's own params win, so an app's own
    # ?screen=voice keeps working. Assets are served as-is: only a page's URL carries the query.
    if kind in _HTML_SUFFIXES:
        plan_q = see.query_of(str(meta.get("preview_query") or ""))
        if plan_q.startswith("?"):
            have = see._query_params(req.url.query)
            if any(k not in have for k in see._query_params(plan_q)):
                merged = see.merge_query(plan_q, "?" + req.url.query if req.url.query else "")
                return RedirectResponse(req.url.path + merged, status_code=307)
    # A <base href> cannot fix root-relative URLs: "/app.js" resolves against the base's origin only, so it would
    # fetch the plangraph SPA's HTML as JavaScript. Rewrite them under /try/<plan>/ instead.
    if kind in _HTML_SUFFIXES or kind in _CSS_SUFFIXES:
        try:
            text = f.read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            text = None       # not text we can safely rewrite: serve the bytes untouched
        if text is not None:
            prefix = _try_prefix(rel)
            if kind in _HTML_SUFFIXES:
                return HTMLResponse(_rewrite_html(text, prefix), media_type="text/html; charset=utf-8",
                                    headers={"Cache-Control": "no-store"})
            return PlainTextResponse(_rewrite_css(text, prefix), media_type="text/css; charset=utf-8",
                                     headers={"Cache-Control": "no-store"})
    return FileResponse(f, headers={"Cache-Control": "no-store"})


# ------------------------------------------------------------------------------------- task runs --
# "Ask your agent / a researcher to do this": POST /api/task/run starts agent_tasks.run_task in a background thread
# ({job}); GET /api/task/run/{job} is polled for {state: running|ready|failed, finding_path?, error?, seconds}.
# Kept ahead of the SPA catch-all below, which would otherwise answer the GET. The run is read-only: the runner
# writes the findings note and sets finding:: / status review itself (see agent_tasks).
_TASKS: dict[str, dict] = {}   # job id -> {id, path, node, who, started, state, finding_path, error, seconds}
_TASKS_LOCK = threading.Lock()


def _task_thread(jid: str) -> None:
    from . import agent_tasks
    with _TASKS_LOCK:
        j = dict(_TASKS[jid])
    try:
        res = agent_tasks.run_task(j["path"], j["node"], actor="web")
        upd = {"state": "ready", "finding_path": res["finding_path"], "error": None}
    except Exception as e:  # noqa: BLE001 - the poll shows the plain message
        upd = {"state": "failed", "error": str(e) if isinstance(e, (agent_tasks.TaskError, ValueError)) else f"{type(e).__name__}: {e}"}
    with _TASKS_LOCK:
        _TASKS[jid].update(upd, seconds=round(time.time() - j["started"], 1))


@app.post("/api/task/run")
async def task_run(req: Request):
    """Start a task run for {path, node}: {job}. Refused (400) before any thread when the task is not for your agent or
    a researcher, or is already done. A second POST for the same task while it runs returns the running job."""
    from . import agent_tasks
    body = _body(await req.json(), "path", "node")
    try:
        rel, _plan, node, who = agent_tasks.check_runnable(str(body["path"]), str(body["node"]))
    except agent_tasks.TaskError as e:
        raise HTTPException(400, str(e)) from e
    except Exception as e:  # noqa: BLE001
        raise _err(e) from e
    with _TASKS_LOCK:
        for j in _TASKS.values():
            if j["path"] == rel and j["node"] == node.id and j["state"] == "running":
                return {"job": j["id"]}
        jid = uuid.uuid4().hex[:12]
        _TASKS[jid] = {"id": jid, "path": rel, "node": node.id, "who": who, "started": time.time(),
                       "state": "running", "finding_path": None, "error": None, "seconds": None}
    threading.Thread(target=_task_thread, args=(jid,), daemon=True).start()
    return {"job": jid}


@app.get("/api/task/run/{job}")
def task_run_job(job: str):
    with _TASKS_LOCK:
        j = _TASKS.get(job)
        if j is None:
            raise HTTPException(404, f"no task run {job!r}")
        out = {"state": j["state"], "who": j["who"], "node": j["node"],
               "seconds": j["seconds"] if j["seconds"] is not None else round(time.time() - j["started"], 1)}
        if j["finding_path"]:
            out["finding_path"] = j["finding_path"]
        if j["error"]:
            out["error"] = j["error"]
    return out


# The installed PWA kept showing an old build because index.html (which names the hashed assets) went out with no
# Cache-Control, so the phone reused its copy by heuristic. index.html and the other unhashed files must be
# revalidated every time; the hashed files under /assets never change, so they cache for good.
NO_CACHE = {"Cache-Control": "no-cache"}
IMMUTABLE = {"Cache-Control": "public, max-age=31536000, immutable"}


def web_version() -> str | None:
    """The build id of the UI being served (vite writes it to version.json at build time)."""
    try:
        return str(json.loads((WEB / "version.json").read_text()).get("build") or "") or None
    except (OSError, ValueError, AttributeError):
        return None


class _Assets(StaticFiles):
    def file_response(self, *a, **kw):
        r = super().file_response(*a, **kw)
        r.headers.update(IMMUTABLE)
        return r


if WEB is not None:
    app.mount("/assets", _Assets(directory=WEB / "assets"), name="assets")

    @app.get("/version")
    def version():
        return JSONResponse({"build": web_version()}, headers=NO_CACHE)

    @app.get("/{full:path}")
    def spa(full: str, req: Request):
        f = WEB / full
        if full and full != "index.html" and f.is_file() and WEB in f.resolve().parents:
            return FileResponse(f, headers=NO_CACHE)
        back = _try_referer(req)
        if back and full:
            # a plan preview's own fetch("/x.json"): send it to the plan's copy, never answer with the SPA's HTML
            #
            from urllib.parse import quote
            qs = "?" + req.url.query if req.url.query else ""
            return RedirectResponse(back + quote(full) + qs, status_code=307)
        return _index(WEB / "index.html", req)
else:
    @app.get("/")
    def no_ui():
        return JSONResponse({"ui": "not built", "api": "/api/docs"})


def _home_short(p) -> str:
    """A path with the home folder written as ~, so the startup line never carries a user name."""
    s = str(p)
    home = str(Path.home())
    return "~" + s[len(home):] if s == home or s.startswith(home + os.sep) else s


def main() -> None:
    import sys
    import uvicorn
    if WEB is None:
        print("plangraph: the web UI is not built, so / will only show the API (docs at /api/docs). "
              "Build it with scripts/build_web.sh (needs Node) or install a build that includes plangraph/web_dist.",
              file=sys.stderr, flush=True)
    from . import __version__, registry, settings
    settings.ensure_plans_dir()
    registry.add_hermes_to_path()
    # settings.get() is the one precedence: PLANGRAPH_* env var (`plangraph serve --port` sets it), then the file, then the default
    host, port = str(settings.get("host") or "127.0.0.1"), int(settings.get("port") or 8470)
    os.environ["PLANGRAPH_HOST"] = host   # the write guard reads this
    os.environ["PLANGRAPH_PORT"] = str(port)
    if token_required() and not os.environ.get("PLANGRAPH_TOKEN"):
        sys.exit(f"plangraph: PLANGRAPH_HOST={host} is not loopback, so writes need a "
                 "token: set PLANGRAPH_TOKEN (or bind 127.0.0.1 and expose it with Tailscale Serve).")
    print(f"plangraph {__version__} serving on http://{host}:{port} (plans folder: {_home_short(settings.plans_dir())})", flush=True)
    uvicorn.run("plangraph.api:app", host=host, port=port, log_level="warning")


if __name__ == "__main__":
    svc.CACHE_VIEWS = True   # the served process only: the web polls /api/plan and /api/node (view cache in service.py)
    main()
