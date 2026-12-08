"""Hidden checks (holdouts): acceptance checks the worker never sees.

Agents game the tests they can read; hiding them was the most effective fix in
the research. A holdout check fixes that:

- its content lives in a directory outside the vault and the repo
  (`PLANGRAPH_HOLDOUT_DIR`, default `$XDG_DATA_HOME/plangraph/holdouts`, i.e. `~/.local/share/plangraph/holdouts`, the
  same shape as the journal), and the plan file never names it — so a brief,
  derived from the plan and the code graph alone, can never contain one;
- a local model drafts the checks from a node's acceptance lines and its
  interface *only*, as a dry-run proposal (nothing is written by `draft`);
- the owner's `accept` stores the proposal, and `run` executes the stored
  checks against a finished workspace (a pure read of the workspace, like
  verify.run).

Check kinds (a hidden check must run unattended, so there is no `screen`):
- `run`  a shell command run in the workspace; exit 0 passes.
- `test` a self-contained pytest python file (its content is stored here, not
         in the repo); run with the workspace on PYTHONPATH.
- `file` a path that must exist in the workspace once the work is done.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

from . import journal, paths
from .model import Plan, load_plan, slugify

__all__ = ["KINDS", "dir_for", "path_for", "interface", "draft_prompt", "draft",
           "store", "accept", "get", "run", "leaks"]

KINDS = ("run", "test", "file")
MAX_CHECKS = 10
_MAX_BODY = 20_000      # one check field is a script, not a book
_RUN_TIMEOUT = 300      # per check; verify.run uses the same for accept lines


def _vault() -> Path:
    from . import settings
    return settings.plans_dir()


def _plan(plan_path: str) -> Plan:
    return load_plan(_vault(), plan_path)


def _node(plan: Plan, nid: str):
    n = plan.nodes.get(nid)
    if n is None:
        raise KeyError(nid)
    return n


# ---------------------------------------------------------------------------------------------- store --
def dir_for() -> Path:
    """The holdout store: outside the vault and the repo, like the journal."""
    env = os.environ.get("PLANGRAPH_HOLDOUT_DIR", "").strip()
    return Path(env).expanduser() if env else paths.data_dir() / "holdouts"


def path_for(plan_path: str, nid: str) -> Path:
    return dir_for() / slugify(plan_path) / f"{slugify(nid)}.json"


def get(plan_path: str, nid: str) -> list[dict]:
    """The node's stored hidden checks ([] if none)."""
    p = path_for(plan_path, nid)
    try:
        data = json.loads(p.read_text())
    except (OSError, ValueError):
        return []
    checks = data.get("checks") if isinstance(data, dict) else None
    return [c for c in checks if isinstance(c, dict)] if isinstance(checks, list) else []


def _validate_body(plan: Plan, c: dict, idx: int, cid: str) -> tuple[dict | None, list[str]]:
    """One raw check -> (clean stored check, problems). Clean is None when any problem fires."""
    kind = str(c.get("kind", "") or "").strip().lower()
    if kind not in KINDS:
        return None, [f"check {idx} ({cid}): kind '{kind or '?'}' is not one of {list(KINDS)} "
                      "; no 'screen': a hidden check must run unattended"]
    key = {"run": "cmd", "test": "content", "file": "target"}[kind]
    body = str(c.get(key, "") or "").strip()
    if not body:
        return None, [f"check {idx} ({cid}): kind '{kind}' needs a non-empty '{key}'"]
    if len(body) > _MAX_BODY:
        return None, [f"check {idx} ({cid}): '{key}' is longer than {_MAX_BODY} characters"]
    blob = " ".join(str(c.get(f, "") or "") for f in ("cmd", "content", "target", "note"))
    vault = str(plan.meta.get("vault", "") or "").strip()
    for name, p in (("the vault", vault), ("the holdout store", str(dir_for()))):
        if p and p in blob:
            return None, [f"check {idx} ({cid}): references {name}; a hidden check must not "
                          "touch its own hiding place"]
    return {"id": cid, "kind": kind, key: body, "note": str(c.get("note", "") or "").strip()[:300]}, []


