"""Drafts from the planner: breakdowns and placements come from a one-shot call to a Hermes profile.

The call is `hermes -p <planner> chat --query-file <tmp>`. The profile name is the plan's `planner:` frontmatter
value, else `planner` (the profile `plangraph hermes setup` creates). The prompt holds the plan, the survey pack
of what the request touches (when the plan has a system map), the repo's file list with a one-line note for the
files the draft is likely to touch, the repo's agent notes (when there is no pack), the op schema and the rules;
the answer must be a JSON list of plangraph ops.

A draft is a proposal. `draft()` returns {ops, diff, problems, raw, ...} and writes NOTHING to the plan: it is
shown with its effects and accepted (or not) later. Before it is returned it goes through a small
validate-and-repair loop, at most two calls to the planner:

  1. parse the answer as a JSON list of ops;
  2. refuse what a draft may never do (status:: edits, removing/renaming nodes, editing done nodes);
  3. dry-run the ops on the plan (ops.py rules, new check errors/warnings);
  4. screen: new file overlaps with open tasks, new tasks with an empty needs::.

Any problem is fed back once. What is still wrong afterwards is returned in `problems`, not hidden.
The runner that talks to Hermes is injectable (`runner=`), so tests never start the real CLI.
"""
from __future__ import annotations

import ast
import json
import os
import re
import subprocess
import tempfile
from pathlib import Path
from typing import Callable

from . import overlays as ov
from . import registry
from . import service as svc
from . import survey
from . import system
from .analysis import analyse
from .model import load_plan, resolve_need

DEFAULT_PROFILE = "planner"
from . import settings as _settings  # noqa: E402
TIMEOUT = int(_settings.get("limits.planner_timeout"))  # Settings > Limits; the env var still wins
ALLOWED_OPS = ("add", "split", "set", "desc", "link", "unlink", "move")
MAX_FILES = 800          # repo files listed in the prompt
MAX_NOTES = 25           # files that get a one-line note
MAX_PLAN_CHARS = 60000
SURVEY_BUDGET = 4000     # chars for the survey pack in the planner prompt (and in plan_survey)
MAX_TURNS = 4            # hard bound on the planner's one-shot: the answer is one reply, never a tool-using session
NO_TOOLS = "context_engine"   # a Hermes toolset that carries no tools of its own, so `-t` switches tools off for the call
SURVEY_TOOLS = "file,web"     # the survey's research set: read files, search the repo, look things up on the web (no shell)
SURVEY_TURNS = 10             # hard bound on the survey's tool-using turns
NO_TOOLS_LINE = ("Everything you need is in this message; do not call tools, do not read files or explore the "
                 "machine. Reply with the JSON only.")

Runner = Callable[[str, Path, int], str]     # (profile, query file, timeout seconds) -> the planner's stdout

