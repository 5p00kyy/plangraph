"""CI watcher: a failed GitHub Actions run on a project's integration branch becomes one Kanban fix card.

`plangraph ci-watch` (a systemd user timer runs it every 15 minutes) looks at every plan that builds on a
`workspace: worktrees:<base>` branch of a GitHub repo, lists that branch's recent runs with `gh run list`, and for a
run that is newly red creates ONE card on the plan's board: the failing job and step plus a trimmed excerpt of the
failed log. It never touches the repo.

- Dry run by default (prints what it would do, writes nothing); `--go` creates cards and records state, and is
  refused until the watcher is armed.
- State is a JSON file (default $XDG_STATE_HOME/plangraph/ci-watch.json, i.e. ~/.local/state/plangraph/ci-watch.json): `armed_at` and the runs already handled.
  `--arm` sets `armed_at` to now, and only runs created after it are ever acted on, so arming never raises cards for
  a failure that was fixed before. A run id is handled once (card made, or skipped with a reason), ever.
- `--run <id>` shows what one specific run would have produced (dry run only; ignores the arming time and the
  already-fixed rule), to check the card text against a real failure.
- A red run is skipped, with the reason recorded, when a newer completed run on the same branch is green (already
  fixed), when it is not a push to that branch, or when an earlier fix card for the branch is still open (one open
  card per branch: fix that one, the next push shows whether it worked).
- The card is created held (`blocked`, `--initial-status blocked`) unless `--release`: a fix is a change to a project
  nobody has looked at yet, so a human or the lead agent releases it. Its Kanban idempotency key is
  `plangraph-ci:<owner/repo>:<run id>`, so a second timer fire can never make a second card.
- A plan opts out with `ci_watch: off`.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import time
from datetime import datetime, timezone
from pathlib import Path

from . import cigate, paths



def state_path() -> Path:
    env = os.environ.get("PLANGRAPH_CI_WATCH_STATE", "").strip()
    return Path(env).expanduser() if env else paths.state_dir() / "ci-watch.json"


RUN_LIMIT = 15
EXCERPT_CHARS = 3000
_FIELDS = "databaseId,conclusion,status,headSha,headBranch,createdAt,workflowName,url,displayTitle,event"
_SLUG = re.compile(r"github\.com[:/]+([\w.-]+/[\w.-]+?)(?:\.git)?/?$")
_OPEN = ("done", "archived")


# ------------------------------------------------------------------------------------------------ state --

def load_state(path: Path | None = None) -> dict:
    p = path or state_path()
    try:
        st = json.loads(p.read_text())
        return st if isinstance(st, dict) else {}
    except (OSError, ValueError):
        return {}


def save_state(st: dict, path: Path | None = None) -> None:
    p = path or state_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(st, indent=1, sort_keys=True))
    os.replace(tmp, p)


def _epoch(iso: str) -> float:
    try:
        return datetime.fromisoformat(iso.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return 0.0


# ------------------------------------------------------------------------------------------------ gh --

def _gh(*args: str, timeout: int = 60) -> subprocess.CompletedProcess:
    return subprocess.run(["gh", *args], capture_output=True, text=True, errors="replace", timeout=timeout,
                          env={**os.environ, "GH_PROMPT_DISABLED": "1", "NO_COLOR": "1"})


def slug_of(repo: str) -> str:
    """`owner/name` of the repo's GitHub `origin`; '' when it has none."""
    r = subprocess.run(["git", "-C", repo, "remote", "get-url", "origin"], capture_output=True, text=True, timeout=20)
    m = _SLUG.search(r.stdout.strip()) if r.returncode == 0 else None
    return m.group(1) if m else ""


def list_runs(slug: str, branch: str, limit: int = RUN_LIMIT) -> list[dict]:
    """Recent runs of `branch`, newest first. Raises RuntimeError with gh's message when it fails."""
    r = _gh("run", "list", "-R", slug, "--branch", branch, "--limit", str(limit), "--json", _FIELDS)
    if r.returncode != 0:
        raise RuntimeError((r.stderr or r.stdout).strip()[-300:])
    return json.loads(r.stdout or "[]")