def store(plan_path: str, nid: str, checks: list[dict], actor: str = "") -> Path:
    """Validate and store a node's hidden checks. Writes only to the holdout store."""
    plan = _plan(plan_path)
    _node(plan, nid)
    seen: set[str] = set()
    stored = []
    for i, c in enumerate(checks):
        if not isinstance(c, dict):
            raise ValueError(f"check {i}: not an object")
        cid = re.sub(r"[^a-z0-9]+", "-", str(c.get("id", "") or "").lower()).strip("-") or f"check-{i + 1}"
        if cid in seen:
            raise ValueError(f"check {i}: duplicate id '{cid}'")
        seen.add(cid)
        clean, problems = _validate_body(plan, c, i, cid)
        if problems:
            raise ValueError(problems[0])
        stored.append(clean)
    p = path_for(plan_path, nid)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps({"plan": plan_path, "node": nid,
                             "stored": time.strftime("%Y-%m-%dT%H:%M:%S%z", time.localtime()),
                             "checks": stored}, indent=2) + "\n")
    journal.emit("holdout.stored", plan_path, actor=actor, node=nid, checks=len(stored))
    return p


def accept(plan_path: str, nid: str, proposal, actor: str = "") -> Path:
    """The dry run becomes live: store a `draft` proposal (or a plain list of checks)."""
    if isinstance(proposal, dict):
        if proposal.get("plan") not in (None, plan_path):
            raise ValueError(f"proposal is for plan '{proposal.get('plan')}', not '{plan_path}'")
        checks = proposal.get("checks")
        if not isinstance(checks, list):
            raise ValueError("proposal has no 'checks' list (run draft first)")
        return store(plan_path, nid, checks, actor=actor)
    return store(plan_path, nid, list(proposal), actor=actor)


# ---------------------------------------------------------------------------------------------- draft --
_SIG_PREFIXES = ("export ", "async def ", "def ", "class ")


def interface(plan: Plan, nid: str, repo: str | None = None) -> list[dict]:
    """The surface a hidden check may assert against: the node's own code files
    and the names they export (same convention as the brief's interface lists)."""
    n = _node(plan, nid)
    repo = (repo or str(plan.meta.get("repo", "") or "").strip()).strip("\"'")
    out = []
    for a in n.fl("code"):
        a = a.strip()
        if not a or "test" in a:
            continue
        p = (Path(repo) / a) if repo else None
        exports: list[str] = []
        if p is not None and p.is_file() and p.suffix in (".py", ".js", ".ts", ".mjs"):
            exports = [x.strip() for x in p.read_text(errors="replace").splitlines()
                       if x.startswith(_SIG_PREFIXES)][:12]
        out.append({"path": a, "exports": exports})
    return out


def draft_prompt(plan: Plan, nid: str, repo: str | None = None) -> str:
    """Everything the draftee may see: the acceptance lines and the interface, nothing else."""
    n = _node(plan, nid)
    acc = n.fl("accept")
    lines = [
        "You are drafting HIDDEN acceptance checks for one piece of work. The worker that does the",
        "work will never see these checks; they run only after the work lands. Draft strictly from",
        "the acceptance criteria and the interface below and from nothing else.",
        "",
        "Acceptance criteria (the contract):",
    ]
    lines += [f"- {a}" for a in acc] or ["- (none written)"]
    lines += ["", "Interface (files the work owns and the names they export):"]
    iface = interface(plan, nid, repo)
    if iface:
        for f in iface:
            lines.append(f"- `{f['path']}`: {', '.join(f['exports'][:12]) or '(no exported names yet)'}")
    else:
        lines.append("- (the work owns no code files yet)")
    lines += [
        "",
        "Return ONLY a JSON array of check objects, one per acceptance criterion you can check",
        'mechanically, no prose around it. Shape: {"id": "kebab-id", "kind": "run",',
        '"cmd": "<shell command that exits 0 when the criterion holds>", "note": "<which criterion',
        'this proves>"}',
        'Kind "test" carries "content" (a self-contained pytest python file, no conftest fixtures)',
        'instead of "cmd"; kind "file" carries "target" (a path that must exist once the work is',
        "done). There is no \"screen\" kind: a hidden check must run unattended.",
    ]
    return "\n".join(lines)


