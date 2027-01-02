"""plangraph's own settings: one schema, one file, every surface reads the same list.

The file is $XDG_CONFIG_HOME/plangraph/config.yaml (default ~/.config/plangraph/config.yaml; $PLANGRAPH_CONFIG
overrides the path). A value comes from, in order:
the environment variable named in its schema entry (servers and CI keep working), the file, the schema default.
`effective()` says which one won for every key, so the Settings screen can show "set by PLANGRAPH_PORT".

The schema is the only list of settings: the web Settings screen, `plangraph config`, the MCP tool and the docs
page are all generated from SCHEMA, so a new setting appears everywhere at once. Plan-level switches stay in each
plan's frontmatter (written through ops.py); the "plans" section here holds the defaults a plan gets when its
frontmatter doesn't say.

The roles a task can be built by are the `roles.list` rows: the builder plus the roles the owner adds. They are
read live by all_roles() on every call, so a role added while the app runs is used by the next task. A settings
file with no `roles.list` (one written before roles were editable) reads as the builder alone, carrying the
profile the legacy `roles.builder` key names.

Secrets never live here: model keys go straight to the agent (see adapters), and the access token stays an
environment variable.
"""
from __future__ import annotations

import os
from dataclasses import asdict, dataclass, field
from pathlib import Path

from . import paths, roles

DEFAULT_PLANS = "~/plangraph"
FIRST_RUN_SETUP = True         # the test suite turns this off so no test creates a folder in the real home

SECTIONS = {
    "general": "Where your plans and code live, and how the app is reached.",
    "roles": "Which agent profile does each job. The models those profiles run are set on the Agent page.",
    "plans": "What a plan gets when its own settings don't say.",
    "limits": "How long things may take and how much runs at once.",
    "advanced": "Paths and switches most people never touch.",
    "ui": "Remembered by the app itself.",
    "setup": "What the last `plangraph hermes setup --apply` was run with, so an update can run it the same way.",
}


@dataclass(frozen=True)
class Setting:
    key: str
    section: str
    label: str
    help: str
    type: str = "str"              # str | int | bool | choice | path | map (a flat name -> name table) | roles (role rows)
    default: object = ""
    env: str = ""                  # an environment variable that overrides the file
    choices: tuple = ()
    min: int | None = None
    max: int | None = None
    restart: bool = False          # takes effect after plangraph restarts
    secret: bool = False           # never shown, never written to the file
    hidden: bool = False           # kept in the file and the schema, but has no field on the Settings screen
    order: int = 0

    def public(self) -> dict:
        d = asdict(self)
        d["choices"] = list(self.choices)
        return d


def _s(*a, **k) -> Setting:
    return Setting(*a, **k)