SYSTEM = """You are the planner for plangraph, a tool that keeps a project plan as a markdown file. You are given the whole plan, the repo's files and ONE request. Draft the smallest set of plangraph edit ops that does what the request asks. Your output is a proposal: it is previewed and checked before anything is written.

PLAN FORMAT
- `## Heading` is a top-level node (a phase or group); `### Heading` is a task under it. A node's fields are plain `key:: value` lines right under its heading, then free text (the body).
- Fields: id (stable kebab-case id), kind (task|decision|milestone|gate|risk|research), status, size (S|M|L|XL), owner, needs (comma list of node ids this one must wait for), code (comma list of repo file paths this task will edit, at most 3), accept (repeatable; the worker's definition of done), option/answer (decisions only), tags.
- The body is the worker's ONLY spec: put exact function names, signatures, behaviour and the files in it. Name the test file.
- Node ids are the `id::` lines in the plan. Use those ids (never titles) for `parent`, `needs`, `after`, `from`, `to`.

ACCEPT LINES ARE TYPED. Each accept line must start with one of:
- `run: <shell command>` exits 0 or the task is not done
- `file: <path>` the file exists
- `screen: <check> [@phone|@desktop]` a real browser judges the plan's preview page. Checks: fills-viewport, no-stretch, no-bars, no-page-errors, long-press-prevented, element-visible <css selector>. Every task that owns UI code needs one. `no-stretch` measures a canvas or image: use it only where the code draws one; on a plain HTML/CSS page it has nothing to measure (use no-bars, no-page-errors or element-visible).
- `you: <what>` an owner eyeball, only for taste a machine cannot judge.
Plain prose accept lines are rejected as "a check no machine runs".

OPS (JSON objects; the reply is a JSON list of them, applied in order)
  {"op":"add","parent":"<node id>","title":"<title>","fields":{"id":"<new-kebab-id>","kind":"task","size":"S","needs":["<node id>"],"code":["path/a.py","tests/test_a.py"],"accept":["run: ..."]},"desc":"<body text>","after":"<sibling id, optional>"}
  {"op":"split","node":"<id>","children":[{"title":"...","fields":{...},"desc":"..."}]}
  {"op":"set","node":"<id>","field":"<key>","value":"<string or list or null>"}
  {"op":"desc","node":"<id>","text":"<new body>"}
  {"op":"link","from":"<id that needs>","to":"<id it needs>"}
  {"op":"unlink","from":"<id>","to":"<id>"}
  {"op":"move","node":"<id>","parent":"<new parent id>"}
Any op may carry "reason":"one line why".

RULES
1. Reply with ONLY a JSON list of ops. No prose, no markdown fences. Reply `[]` if the plan already covers the request.
2. Put each new task under the phase (`##` node) it belongs to, using that node's id as `parent`. Do not create new `##` phases unless the request is truly a new phase.
3. Every new task: a unique `id`, `size` S or M, at most 3 `code` files (include the test file), at least one typed `accept` line, and `needs` listing every existing node whose output it builds on, so it cannot start early. A task that is only buildable after a probe or an open owner decision must need that node.
4. If the request hinges on a choice only the owner can make, add one `kind: decision` node (with `owner: you` and 2-3 `option` lines) and make the build task need it. Do not invent decisions that are not needed.
5. Split anything bigger than one sitting (about 120 lines, 3 files) into several tasks ordered by `needs`; do not add a task that is too big.
6. Never set `status`, never remove or rename existing nodes, never edit tasks marked done. Do not add `card` or `branch` fields.
7. Use only node ids that appear in the plan or that your own earlier ops create. Use real file paths from the file list (new files are fine when the request needs one). A task must not share `code` files with another open (not done) task unless it needs it: overlapping open tasks cannot be built at the same time.
8. Read the file notes before proposing work: if the code already does what a task would add, leave that task out. Use the test commands this repo already uses (see the survey pack's proving commands, or the repo notes when there is no pack); do not invent a test runner.
9. A task with `screen:` lines is judged against the plan's preview page, so it must `needs` every task that creates a file that page loads (its stylesheet, its scripts, the page itself): never run it in parallel with them, or the page 404s on files that do not exist yet.
10. To run Node tests write `node --test` or `node --test tests/*.test.js` (a glob), never `node --test tests/` or `node --test test/`: on Node 24 a directory is read as a file and fails."""


# ------------------------------------------------------------------------------------------------ context --
def _repo_files(repo: str | None) -> list[str]:
    if not repo or not Path(repo).is_dir():
        return []
    out = ov._git(repo, "ls-files", timeout=15) or ""
    skip = ("web_dist/", "node_modules/", "/fixtures/", "package-lock")
    return [f for f in out.splitlines() if f and not any(s in f for s in skip) and not f.startswith("fixtures/")]