def _extract_json(raw: str):
    s = re.sub(r"^```[a-zA-Z]*\s*|\s*```$", "", str(raw or "").strip())
    start = s.find("[")
    if start < 0:
        return None
    try:
        obj, _ = json.JSONDecoder().raw_decode(s[start:])
    except json.JSONDecodeError:
        return None
    return obj if isinstance(obj, list) else None


def _draft_id(c: dict, idx: int) -> str:
    return re.sub(r"[^a-z0-9]+", "-", str(c.get("id", "") or "").lower()).strip("-") or f"check-{idx + 1}"


def draft(plan_path: str, nid: str, draftee=None, runner=None, repo: str | None = None,
          actor: str = "") -> dict:
    """A dry-run proposal: a local model drafts the node's hidden checks from the
    acceptance lines and interface only. Nothing is stored or written; the
    proposal becomes live when the owner accepts it (`accept`).

    `draftee` is a callable prompt -> raw text (tests inject a fake here). With
    neither `draftee` nor `runner`, the plan's `planner:` profile answers through
    the hermes CLI (the default `runner`)."""
    plan = _plan(plan_path)
    prompt = draft_prompt(plan, nid, repo)
    if draftee is not None:
        raw = draftee(prompt)
    else:
        raw = (runner or _run_hermes)(_drafter_profile(plan), prompt)
    checks: list[dict] = []
    problems: list[str] = []
    arr = _extract_json(raw)
    if arr is None:
        problems.append("no JSON array of checks in the draft")
    else:
        if len(arr) > MAX_CHECKS:
            problems.append(f"{len(arr)} checks proposed; at most {MAX_CHECKS} are stored")
        seen: set[str] = set()
        for i, c in enumerate(arr[:MAX_CHECKS]):
            if not isinstance(c, dict):
                problems.append(f"check {i}: not an object")
                continue
            cid = _draft_id(c, i)
            if cid in seen:
                problems.append(f"check {i}: duplicate id '{cid}'")
                continue
            seen.add(cid)
            clean, probs = _validate_body(plan, c, i, cid)
            problems += probs
            if clean is not None:
                checks.append(clean)
        if not checks and not problems:
            problems.append("the draft proposed no checks")
    out = {"ok": bool(checks) and not problems, "plan": plan_path, "node": nid,
           "checks": checks, "problems": problems, "raw": raw}
    journal.emit("holdout.drafted", plan_path, actor=actor, node=nid, ok=out["ok"],
                 checks=len(checks), problems=problems)
    return out


def _drafter_profile(plan: Plan) -> str:
    """The local model that drafts: the plan's `planner:` profile, else the env override."""
    return (str(plan.meta.get("planner", "") or "").strip()
            or os.environ.get("PLANGRAPH_DRAFT_PROFILE", "").strip()
            or "planner")


def _run_hermes(profile: str, prompt: str, timeout: int = 300) -> str:
    """The default draftee: a one-shot local model via the hermes CLI (like suggest.py)."""
    import tempfile
    qf = None
    try:
        with tempfile.NamedTemporaryFile("w", suffix=".md", delete=False) as f:
            f.write(prompt)
            qf = f.name
        r = subprocess.run(["hermes", "-p", profile, "chat", "--oneshot", "-Q", "--query-file", qf],
                           capture_output=True, text=True, timeout=timeout)
    finally:
        if qf:
            os.unlink(qf)
    if r.returncode != 0:
        err = (r.stderr or r.stdout).strip()[-300:]
        raise RuntimeError(f"hermes {profile} draft failed: {err or f'exit {r.returncode}'}")
    return r.stdout