SCHEMA: tuple[Setting, ...] = (
    # ---- general --------------------------------------------------------------------------------------------
    _s("vault", "general", "Plans folder", "The folder your plans live in, as plain markdown files. Any file with `type: plan` at the "
       "top is a plan. plangraph creates ~/plangraph on first run and puts an example plan in it. Already keep notes in Obsidian? "
       "Point this at that vault instead.", "path", DEFAULT_PLANS, "PLANGRAPH_VAULT", restart=True, order=1),
    _s("repos_root", "general", "Code folder", "Where new projects' repositories are created and looked for.", "path", "~/projects",
       "PLANGRAPH_REPOS_ROOT", order=2),
    _s("host", "general", "Listen address", "127.0.0.1 keeps the app on this machine. Anything else needs an access token "
       "(PLANGRAPH_TOKEN, kept out of this file).", "str", "127.0.0.1", "PLANGRAPH_HOST", restart=True, order=3),
    _s("port", "general", "Port", "The port the app answers on.", "int", 8470, "PLANGRAPH_PORT", min=1, max=65535, restart=True, order=4),
    _s("updates.check", "general", "Check for updates", "On: the app asks GitHub once a day whether a newer plangraph is out, "
       "and the home screen says so, quietly, when one is. Off: nothing leaves the machine unless you run "
       "`plangraph update --check` yourself.", "bool", False, order=5),
    _s("notify.target", "general", "Where the factory messages you", "Where the factory tells you a task is stuck: a channel "
       "like `telegram` or `discord:#ops`, or `off` to send nothing at all. Empty uses the home channel. A plan's own "
       "`notify:` line wins.", "str", "", order=6),
    _s("github.name", "general", "Your GitHub name", "The GitHub username you work on shared plans as. Empty asks "
       "`gh` who is signed in. Shared plans use it to tell you from the other people on the plan.", "str", "", order=7),
    # ---- roles ----------------------------------------------------------------------------------------------
    _s("roles.builder", "roles", "Builder", "Writes the code for each task.", "str", "builder", order=1),
    _s("roles.reviewer", "roles", "Reviewer", "Checks finished work before it lands. Best on a different model from the builder.",
       "str", "reviewer", order=2),
    _s("roles.reviewer_light", "roles", "Quick reviewer", "Reviews small, low-risk changes so the main reviewer isn't spent on them. "
       "Leave empty to send everything to the reviewer.", "str", "", order=3),
    _s("roles.planner", "roles", "Planner", "Suggests tasks and splits work.", "str", "planner", order=4),
    _s("roles.spec_writer", "roles", "Plan writer", "Writes a whole plan from a goal (New plan).", "str", "planner", order=5),
    _s("roles.researcher", "roles", "Researcher", "Answers read-only questions a task asks.", "str", "builder", order=6),
    # The roles a task can be built by, one row each: the builder plus the roles you add. Only build roles are
    # rows (planner, reviewer, quick reviewer, plan writer and researcher stay the fixed keys above), and the
    # builder is always one of them. The roles table in Settings > Who does what edits these through save_roles,
    # so this key has no field of its own on the Settings screen.
    _s("roles.list", "roles", "Roles you can add", "The roles a task can be built by, one row each: a name, a "
       "purpose, the carrier profile, how many of its tasks may run at once, the largest task it may take and "
       "whether it can see images. The builder is always one of them and cannot be removed.", "roles", [],
       hidden=True, order=7),
    # ---- plans ----------------------------------------------------------------------------------------------
    _s("plans.autonomy", "plans", "Autonomy", "auto: approved low-risk work lands by itself. shadow: decides but never lands. "
       "off: you decide everything.", "choice", "auto", choices=("auto", "shadow", "off"), order=1),
    _s("plans.flow", "plans", "Flow", "lane: each task keeps one card from build through review. "
       "old: one card per round.", "choice", "lane", choices=("lane", "old"), order=2),
    _s("plans.parallel", "plans", "Tasks at once", "How many tasks of one plan may build at the same time "
       "(only tasks that share no files).", "int", 1, min=1, max=32, order=3),
    _s("plans.max_rounds", "plans", "Review rounds", "How many times the reviewer may send a task back before it stops for you.",
       "int", 2, min=0, max=10, order=4),
    _s("plans.board", "plans", "Work board", "The Hermes Kanban board new plans send their tasks to. `default` is the board "
       "every Hermes install has.", "str", "default", order=6),
    _s("plans.ci_check", "plans", "Project checks", "auto: run the plain test, lint and typecheck steps of the repository's CI workflow \
before landing (installs, builds and scripts are skipped). off: no check unless the plan sets `ci_check:`.",
       "choice", "off", choices=("auto", "off"), order=5),
    # ---- limits ---------------------------------------------------------------------------------------------
    _s("limits.parallel_max", "limits", "Most tasks at once", "Upper bound on any plan's Tasks at once. Set it to what your "
       "model server can serve together.", "int", 8, min=1, max=64, order=1),
    _s("limits.task_timeout", "limits", "Agent task time limit", "Seconds an agent task (research, a look) may run.", "int", 900,
       "PLANGRAPH_TASK_TIMEOUT", min=30, max=86400, order=2),
    _s("limits.planner_timeout", "limits", "Planner time limit", "Seconds the planner may take for a suggestion.", "int", 900,
       "PLANGRAPH_PLANNER_TIMEOUT", min=30, max=86400, order=3),
    _s("limits.intake_timeout", "limits", "Plan writer time limit", "Seconds per model call while writing a new plan. A local model "
       "that thinks at length can need ten minutes or more.", "int", 900,
       "PLANGRAPH_INTAKE_TIMEOUT", min=30, max=3600, order=4),
    _s("limits.intake_survey_timeout", "limits", "Plan survey time limit", "Seconds the planner may spend reading the repo and the web before it writes a new plan.", "int", 180,
       "PLANGRAPH_INTAKE_SURVEY_TIMEOUT", min=30, max=3600, order=4.5),
    _s("limits.stall_minutes", "limits", "Stalled task limit", "Minutes a running task may change nothing in its "
       "worktree before it is stopped and re-sent.", "int", 30, "PLANGRAPH_STALL_MINUTES", min=1, max=1440, order=5),
    # ---- advanced -------------------------------------------------------------------------------------------
    _s("advanced.journal_dir", "advanced", "Journal folder", "Where plangraph records what happened. Empty means "
       "$XDG_DATA_HOME/plangraph/journal (default ~/.local/share/plangraph/journal).", "path", "", "PLANGRAPH_JOURNAL_DIR", restart=True, order=1),
    _s("advanced.runner", "advanced", "Run plans from the app", "On: while the app is open it also runs the factory loop, so finished "
       "tasks are checked, reviewed and landed without a second command. Off: run `plangraph factory run` yourself.",
       "bool", True, "PLANGRAPH_AUTOPILOT", order=2),
    _s("advanced.graphify", "advanced", "Code map command", "The graphify command that maps a repository. Empty means "
       "find it on PATH.", "str", "", "PLANGRAPH_GRAPHIFY", order=3),
    # ---- ui (what the app remembers; no field on the Settings screen) ---------------------------------------
    _s("ui.getting_started_dismissed", "ui", "Getting started dismissed", "The first-run checklist was skipped. It stays reachable from "
       "Settings > Getting started.", "bool", False, hidden=True, order=1),
    # ---- setup (written by `plangraph hermes setup --apply`; no field on the Settings screen) ------------------
    _s("setup.preset", "setup", "Setup preset", "The preset the last applied `plangraph hermes setup` used (local, cheap-api or "
       "subscription).", "str", "", hidden=True, order=1),
    _s("setup.names", "setup", "Setup profile names", "Which Hermes profile the last applied setup gave each role (builder, "
       "reviewer, planner).", "map", {}, hidden=True, order=2),
    _s("setup.at", "setup", "Setup time", "When the last applied `plangraph hermes setup` ran (ISO time).", "str", "",
       hidden=True, order=3),
    _s("advanced.kanban_url", "advanced", "Kanban link", "A web address for opening a card in your agent's Kanban.", "str", "",
       "PLANGRAPH_KANBAN_URL", order=4),
)
BY_KEY = {s.key: s for s in SCHEMA}