def failure_of(slug: str, run_id: int) -> dict:
    """{job, step, excerpt} of the first failed job of a run. The excerpt is the failed step's part of the job log
    (`gh run view --log-failed` is empty for runs GitHub has aged out, the job-log API is not), trimmed."""
    out = {"job": "", "step": "", "excerpt": ""}
    r = _gh("run", "view", str(run_id), "-R", slug, "--json", "jobs")
    jobs = (json.loads(r.stdout).get("jobs") or []) if r.returncode == 0 and r.stdout.strip() else []
    bad = next((j for j in jobs if j.get("conclusion") == "failure"), None)
    if not bad:
        bad = next((j for j in jobs if j.get("conclusion") in ("cancelled", "timed_out")), None)
    if bad:
        out["job"] = bad.get("name", "")
        out["step"] = next((s.get("name", "") for s in bad.get("steps") or [] if s.get("conclusion") == "failure"), "")
        lg = _gh("api", f"repos/{slug}/actions/jobs/{bad.get('databaseId')}/logs", timeout=120)
        if lg.returncode == 0 and lg.stdout.strip():
            out["excerpt"] = step_log(lg.stdout, out["step"])
    if not out["excerpt"]:
        lg = _gh("run", "view", str(run_id), "-R", slug, "--log-failed", timeout=120)
        if lg.returncode == 0 and lg.stdout.strip():
            out["excerpt"] = cigate.excerpt(lg.stdout, EXCERPT_CHARS)
    return out


def step_log(log: str, step: str = "") -> str:
    """The part of a GitHub job log that is the failing step: from the last `##[group]Run ...` before the first
    `##[error]` line to the `Process completed with exit code` line, trimmed with `cigate.excerpt`. The whole log, trimmed, when there is no
    marker."""
    lines = log.splitlines()
    first_err = next((i for i, ln in enumerate(lines) if "##[error]" in ln), None)
    if first_err is None:
        return cigate.excerpt(log, EXCERPT_CHARS)
    start = 0
    for i in range(first_err, -1, -1):
        if "##[group]Run " in lines[i]:
            start = i
            break
    end = next((i for i in range(first_err, len(lines)) if "Process completed with exit code" in lines[i]), None)
    if end is not None:
        lines = lines[:end + 1]          # what follows is the runner's own cleanup, never the failure
    body = [re.sub(r"^.*?##\[(?:error|warning)\]", "", ln) if "##[" in ln and "##[group]" not in ln
            and "##[endgroup]" not in ln else ln for ln in lines[start:]]
    body = [ln for ln in body if "##[group]" not in ln and "##[endgroup]" not in ln]
    return cigate.excerpt("\n".join(body), EXCERPT_CHARS)


# ------------------------------------------------------------------------------------------------ targets --

def targets(vault_rel_plans: list[tuple[str, dict]]) -> list[dict]:
    """The (repo, branch) pairs to watch, one per pair, from `(plan path, plan meta)` rows: a plan with `repo:`, a
    `worktrees:<base>` workspace, a `board:` and an `assignee:`, not marked `ci_watch: off` and not superseded."""
    seen: dict[tuple[str, str], dict] = {}
    for rel, m in vault_rel_plans:
        ws = str(m.get("workspace") or "").strip()
        repo, board, who = (str(m.get(k) or "").strip() for k in ("repo", "board", "assignee"))
        if not (repo and board and who and ws.startswith("worktrees:")):
            continue
        if str(m.get("ci_watch") or "").strip().lower() in ("off", "false", "no", "0") or m.get("superseded_by"):
            continue
        base = ws[len("worktrees:"):].strip()
        if base and (repo, base) not in seen and os.path.isdir(repo):
            seen[(repo, base)] = {"plan": rel, "repo": repo, "branch": base, "board": board, "assignee": who}
    return list(seen.values())


def load_targets() -> list[dict]:
    from . import service as svc
    rows = []
    for p in svc.find_plans(svc.VAULT):
        try:
            rows.append((p["path"], svc.load_plan(svc.VAULT, p["path"]).meta))
        except Exception:  # noqa: BLE001  a broken plan must not hide the others
            continue
    return targets(rows)


# ------------------------------------------------------------------------------------------------ card --