def _file_note(repo: str, rel: str) -> str:
    """One line on what a file already does: a Python module's docstring and top-level names, else its first
    meaningful line. Read-only; empty when the file isn't there (it may be a file the plan will create)."""
    try:
        text = (Path(repo) / rel).read_text(encoding="utf-8", errors="replace")[:20000]
    except OSError:
        return ""
    if rel.endswith(".py"):
        try:
            tree = ast.parse(text)
            doc = (ast.get_docstring(tree) or "").strip().splitlines()
            names = [n.name for n in tree.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
                     and not n.name.startswith("_")][:8]
            bits = [doc[0][:140]] if doc else []
            if names:
                bits.append("defines " + ", ".join(names))
            if bits:
                return "; ".join(bits)
        except (SyntaxError, ValueError):
            pass
    for line in text.splitlines():
        s = line.strip().lstrip("#/*-!<> ").strip()
        if len(s) > 3 and not s.startswith(("import ", "from ", "use strict", "---")):
            return s[:160]
    return ""


def _likely_files(plan, files: list[str], request: str, node: str | None) -> list[str]:
    """Files the draft will probably touch: the node's anchors, files named in the request, and the code
    anchors of open tasks (the ones a new task could collide with)."""
    have = set(files)
    picked: list[str] = []

    def add(f: str) -> None:
        if f in have and f not in picked:
            picked.append(f)

    anchors: list[str] = []
    if node and node in plan.nodes:
        for nid in [node, *plan.ancestors(node)]:
            anchors += plan.nodes[nid].fl("code")
    for a in anchors:
        a = a.rstrip("/")
        for f in files:
            if f == a or f.startswith(a + "/"):
                add(f)
    low = request.lower()
    for f in files:
        stem = f.rsplit("/", 1)[-1].rsplit(".", 1)[0].lower()
        if f.lower() in low or (len(stem) > 4 and re.search(r"\b" + re.escape(stem) + r"\b", low)):
            add(f)
    for n in plan.nodes.values():
        if n.status not in ov.LANDED and not n.children:
            for a in n.fl("code"):
                add(a.rstrip("/"))
    return picked[:MAX_NOTES]


def _repo_notes(repo: str | None) -> str:
    if not repo:
        return ""
    for name in ("AGENTS.md", "CLAUDE.md"):
        try:
            return (Path(repo) / name).read_text(encoding="utf-8")[:2500]
        except OSError:
            continue
    return ""


def roles_block() -> str:
    """The roles a task can be built by, one line each: `name: purpose (max size S|M|L[, vision])`.

    Read live from Settings > Roles on every call (`settings.all_roles` is never cached), so a role the
    owner adds while the app runs is in the next prompt, with no restart. Both the planner (build_prompt
    below) and the spec writer (intake.build_prompt) carry this block, so a task's `role` is drawn only
    from names the model was actually shown."""
    lines = []
    for r in _settings.all_roles():
        cap = f"max size {r.max_size}" + (", vision" if r.vision else "")
        lines.append(f"{r.name}: {r.purpose} ({cap})")
    return "ROLES (the roles a task can be built by):\n" + "\n".join(lines)


def build_prompt(plan, request: str, node: str | None = None, hint: str = "") -> str:
    repo = svc._repo(plan)
    files = _repo_files(repo)
    plan_text = "\n\n".join(f"<<<{rel}\n{txt}\n{rel}>>>" for rel, txt in plan.files.items())[:MAX_PLAN_CHARS]
    notes = []
    for f in _likely_files(plan, files, request + "\n" + hint, node):
        note = _file_note(repo or "", f)
        notes.append(f"- {f}: {note}" if note else f"- {f}")
    parts = [SYSTEM, f"PLAN FILE ({plan.path}):\n{plan_text}"]
    if files:
        parts.append("FILES IN THE REPO (real paths; prefer these for `code`):\n" + "\n".join(files[:MAX_FILES])
                     + (f"\n... and {len(files) - MAX_FILES} more" if len(files) > MAX_FILES else ""))
    else:
        parts.append("FILES IN THE REPO: none known (the plan names no readable repo); use the paths the plan already uses.")
    if notes:
        parts.append("WHAT THESE FILES ALREADY DO (files the draft is likely to touch; do not rebuild this):\n" + "\n".join(notes))
    parts.append(roles_block())
    if system.load(plan) is not None:
        parts.append("SURVEY PACK (what the request touches: files, churn, open tasks, decisions, proving commands; do not rebuild this):\n"
                     + survey.pack(plan, request, SURVEY_BUDGET))
    else:
        rn = _repo_notes(repo)
        if rn:
            parts.append("REPO NOTES (start of its agent rules; follow the test and build commands it names):\n" + rn)
    parts.append("REQUEST:\n" + request + (f"\n\nOWNER HINT: {hint}" if hint.strip() else ""))
    parts.append(NO_TOOLS_LINE)
    parts.append("Reply with the JSON list of ops only.")
    return "\n\n".join(parts)