def _fresh(v):
    """A copy of a mutable default, so a caller that edits what it read cannot change the schema."""
    return dict(v) if isinstance(v, dict) else list(v) if isinstance(v, list) else v


def path() -> Path:
    env = os.environ.get("PLANGRAPH_CONFIG", "").strip()
    return Path(env).expanduser() if env else paths.config_dir() / "config.yaml"


def _read() -> dict:
    p = path()
    if not p.is_file():
        return {}
    import yaml
    try:
        d = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError):
        return {}
    return d if isinstance(d, dict) else {}


def _flat(d: dict, pre: str = "") -> dict:
    out = {}
    for k, v in d.items():
        kk = f"{pre}{k}"
        s = BY_KEY.get(kk)
        if isinstance(v, dict) and not (s and s.type == "map"):     # a map setting is one value, not a group
            out.update(_flat(v, kk + "."))
        else:
            out[kk] = v
    return out


def coerce(s: Setting, v):
    """The value as its type, or ValueError in plain words."""
    if v is None or v == "":
        if s.type in ("int",) and s.default not in ("", None):
            raise ValueError(f"{s.label} needs a number")
        if s.type == "map":
            return {}
        return "" if s.type in ("str", "path") else _fresh(s.default)
    if s.type == "int":
        try:
            n = int(str(v).strip())
        except ValueError:
            raise ValueError(f"{s.label} needs a whole number, not '{v}'") from None
        if s.min is not None and n < s.min or s.max is not None and n > s.max:
            raise ValueError(f"{s.label} must be between {s.min} and {s.max}")
        return n
    if s.type == "bool":
        if isinstance(v, bool):
            return v
        t = str(v).strip().lower()
        if t in ("1", "true", "yes", "on"):
            return True
        if t in ("0", "false", "no", "off"):
            return False
        raise ValueError(f"{s.label} is on or off, not '{v}'")
    if s.type == "map":
        if isinstance(v, str):
            import json
            try:
                v = json.loads(v)
            except ValueError:
                raise ValueError(f"{s.label} is a table like {{\"builder\": \"builder\"}}, not '{v}'") from None
        if not isinstance(v, dict):
            raise ValueError(f"{s.label} is a table of names, not '{v}'")
        out = {}
        for mk, mv in v.items():
            mk, mv = str(mk).strip(), str(mv if mv is not None else "").strip()
            if not mk or not mv or not all(c.isalnum() or c in "-_." for c in mk + mv):
                raise ValueError(f"{s.label}: names are letters, digits and - _ . ('{mk}': '{mv}')")
            out[mk] = mv
        return out
    if s.type == "roles":
        # A list of role rows. The rules live in roles.validate (the registry); this only gets the value into
        # the shape the file holds: plain data, so the list round-trips through YAML unchanged.
        import json
        if isinstance(v, str):                     # `plangraph config set roles.list '[...]'` and any other text surface
            try:
                v = json.loads(v)
            except ValueError:
                raise ValueError(f"{s.label} is a list of role rows, not '{v}'") from None
        if not isinstance(v, list):
            raise ValueError(f"{s.label} is a list of role rows, not '{v}'")
        rows = [roles.to_dict(r) for r in roles.validate(v)]      # roles.validate names the first bad row
        try:
            return json.loads(json.dumps(rows, allow_nan=False))
        except (TypeError, ValueError):
            raise ValueError(f"{s.label}: a row holds something that is not plain text, a number, true/false, "
                             "a list or a table") from None
    if s.type == "choice":
        t = str(v).strip().lower()
        if t not in s.choices:
            raise ValueError(f"{s.label} is one of: {', '.join(s.choices)}")
        return t
    t = str(v).strip()
    if s.key.startswith("roles.") and t and not all(c.isalnum() or c in "-_." for c in t):
        raise ValueError(f"{s.label}: a profile name is letters, digits and - _ .")
    return t