def card_body(t: dict, slug: str, run: dict, fail: dict) -> str:
    ex = fail.get("excerpt") or "(no log text could be fetched: open the run)"
    return "\n".join([
        f"# CI is red on {t['branch']}",
        "",
        f"GitHub Actions run {run['databaseId']} ({run.get('workflowName', 'CI')}) failed on `{t['branch']}` of {slug}.",
        f"Run: {run.get('url', '')}",
        f"Commit: {run.get('headSha', '')[:12]}  {run.get('displayTitle', '')}",
        f"Failing job: {fail.get('job') or '?'}    step: {fail.get('step') or '?'}",
        "",
        "## Failure (trimmed log of the failing step)",
        "",
        "```",
        ex[:EXCERPT_CHARS],
        "```",
        "",
        "## What to do",
        "",
        f"Repo: {t['repo']}. The plan is {t['plan']}, on board {t['board']}.",
        "Reproduce it with the project's own commands (the same ones the workflow runs), fix it in a fresh card worktree",
        "off the current integration tip, and confirm the whole check is green again before handing over.",
        "Fixture data only. Do not push, and do not touch production systems, DNS or any live database.",
        "",
        "Made by `plangraph ci-watch`; held until someone releases it.",
    ])


def card_key(slug: str, run_id: int) -> str:
    return f"plangraph-ci:{slug}:{run_id}"


def create_card(t: dict, slug: str, run: dict, fail: dict, release: bool = False) -> dict:
    """The Kanban card for one red run, through the same `hermes kanban create` call dispatch uses. -> {card} or {error}."""
    from . import dispatch
    title = f"CI red on {t['branch']}: {fail.get('job') or 'checks'} / {fail.get('step') or 'failed'} ({run.get('headSha', '')[:7]})"
    args = ["--board", t["board"], "create", title[:200], "--body-file", "-", "--assignee", t["assignee"],
            "--idempotency-key", card_key(slug, run["databaseId"]), "--created-by", "plangraph", "--json"]
    if not release:
        args += ["--initial-status", "blocked"]
    try:
        r = dispatch._hermes(*args, input=card_body(t, slug, run, fail))
    except subprocess.TimeoutExpired:
        return {"error": "hermes kanban create timed out"}
    except Exception as e:  # noqa: BLE001  hermes missing
        return {"error": f"{type(e).__name__}: {e}"}
    if r.returncode != 0:
        return {"error": (r.stderr or r.stdout).strip()[-300:]}
    try:
        data = json.loads(r.stdout)
        tid = data.get("id") or data.get("task", {}).get("id") or data.get("task_id")
    except json.JSONDecodeError:
        m = re.search(r"\bt_[0-9a-f]{6,}\b", r.stdout)
        tid = m.group(0) if m else None
    return {"card": tid} if tid else {"error": f"no task id in output: {r.stdout[:200]}"}


def card_open(board: str, card: str) -> bool:
    """False only when Kanban says the card is done or archived (unknown counts as open: never pile a second card on)."""
    from . import dispatch
    try:
        r = dispatch._hermes("--board", board, "show", card, "--json")
        st = str((json.loads(r.stdout).get("task") or json.loads(r.stdout)).get("status") or "")
    except Exception:  # noqa: BLE001
        return True
    return not (r.returncode == 0 and st in _OPEN)


# ------------------------------------------------------------------------------------------------ the pass --

def judge(runs: list[dict], branch: str, armed_at: float, handled: dict, only_run: str = "") -> list[tuple[dict, str]]:
    """For each red run newer than `armed_at` and not handled before: (run, '') to act on, or (run, reason) to
    skip. `runs` is newest first. `only_run` judges that one run id alone and ignores armed_at, handled and the
    already-fixed rule (a dry-run look at what a historical failure would have produced)."""
    out: list[tuple[dict, str]] = []
    for i, run in enumerate(runs):
        rid = str(run.get("databaseId"))
        if only_run:
            if rid == only_run and run.get("status") == "completed" and run.get("conclusion") != "success":
                out.append((run, ""))
            continue
        if run.get("status") != "completed" or run.get("conclusion") not in ("failure", "timed_out", "startup_failure"):
            continue
        if rid in handled or _epoch(run.get("createdAt", "")) <= armed_at:
            continue
        if run.get("event") not in ("push", "workflow_dispatch", "schedule"):
            out.append((run, f"a {run.get('event')} run, not a push to {branch}"))
        elif any(r.get("status") == "completed" and r.get("conclusion") == "success" for r in runs[:i]):
            out.append((run, "a newer run on the branch is green: already fixed"))
        else:
            out.append((run, ""))
    return out