# ------------------------------------------------------------------------------------------------- runner --
class PlannerError(RuntimeError):
    """The planner could not be asked or did not answer. The message is plain enough to show a person."""


def planner_profile(plan) -> str:
    return str(plan.meta.get("planner") or "").strip() or _settings.role("planner") or DEFAULT_PROFILE


def _missing_profile(name: str) -> str:
    return (f"There is no Hermes profile '{name}' to ask for a draft. Create the planner with "
            f"`plangraph hermes setup --preset local|cheap-api|subscription --apply`, "
            f"or name another profile with `planner: <profile>` in the plan's frontmatter.")


def _run_hermes(profile: str, query_file: Path, timeout: int, *, tools: str = NO_TOOLS, max_turns: int = MAX_TURNS,
                cwd: str | None = None) -> str:
    """The real call. Tests never reach this: they pass `runner=`. By default one reply with no tools and a hard
    turn bound; the intake survey passes `tools=` (a read-only research set), a bigger `max_turns` and the repo as `cwd`."""
    registry.require_hermes()
    if registry.load_profile(profile) is None:
        raise PlannerError(f"There is no Hermes profile '{profile}' to write the plan. "
                           "Run `plangraph hermes setup` to create the builder, reviewer and planner profiles.")
    try:
        r = subprocess.run(["hermes", "-p", profile, "chat", "--oneshot", "-Q", "-t", tools,
                            "--max-turns", str(max_turns), "--query-file", str(query_file)],
                           stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=timeout, cwd=cwd or None)
    except subprocess.TimeoutExpired:
        raise PlannerError(f"The planner '{profile}' did not answer within {timeout} s. Its model may be too slow or "
                           f"not running: check it with `plangraph doctor`, or write the plan by hand "
                           f"(see examples/first-plan.md).") from None
    except OSError as e:
        raise PlannerError(f"Could not start hermes: {e}") from None
    if r.returncode != 0 and not r.stdout.strip():
        raise PlannerError(f"The planner '{profile}' failed (exit {r.returncode}): " + (r.stderr or "").strip()[-400:])
    return r.stdout


def _ask(profile: str, prompt: str, runner: Runner | None, timeout: int | None = None) -> str:
    run = runner or _run_hermes
    with tempfile.TemporaryDirectory(prefix="pg-planner-") as d:
        f = Path(d) / "query.md"
        f.write_text(prompt, encoding="utf-8")
        return run(profile, f, timeout or TIMEOUT) or ""


# ------------------------------------------------------------------------------------------------- parsing --
_ANSI = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")


_THINK = re.compile(r"<think(?:ing)?>.*?</think(?:ing)?>", re.S | re.I)
_FENCE = re.compile(r"```[ \t]*(?:json|jsonc|json5)?[ \t]*\r?\n(.*?)```", re.S | re.I)