def effective() -> list[dict]:
    """Every setting with its value and where the value came from: env | file | default."""
    f = _flat(_read())
    out = []
    for s in SCHEMA:
        src, val = "default", _fresh(s.default)
        if s.key in f:
            try:
                val, src = coerce(s, f[s.key]), "file"
            except ValueError:
                src = "default"
        if s.env and os.environ.get(s.env, "") != "":
            try:
                val, src = coerce(s, os.environ[s.env]), "env"
            except ValueError:
                pass
        out.append({**s.public(), "value": val, "source": src})
    return out


def get(key: str):
    s = BY_KEY[key]
    if s.env and os.environ.get(s.env, "") != "":
        try:
            return coerce(s, os.environ[s.env])
        except ValueError:
            pass
    f = _flat(_read())
    if key in f:
        try:
            return coerce(s, f[key])
        except ValueError:
            pass
    return _fresh(s.default)


def plans_dir() -> Path:
    """THE plans folder. The CLI, `plangraph serve` and the MCP server all resolve it here: PLANGRAPH_VAULT (kept as the
    override name so existing setups work), then Settings > Plans folder, then ~/plangraph."""
    return Path(str(get("vault") or DEFAULT_PLANS)).expanduser()


def example_plan_path() -> Path:
    """The bundled example plan, inside the installed package, so it is there however the plans folder is set."""
    return Path(__file__).parent / "examples" / "first-plan.md"


_WARNED: set = set()          # one warning per process, however many entry points call ensure_plans_dir


def _is_source_checkout(d: Path) -> bool:
    """True when d is a checkout of plangraph itself: a pyproject.toml whose project name is plangraph."""
    try:
        text = (d / "pyproject.toml").read_text(encoding="utf-8")
    except OSError:
        return False
    import re
    sect = re.search(r"^\[project\]\s*$(.*?)(?=^\[|\Z)", text, re.M | re.S)
    m = re.search(r'^name\s*=\s*["\']([^"\']+)["\']', sect.group(1) if sect else "", re.M)
    return bool(m) and m.group(1).strip().lower() == "plangraph"