# ---------------------------------------------------------------------------------------------- run --
def run(plan_path: str, nid: str, workspace: str, actor: str = "") -> dict:
    """Execute the node's stored hidden checks against a workspace. A pure read of
    the workspace (like verify.run): nothing is written into it. Journals holdout.result."""
    ws = Path(workspace)
    criteria = []
    for c in get(plan_path, nid):
        kind = str(c.get("kind", ""))
        cid = str(c.get("id", "?"))
        note = str(c.get("note", "") or "")
        if kind == "run":
            ok, tail = _sh(str(c.get("cmd", "")), ws)
            criteria.append({"id": cid, "kind": kind, "ok": ok, "output": tail, "note": note})
        elif kind == "test":
            ok, tail = _run_test_file(plan_path, nid, cid, str(c.get("content", "")), ws)
            criteria.append({"id": cid, "kind": kind, "ok": ok, "output": tail, "note": note})
        elif kind == "file":
            t = ws / str(c.get("target", ""))
            ok = t.exists()
            try:
                shown = t.relative_to(ws)
            except ValueError:
                shown = t
            criteria.append({"id": cid, "kind": kind, "ok": ok,
                             "output": f"{shown}: {'exists' if ok else 'missing'}",
                             "note": note})
        else:
            criteria.append({"id": cid, "kind": kind, "ok": False,
                             "output": f"unknown kind '{kind}' (stored before validation)", "note": note})
    rep = {"ok": all(c["ok"] for c in criteria), "plan": plan_path, "node": nid,
           "criteria": criteria,
           "summary": (f"no hidden checks stored for {nid}" if not criteria
                       else f"{sum(c['ok'] for c in criteria)}/{len(criteria)} hidden checks passed")}
    journal.emit("holdout.result", plan_path, actor=actor, node=nid, ok=rep["ok"],
                 summary=rep["summary"], criteria=criteria)
    return rep


def _sh(cmd: str, ws: Path, timeout: int = _RUN_TIMEOUT) -> tuple[bool, str]:
    try:
        r = subprocess.run(cmd, shell=True, cwd=ws, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        return False, f"timed out after {timeout}s"
    out = (r.stdout + "\n" + r.stderr).strip()
    return r.returncode == 0, (out[-800:] if out else f"exit {r.returncode}: {cmd[:120]}")


def _run_test_file(plan_path: str, nid: str, cid: str, content: str, ws: Path) -> tuple[bool, str]:
    """Run a holdout pytest file (stored outside the repo) against the workspace,
    with the workspace on PYTHONPATH. The file is self-contained: no conftest."""
    p = dir_for() / slugify(plan_path) / slugify(nid) / f"{slugify(cid)}.py"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(content)
    env = dict(os.environ)
    env["PYTHONPATH"] = str(ws) + os.pathsep + env.get("PYTHONPATH", "")
    try:
        r = subprocess.run([sys.executable, "-m", "pytest", str(p), "-q"],
                           cwd=ws, env=env, capture_output=True, text=True, timeout=_RUN_TIMEOUT)
    except subprocess.TimeoutExpired:
        return False, f"timed out after {_RUN_TIMEOUT}s"
    out = (r.stdout + "\n" + r.stderr).strip()
    return r.returncode == 0, (out[-800:] if out else f"exit {r.returncode}")


# ---------------------------------------------------------------------------------------------- leaks --
def leaks(brief_text: str, plan_path: str, nid: str) -> list[str]:
    """Stored check content that appears in a brief (should be none: the store is
    separate from the plan, and a brief is derived from the plan and the code
    graph alone). Words the worker is allowed to know — the acceptance lines and
    the interface — don't count. Returns one line per leak."""
    plan = _plan(plan_path)
    n = _node(plan, nid)
    allowed = " ".join(n.fl("accept")) + "\n" + " ".join(
        e for f in interface(plan, nid) for e in f["exports"])
    allowed_tokens = set(re.findall(r"[A-Za-z0-9_]{10,}", allowed))
    hits: list[str] = []
    seen: set[str] = set()
    for c in get(plan_path, nid):
        cid = str(c.get("id", "?"))
        for f in ("cmd", "content", "target", "note"):
            s = str(c.get(f, "") or "").strip()
            for h in ([f"{cid}: full {f} text appears in the brief"]
                      if len(s) >= 12 and s in brief_text and s not in allowed
                      else []) + [f"{cid}: {f} token '{w}' appears in the brief"
                                  for w in re.findall(r"[A-Za-z0-9_]{10,}", s)
                                  if w in brief_text and w not in allowed_tokens]:
                if h not in seen:
                    seen.add(h)
                    hits.append(h)
    return hits