def _op_lists(t: str) -> list[list[dict]]:
    """Every top-level JSON value in `t` that is a non-empty list of op objects (or {"ops": [...]}), in order.
    A value nested inside one that parsed is not a second candidate."""
    dec, found, i = json.JSONDecoder(), [], 0
    while i < len(t):
        if t[i] not in "[{":
            i += 1
            continue
        try:
            val, end = dec.raw_decode(t, i)
        except ValueError:
            i += 1
            continue
        if isinstance(val, dict) and isinstance(val.get("ops"), list):
            val = val["ops"]
        if isinstance(val, list) and val and all(isinstance(o, dict) and "op" in o for o in val):
            found.append(val)
        i = end
    return found


def _strip_think(t: str) -> str:
    t = _THINK.sub("", t)
    # a template that opens the think block itself leaves only the closing tag in the answer
    if re.search(r"</think(?:ing)?>", t, re.I):
        t = re.split(r"</think(?:ing)?>", t, flags=re.I)[-1]
    return t.strip()


def extract_ops(text: str) -> tuple[list[dict] | None, str]:
    """(ops, error): the JSON list of ops in a planner answer. Tolerates <think> blocks (also an unpaired closing
    tag), banner lines, prose before or after, and ``` fences: the last fenced block that holds ops wins, else the
    last top-level list of op objects. An answer that is just `[]` is an empty draft. A failure quotes the start of
    the answer so it can be diagnosed."""
    raw = _ANSI.sub("", text or "")
    t = _strip_think(raw)
    if not t and re.search(r"<think", raw, re.I):   # unclosed think block: the ops may sit inside it
        t = re.sub(r"<think(?:ing)?>", "", raw, flags=re.I).strip()
    if not t:
        return None, "the planner answered with nothing"
    for block in reversed(_FENCE.findall(t)):
        found = _op_lists(block)
        if found:
            return found[-1], ""
    found = _op_lists(t)
    if found:
        return found[-1], ""
    last = t.rstrip("`").rstrip()
    if re.search(r"(^|\n)\s*\[\s*\]\s*$", last) or re.fullmatch(r"\s*\{\s*\"ops\"\s*:\s*\[\s*\]\s*\}\s*", last):
        return [], ""
    seen = re.sub(r"\s+", " ", t)[:300]
    what = ("the answer has no JSON list in it" if "[" not in t and "{" not in t
            else "the answer has no JSON list of ops (objects with an \"op\" field) in it")
    return None, f"{what}; it begins: {seen!r}"


# ----------------------------------------------------------------------------------------------- checking --
def _forbidden(plan, ops: list[dict]) -> list[str]:
    """What a draft may never do: ops outside the allowed set, status/card/branch edits, edits to done nodes."""
    out: list[str] = []
    added: set[str] = set()

    def existing(ref):
        if not isinstance(ref, str) or ref in added:
            return None
        return plan.nodes.get(ref) or plan.nodes.get(resolve_need(plan, ref) or "")

    for i, op in enumerate(ops, 1):
        kind = op.get("op")
        if kind not in ALLOWED_OPS:
            out.append(f"op {i} is '{kind}', which a draft may not use (allowed: {', '.join(ALLOWED_OPS)}); "
                       "drafts never change status, remove, rename or undo")
            continue
        if kind == "set" and str(op.get("field")) in ("status", "card", "branch", "id"):
            out.append(f"op {i} sets {op.get('field')}::; drafts never write status, card, branch or id")
        if kind in ("add", "split"):
            kids = [op] if kind == "add" else [c for c in op.get("children") or [] if isinstance(c, dict)]
            for c in kids:
                f = c.get("fields") or {}
                bad = [k for k in ("status", "card", "branch") if isinstance(f, dict) and k in f]
                if bad:
                    out.append(f"op {i} gives a new task {', '.join(k + '::' for k in bad)}; drafts never write those")
                if isinstance(f, dict) and isinstance(f.get("id"), str):
                    added.add(f["id"])
        if kind == "move" and op.get("into"):
            out.append(f"op {i} moves a task into another plan; drafts stay inside this plan")
        # edits to done nodes: the node an op changes, the one that gains or loses a need, the parent a task goes under
        for key in {"set": ("node",), "desc": ("node",), "split": ("node",), "move": ("node",),
                    "link": ("from",), "unlink": ("from",), "add": ("parent",)}.get(kind, ()):
            n = existing(op.get(key))
            if n is not None and n.status in ov.LANDED:
                out.append(f"op {i} edits '{n.id}', which is already {n.status}; finished work is not edited by a draft")
    return out