def _tilde(p: Path) -> str:
    s, home = str(p), str(Path.home())
    return "~" + s[len(home):] if s == home or s.startswith(home + os.sep) else s


def ensure_plans_dir() -> Path | None:
    """First run: make the default plans folder and, when it is empty, put the example plan in it. Returns the folder
    when it was created or filled. A folder the user chose (env or Settings) is never created for them: a typo there
    should be reported, not turned into an empty folder. An existing empty chosen folder is filled the same way."""
    if not FIRST_RUN_SETUP:
        return None
    src = {e["key"]: e["source"] for e in effective()}["vault"]
    d = plans_dir()
    if src == "default" and _is_source_checkout(d):
        # `git clone ... ~/plangraph` lands the repo where the default plans folder is: never write the example into it
        import sys
        if d in _WARNED:
            return None
        _WARNED.add(d)
        print(f"plangraph: {_tilde(d)} is the plangraph source checkout, not a plans folder, so no example plan was "
              "created there. Move the checkout elsewhere (e.g. ~/src/plangraph), or set the plans folder in "
              "Settings > General or with PLANGRAPH_VAULT=<folder>.", file=sys.stderr, flush=True)
        return None
    if src != "default" and not d.is_dir():
        return None
    created = src == "default" and not d.exists()
    try:
        if src == "default":
            d.mkdir(parents=True, exist_ok=True)
        if any(d.iterdir()):
            return d if created else None
        example = example_plan_path()
        if example.is_file():
            (d / "first-plan.md").write_text(example.read_text(encoding="utf-8"), encoding="utf-8")
    except OSError:
        return None
    return d


def role(name: str, plan_meta: dict | None = None, meta_key: str | None = None) -> str:
    """The profile for a role: the plan's own frontmatter wins, then Settings > Roles."""
    v = str((plan_meta or {}).get(meta_key or name) or "").strip()
    return v or str(get(f"roles.{name}") or BY_KEY[f"roles.{name}"].default)


# ---- the roles a task can be built by (the roles.list setting) -----------------------------------------------
# Settings > Who does what edits these rows through save_roles; every reader goes through all_roles(), which
# reads the file on every call. Nothing here is cached: a role added while the app runs is used by the next task.

BUILDER_PURPOSE = "Writes the code for each task."      # the words the roles.builder key already uses


def _legacy_role_rows() -> list[dict]:
    """The role list a settings file with no `roles.list` stands for: the builder alone.

    Only build roles are rows (the role-registry decision), so planner, reviewer, quick reviewer, plan writer
    and researcher stay the fixed keys above and are not rows. The builder row carries the profile
    `role("builder")` reads today, so a file written by the previous release reads as the same builder.
    """
    return [{"name": "builder", "purpose": BUILDER_PURPOSE, "carrier": {"kind": "hermes", "profile": role("builder")}}]


def all_roles() -> list[roles.Role]:
    """The roles a task can be built by, in row order: the builder plus the rows the owner added.

    Read live on every call, never cached, so a role saved while the app runs is used by the next task. An
    unset (or unreadable) `roles.list` falls back to the legacy keys (see _legacy_role_rows)."""
    return roles.validate(get("roles.list") or _legacy_role_rows())


def get_role(name: str) -> roles.Role | None:
    """The role called `name`, or None when there is no such role. Case and surrounding whitespace don't matter.

    Named get_role, not get: settings.get(key) is the settings reader every surface already calls."""
    want = str(name or "").strip().lower()
    return next((r for r in all_roles() if r.name == want), None)


def save_roles(rows: list[dict]) -> None:
    """Replace the role list with these rows. The whole list is validated first (roles.validate names the first
    bad row, and the builder must be one of them), so a list that does not pass is written nowhere."""
    save({"roles.list": rows})