def watch(go: bool = False, release: bool = False, arm: bool = False, only: list[dict] | None = None,
          state_path: Path | None = None, now: float | None = None, run_id: str = "") -> dict:
    """One pass. -> {armed_at, armed, actions: [{target, run, did, ...}], errors: [..]}.

    `go` False changes nothing. `go` on an unarmed watcher is refused (arm first, so it can never raise cards for
    failures older than the arming). `arm` records now as the cut-off and, alone, does nothing else. `run_id`
    inspects one run, dry run only."""
    now = time.time() if now is None else now
    st = load_state(state_path)
    if arm:
        st["armed_at"] = now
        st.setdefault("handled", {})
        st.setdefault("open_cards", {})
        save_state(st, state_path)
        return {"armed_at": now, "armed": True, "actions": [], "errors": [], "just_armed": True}
    armed = "armed_at" in st
    res: dict = {"armed_at": float(st.get("armed_at", 0.0)), "armed": armed, "actions": [], "errors": []}
    if go and run_id:
        res["errors"].append("--run only looks (dry run): it cannot be combined with --go")
        return res
    if go and not armed:
        res["errors"].append("not armed: run `plangraph ci-watch --arm` first (it records the time after which a red run counts)")
        return res
    st.setdefault("handled", {})
    st.setdefault("open_cards", {})
    for t in (only if only is not None else load_targets()):
        slug = slug_of(t["repo"])
        if not slug:
            continue
        key = f"{slug}@{t['branch']}"
        try:
            runs = list_runs(slug, t["branch"], 50 if run_id else RUN_LIMIT)
        except (RuntimeError, ValueError, subprocess.TimeoutExpired, FileNotFoundError) as e:
            res["errors"].append(f"{key}: {e}")
            continue
        for run, why in judge(runs, t["branch"], res["armed_at"], st["handled"], run_id):
            rid = str(run["databaseId"])
            act = {"target": key, "run": rid, "url": run.get("url"), "sha": run.get("headSha", "")[:12]}
            if not why and not run_id and (c := st["open_cards"].get(key)) and card_open(t["board"], c):
                why = f"fix card {c} for this branch is still open"
            if why:
                res["actions"].append({**act, "did": "skipped", "why": why})
                if go:
                    st["handled"][rid] = {"skipped": why, "at": now}
                continue
            fail = failure_of(slug, int(rid))
            act.update(job=fail["job"], step=fail["step"])
            if not go:
                res["actions"].append({**act, "did": "would create a card", "board": t["board"],
                                       "body": card_body(t, slug, run, fail)})
                continue
            made = create_card(t, slug, run, fail, release)
            if made.get("card"):
                st["handled"][rid] = {"card": made["card"], "at": now}
                st["open_cards"][key] = made["card"]
                res["actions"].append({**act, "did": "created", "card": made["card"], "board": t["board"]})
            else:
                res["errors"].append(f"{key} run {rid}: {made.get('error')}")      # not marked handled: tried again
    if go:
        save_state(st, state_path)
    return res


def render(res: dict, go: bool) -> str:
    if res.get("just_armed"):
        return "ci-watch armed: from now on a red run created after " + _when(res["armed_at"]) + " gets a fix card."
    cut = _when(res["armed_at"]) if res.get("armed") else "(not armed: showing everything)"
    lines = [f"ci-watch ({'live' if go else 'dry run'}), acting on runs created after {cut}"]
    for x in res["actions"]:
        lines.append(f"- {x['target']} run {x['run']} ({x['sha']}): {x['did']}"
                     + (f" ({x['why']})" if x.get("why") else "") + (f" {x['card']}" if x.get("card") else "")
                     + (f" [{x.get('job')} / {x.get('step')}]" if x.get("job") else ""))
    if not res["actions"]:
        lines.append("- no new red runs")
    lines += [f"! {e}" for e in res["errors"]]
    return "\n".join(lines)


def _when(ts: float) -> str:
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