def _dry_run(rel: str, ops: list[dict]) -> tuple[dict | None, str]:
    try:
        return svc.apply(rel, ops, dry_run=True, actor="planner-draft"), ""
    except KeyError as e:
        return None, f"an op is missing the field or task {e}"
    except Exception as e:  # noqa: BLE001 - OpError, Conflict, bad shapes: all go back to the planner in words
        return None, f"the ops do not apply: {type(e).__name__}: {e}"


def _screen(plan, rel: str, ops: list[dict], needs: bool = True) -> list[str]:
    """New file overlaps with open tasks, and new tasks with an empty needs:: (neither is in `plangraph check`)."""
    from .ops import Editor
    try:
        ed = Editor(svc.VAULT, rel, None)
        for op in ops:
            ed.apply(op)
    except Exception:  # noqa: BLE001 - the dry run already reported why
        return []
    after = ed.plan
    new = [n for nid, n in after.nodes.items() if nid not in plan.nodes]
    new_ids = {n.id for n in new}
    out: list[str] = []
    seen = {frozenset((c["a"], c["b"])) for c in analyse(plan).conflicts if c["kind"] == "hard"}
    for c in analyse(after).conflicts:
        if c["kind"] != "hard" or frozenset((c["a"], c["b"])) in seen or not ({c["a"], c["b"]} & new_ids):
            continue
        mine, other = (c["a"], c["b"]) if c["a"] in new_ids else (c["b"], c["a"])
        out.append(f"'{mine}' and the open task '{other}' both edit {', '.join(c['files'])} and neither needs the other, "
                   "so they could not be built at the same time: use other files, or add a needs:: between them")
    for n in new:
        if needs and n.kind == "task" and not n.children and not n.fl("needs") \
                and not any(after.nodes[a].fl("needs") for a in after.ancestors(n.id)):
            out.append(f"'{n.id}' has an empty needs::: name the task(s) whose output it builds on "
                       "(a probe, a decision, an earlier task)")
    return out


def _check(plan, rel: str, ops: list[dict], ignore: tuple = ()) -> tuple[list[str], dict | None]:
    """Every problem with `ops` as the plan stands, and the dry-run result when they applied. `ignore` lists
    check codes that are not problems for this caller (intake drops the code-shaped ones for a non-code plan)."""
    problems, _errors, _warnings, res = _check_parts(plan, rel, ops, ignore)
    return problems, res


def _check_parts(plan, rel: str, ops: list[dict], ignore: tuple = ()) \
        -> tuple[list[str], list[str], list[str], dict | None]:
    """Every problem with `ops` as the plan stands, plus the errors and the warnings apart, and the dry-run
    result when they applied. Errors are forbidden fields, ops that do not apply, the screen, and checks
    reported as errors; warnings are checks reported as warnings."""
    problems: list[str] = []
    errors: list[str] = []
    warnings: list[str] = []

    def add(text: str, severity: str = "error") -> None:
        problems.append(text)
        (warnings if severity == "warn" else errors).append(text)

    for p in _forbidden(plan, ops):
        add(p)
    if problems:
        return problems, errors, warnings, None            # don't dry-run what must not be written at all
    res, err = _dry_run(rel, ops)
    if err or res is None:
        add(err or "the ops do not apply")
        return problems, errors, warnings, None
    for c in (res.get("effects") or {}).get("new_check_details") or []:
        if c.get("severity") in ("error", "warn") and c.get("code") not in ignore:
            add(f"New check [{c['severity']}] {c.get('code')} on {c.get('node') or 'the plan'}: {c.get('msg')}",
                "warn" if c.get("severity") == "warn" else "error")
    for p in _screen(plan, rel, ops, needs="empty-needs" not in ignore):
        add(p)
    return problems, errors, warnings, res