def save(changes: dict) -> dict:
    """Validate and write. Empty string or None resets a key to its default (removes it from the file).
    All-or-nothing: one bad value writes nothing. Returns {changed: [{key, old, new}], restart: bool}."""
    errs, clean = [], {}
    for k, v in (changes or {}).items():
        s = BY_KEY.get(k)
        if s is None:
            errs.append(f"unknown setting '{k}'")
            continue
        if s.secret:
            errs.append(f"{s.label} isn't stored in plangraph's settings")
            continue
        if v is None or (v == "" and s.type != "str" and s.type != "path"):
            clean[k] = None
            continue
        try:
            clean[k] = coerce(s, v)
        except ValueError as e:
            errs.append(str(e))
    if errs:
        raise ValueError("; ".join(errs))
    before = {e["key"]: e["value"] for e in effective()}
    f = _flat(_read())
    for k, v in clean.items():
        if v is None or v == BY_KEY[k].default:
            f.pop(k, None)
        else:
            f[k] = v
    nested: dict = {}
    for k, v in sorted(f.items()):
        if k not in BY_KEY:        # keep keys a newer plangraph wrote
            pass
        cur = nested
        parts = k.split(".")
        for p in parts[:-1]:
            cur = cur.setdefault(p, {})
        cur[parts[-1]] = v
    import yaml
    p = path()
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(p.name + ".tmp")
    tmp.write_text("# plangraph settings. Edit here or in the app (Settings). Secrets don't belong in this file.\n"
                   + yaml.safe_dump(nested, sort_keys=False, allow_unicode=True), encoding="utf-8")
    os.replace(tmp, p)
    after = {e["key"]: e for e in effective()}
    changed = [{"key": k, "old": before[k], "new": after[k]["value"], "source": after[k]["source"]}
               for k in clean if before[k] != after[k]["value"]]
    shadowed = [k for k in clean if after[k]["source"] == "env"]
    return {"changed": changed, "restart": any(BY_KEY[c["key"]].restart for c in changed),
            "shadowed": shadowed, "path": str(p)}


@dataclass
class Schema:
    sections: dict = field(default_factory=lambda: dict(SECTIONS))

    def public(self) -> dict:
        return {"sections": [{"id": k, "help": v} for k, v in self.sections.items()], "path": str(path()),
                "settings": effective()}


def plan_defaults(repo: str = "") -> dict:
    """The frontmatter a NEW plan gets from Settings (Plans + Roles), as {key: value}. Applied once, at creation, by
    service.create_plan; a plan that exists is never touched, and a value the plan later sets itself wins.
    `workspace: worktrees:<branch>` (a git worktree per task, landed with a commit) is added only when `repo` is a git
    checkout, since the builders need one to work in."""
    out: dict = {"autonomy": get("plans.autonomy"), "flow": get("plans.flow"),
                 "board": str(get("plans.board") or "default"),
                 "assignee": role("builder"), "reviewer": role("reviewer")}
    light = str(get("roles.reviewer_light") or "").strip()
    if light:
        out["reviewer_light"] = light
    out.update(parallel=get("plans.parallel"), max_rounds=get("plans.max_rounds"))
    if str(get("plans.ci_check") or "").strip().lower() == "auto":      # off (the default) writes no ci_check line
        out["ci_check"] = "auto"
    base = _git_branch(repo)
    if base:
        out.update(workspace=f"worktrees:{base}", commit_on_accept="true")
    return out


def _git_branch(repo: str) -> str:
    """The branch a git checkout is on, '' when `repo` is empty, not a checkout, or detached."""
    r = str(repo or "").strip()
    if not r or not Path(r).expanduser().is_dir():
        return ""
    import subprocess
    try:
        p = subprocess.run(["git", "-C", str(Path(r).expanduser()), "symbolic-ref", "--short", "-q", "HEAD"],
                           capture_output=True, text=True, timeout=15)
    except (OSError, subprocess.SubprocessError):
        return ""
    if p.returncode != 0 or not p.stdout.strip():
        return ""
    try:   # a branch with no commit yet cannot have worktrees cut from it
        ok = subprocess.run(["git", "-C", str(Path(r).expanduser()), "rev-parse", "--verify", "-q", "HEAD"],
                            capture_output=True, text=True, timeout=15).returncode == 0
    except (OSError, subprocess.SubprocessError):
        ok = False
    return p.stdout.strip() if ok else ""