def _repair_prompt(prompt: str, raw: str, problems: list[str]) -> str:
    return (prompt + "\n\nYOUR PREVIOUS ANSWER:\n" + raw.strip()[:12000]
            + "\n\nIT HAS THESE PROBLEMS:\n- " + "\n- ".join(problems)
            + "\n\nFix every problem and reply with the full corrected JSON list of ops only.")


# --------------------------------------------------------------------------------------------------- draft --
def draft(path: str, request: str, node: str | None = None, hint: str = "", runner: Runner | None = None) -> dict:
    """Ask the plan's planner profile for ops that do `request`. Writes nothing.

    Returns {ok, ops, diff, problems, raw, profile, attempts, base, preview, error?}. `ok` means ops came back
    and they apply (an empty list is fine: the plan already covers it); `problems` are what is still wrong
    after the one repair round; `base` is the plan's file hashes at draft time, for the accept step."""
    rel = svc._safe_rel(path)
    plan = load_plan(svc.VAULT, rel)
    profile = planner_profile(plan)
    out = {"ok": False, "ops": [], "diff": "", "problems": [], "raw": "", "profile": profile, "attempts": 0,
           "base": plan.file_hashes(), "preview": None}
    if node is not None and node not in plan.nodes:
        raise KeyError(node)
    if registry.load_profile(profile) is None:
        return {**out, "error": _missing_profile(profile)}
    prompt = build_prompt(plan, request, node, hint)

    best: dict | None = None
    q = prompt
    for attempt in (1, 2):
        try:
            raw = _ask(profile, q, runner)
        except (registry.HermesMissing, PlannerError) as e:
            return {**out, "attempts": attempt - 1, "error": str(e), **({"raw": best["raw"]} if best else {})}
        out["attempts"] = attempt
        ops, err = extract_ops(raw)
        if ops is None:
            problems, res, ops = [f"I could not read that as ops: {err}"], None, []
        elif ops:
            problems, res = _check(plan, rel, ops)
        else:
            problems, res = [], None
        cur = {"ops": ops, "raw": raw, "problems": problems, "preview": res,
               "diff": (res or {}).get("diff", ""), "applies": err == "" and (res is not None or not ops)}
        if best is None or (cur["applies"], -len(cur["problems"])) >= (best["applies"], -len(best["problems"])):
            best = cur
        if not problems:
            break
        q = _repair_prompt(prompt, raw, problems)
    assert best is not None
    out.update(ops=best["ops"], raw=best["raw"], problems=best["problems"], diff=best["diff"], preview=best["preview"])
    if best["applies"]:
        out["ok"] = True
    else:
        out["error"] = "The planner did not give ops that apply to this plan: " + "; ".join(best["problems"])[:600]
    return out


def breakdown_request(plan, nid: str) -> str:
    n = plan.nodes[nid]
    trail = " > ".join([plan.nodes[a].title for a in reversed(plan.ancestors(nid))] + [n.title])
    return "\n".join([
        f"Break the node `{nid}` down so that one AI coding worker can finish each piece in one sitting.",
        f"Where it sits: {trail}",
        f"Its size: {n.size or 'unset'}. Its code anchors: {', '.join(n.fl('code')) or 'none'}.",
        "Its acceptance lines: " + ("; ".join(n.fl("accept")) or "none"),
        f"Its description:\n{(n.desc or '').strip()[:1200] or '(none)'}", "",
        f"Answer with ONE `split` op on node `{nid}` with 2 to 5 children, each S or M with typed accept lines, the "
        "narrowest `code` anchors, and `needs` between children only where one truly needs another's output "
        "(children that can run in parallel must not share files). The children together cover the whole node and "
        "nothing beyond it. If the node is already small enough for one worker, reply `[]`."])


def placement_request(idea: str) -> str:
    return ("Place this idea in the plan as buildable tasks (and a decision node only if it hinges on an owner "
            f"choice).\n\nIDEA:\n{idea.strip()}")


def suggest_place(path: str, idea: str, hint: str = "", runner: Runner | None = None) -> dict:
    """A placement draft for a new idea: where it goes in the plan, as ops. Writes nothing."""
    if not idea.strip():
        raise ValueError("empty idea")
    return draft(path, placement_request(idea), None, hint, runner)


def _children(ops: list[dict], nid: str) -> list[dict]:
    kids = []
    for op in ops:
        if op.get("op") == "split" and op.get("node") == nid:
            raw = [c for c in op.get("children") or [] if isinstance(c, dict)]
        elif op.get("op") == "add" and op.get("parent") == nid:
            raw = [op]
        else:
            continue
        kids += [{"title": c.get("title", "Untitled"), "fields": c.get("fields") or {}, "desc": c.get("desc", "")} for c in raw]
    return kids


def suggest_split(path: str, nid: str, hint: str = "", runner: Runner | None = None) -> dict:
    """A breakdown draft for one node, in the shape the web split dialog, the CLI and the MCP tool read:
    {ok, verdict, reason, open_questions, coverage_note, problems, children, ops, preview, model, ...}."""
    plan = load_plan(svc.VAULT, svc._safe_rel(path))
    if nid not in plan.nodes:
        raise KeyError(nid)
    d = draft(path, breakdown_request(plan, nid), nid, hint, runner)
    if not d["ok"]:
        return {**d, "error": d.get("error") or "no draft"}
    reasons: list[str] = []
    for op in d["ops"]:
        r = str(op.get("reason") or "").strip()
        if r and r not in reasons:
            reasons.append(r)
    return {**d, "verdict": "split" if d["ops"] else "ready", "reason": "; ".join(reasons), "open_questions": [],
            "coverage_note": "", "children": _children(d["ops"], nid), "model": d["profile"], "usage": None}


def _validate(prop: dict, allowed: set[str], parent_code: list[str]) -> list[str]:
    """Shape rules for a proposed split (children count, ids, sizes, accept lines, anchors, sibling needs).
    Kept for callers of the old direct-model path; drafts are checked by `_check` now."""
    probs = []
    kids = prop.get("children") or []
    if prop.get("verdict") == "split" and not 2 <= len(kids) <= 6:
        probs.append(f"split needs 2-5 children, got {len(kids)}")
    ids = [c.get("id") for c in kids]
    if len(set(ids)) != len(ids):
        probs.append("child ids must be unique")
    for c in kids:
        t = c.get("title", "?")
        if not c.get("accept"):
            probs.append(f"'{t}' has no accept lines")
        if c.get("size") not in ("S", "M"):
            probs.append(f"'{t}' size must be S or M")
        for x in c.get("code") or []:
            if allowed and x not in allowed and not any(x.startswith(a.rstrip("/") + "/") for a in parent_code):
                probs.append(f"'{t}' anchor {x} is not in files_in_scope")
        for nd in c.get("needs") or []:
            if nd not in ids:
                probs.append(f"'{t}' needs {nd}, which is not a sibling id")
    return probs


def _run_survey(profile: str, query_file: Path, timeout: int, cwd: str | None = None) -> str:
    """The intake survey call: a research-only agent turn bounded by SURVEY_TURNS and `timeout`, run inside the repo."""
    return _run_hermes(profile, query_file, timeout, tools=SURVEY_TOOLS, max_turns=SURVEY_TURNS, cwd=cwd)
