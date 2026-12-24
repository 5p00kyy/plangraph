"""Worker registry: what each Hermes profile can actually run. Read-only.

Dispatch consults this BEFORE creating any card, so a card can't be assigned to a profile that doesn't
exist, pinned to a model/provider the profile can't run, told to load a skill it doesn't have, or put on
a board that doesn't exist. How many cards run at once is Hermes's call (`kanban.max_in_progress_per_profile`);
plangraph neither reads nor sets it.

Sources (nothing is written, no secret is read into the registry: urls and key names are never stored):
- profile `default`  -> `<HERMES>/config.yaml`, skills `<HERMES>/skills`
- profile `<name>`   -> `<HERMES>/profiles/<name>/config.yaml`, skills `<HERMES>/profiles/<name>/skills`
- boards             -> directories under `<HERMES>/kanban/boards` (not `_`-prefixed) plus `default`

Allowed (provider, model) pairs for a profile = its `model:` block (default + provider), `fallback_providers`,
every `providers:` / `custom_providers:` entry (its `model` and the keys of its `models`) and the targets of
`model.aliases`. A trailing context suffix such as `[1m]` is ignored when
comparing, so pinning `claude-opus-5-5` is fine for a profile that runs `claude-opus-5-5[1m]`.
"""
from __future__ import annotations

import ipaddress
import os
import re
import shutil
import subprocess
import time
import sys
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlparse

from . import overlays

HERMES: Path = overlays.HERMES  # tests monkeypatch this; HERMES_HOME env is honoured via overlays
REPO_SKILLS: Path = Path(__file__).resolve().parent / "hermes_assets" / "skills"  # skills shipped with plangraph (inside the package, so pip/pipx installs carry them)


MISSING_MESSAGE = ("Sending work to builders needs Hermes Agent (https://hermes-agent.nousresearch.com). "
                   "Planning, checks and the web view work without it.")


class HermesMissing(RuntimeError):
    """The `hermes` command is not installed. The message is plain enough to show a person as it is."""

    def __init__(self, message: str = MISSING_MESSAGE):
        super().__init__(message)


def add_hermes_to_path() -> None:
    """The Hermes installer puts `hermes` in ~/.local/bin and adds that to PATH only in the shell's rc file, so a
    plangraph started by systemd, a desktop launcher or cron would not find it. Add the folder when that is the case."""
    if shutil.which("hermes"):
        return
    for d in (Path.home() / ".local" / "bin", HERMES / "bin"):
        if (d / "hermes").is_file() and os.access(d / "hermes", os.X_OK):
            os.environ["PATH"] = f"{d}{os.pathsep}{os.environ.get('PATH', '')}"
            return


def hermes_available() -> bool:
    """True when the `hermes` command can be found on PATH (after add_hermes_to_path)."""
    add_hermes_to_path()
    return shutil.which("hermes") is not None


def require_hermes() -> None:
    """Raise HermesMissing (with the plain message) unless the `hermes` command can be found."""
    if not hermes_available():
        raise HermesMissing()


# ---- how old is too old ------------------------------------------------------------------------------
# The oldest Hermes Agent plangraph is tested with. doctor says so in plain words when the installed one is
# older; a warning only, nothing refuses to start over it.
HERMES_MIN = "1.0.0"

_HERMES_VERSION_RE = re.compile(r"^\s*(?:hermes\s+agent\s+)?(?:version\s+|v)?(\d+(?:\.\d+)*)", re.IGNORECASE)
_HERMES_VERSION: dict = {}        # hermes_version() is read once per process, like the gateway fix below


def hermes_version() -> str | None:
    """The version `hermes --version` reports ("1.0.0"), or None when the command fails, the binary is
    missing, or its first line holds no version. Read once per process and cached."""
    hit = _HERMES_VERSION.get("v")
    if hit is not None:
        return hit[0]
    ver: str | None = None
    try:
        r = _hermes("--version", timeout=15)
        if r.returncode == 0:
            lines = (r.stdout or "").splitlines()
            m = _HERMES_VERSION_RE.match(lines[0]) if lines else None
            ver = m.group(1) if m else None
    except (OSError, subprocess.SubprocessError):
        ver = None
    _HERMES_VERSION["v"] = (ver,)
    return ver


def _version_key(v: str) -> tuple[int, ...]:
    """"1.10.0" -> (1, 10, 0), so versions compare as numbers, not strings."""
    return tuple(int(p) for p in re.findall(r"\d+", v))


def _version_at_least(have: str, want: str) -> bool:
    """True when `have` is `want` or newer: 1.10.0 beats 1.9.0 and 1.0 beats 1.0.0."""
    a, b = _version_key(have), _version_key(want)
    n = max(len(a), len(b))
    return a + (0,) * (n - len(a)) >= b + (0,) * (n - len(b))


def repo_skills() -> set[str]:
    """Skills bundled in this repo (`hermes/skills/`). They are known skills: `plangraph hermes
    install` links them into worker profiles, so dispatch must not refuse them before that happens."""
    if not REPO_SKILLS.is_dir():
        return set()
    return {f.parent.name for f in REPO_SKILLS.rglob("SKILL.md")
            if not any(p.startswith(".") for p in f.relative_to(REPO_SKILLS).parts)}


def install_skills(profiles: list[str], write: bool = False) -> list[str]:
    """`plangraph hermes install`: symlink the repo-bundled skills into each worker profile's skills
    directory. Dry run by default; returns one line per action. Reads only, unless write=True."""
    if not REPO_SKILLS.is_dir():
        return [f"no skills shipped at {REPO_SKILLS}"]
    lines: list[str] = []
    for prof in profiles:
        dest = HERMES / "profiles" / prof / "skills" / "plangraph"
        for src in sorted(p for p in REPO_SKILLS.iterdir() if (p / "SKILL.md").is_file()):
            link = dest / src.name
            if link.is_symlink() and link.resolve() == src.resolve():
                lines.append(f"already linked: {link} -> {src}")
            elif write:
                dest.mkdir(parents=True, exist_ok=True)
                if link.is_symlink() or link.exists():
                    link.unlink()
                link.symlink_to(src)
                lines.append(f"linked: {link} -> {src}")
            else:
                lines.append(f"would link: {link} -> {src}")
    return lines


def _yaml(path: Path) -> dict:
    try:
        import yaml
    except ImportError as e:  # pragma: no cover
        raise RuntimeError("PyYAML is required to read Hermes profile configs (pip install pyyaml)") from e
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError):
        return {}
    return data if isinstance(data, dict) else {}


def _norm(model: str) -> str:
    return re.sub(r"\[[^\]]*\]$", "", (model or "").strip())


def _is_local(url: str) -> bool:
    host = urlparse(url if "//" in url else f"//{url}").hostname or ""
    if host in ("localhost",) or host.endswith((".local", ".lan", ".internal")):
        return True
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return False
    return ip.is_loopback or ip.is_private or ip.is_link_local


def _entries(cfg: dict) -> list[tuple[str, dict]]:
    """(provider name, entry) for `providers:` (mapping) and `custom_providers:` (list or mapping)."""
    out: list[tuple[str, dict]] = []
    for key in ("providers", "custom_providers"):
        v = cfg.get(key)
        items = v.items() if isinstance(v, dict) else [(None, d) for d in v] if isinstance(v, list) else []
        for k, d in items:
            if not isinstance(d, dict):
                continue
            out.append((str(k or d.get("name") or ""), d))
    return [(n, d) for n, d in out if n]


def _pair(spec) -> tuple[str, str] | None:
    """'provider/model...' string or {provider, model} mapping -> pair (provider may be '')."""
    if isinstance(spec, dict):
        m = _norm(str(spec.get("model") or spec.get("default") or ""))
        return (str(spec.get("provider") or ""), m) if m else None
    if isinstance(spec, str) and spec.strip():
        p, _, m = spec.strip().partition("/")
        return (p, _norm(m)) if m else ("", _norm(p))
    return None


def split_spec(value: str, providers: set[str] | None = None) -> tuple[str, str]:
    """('provider', 'model') for a model pin written as `model` or `provider/model`.

    A leading segment is only read as a provider when it is one of `providers` (pass the profile's own, plus
    any provider the plan names): model ids carry a vendor prefix, so `deepseek/deepseek-v4.1-flash` is a
    model on openrouter while `openrouter/z-ai/glm-5.3` is a pin. Splitting on the first `/` blindly turns
    the first into provider 'deepseek' and the model into 'deepseek-v4.1-flash': a card that can never run.
    """
    text = (value or "").strip().strip("`\"'")
    if not text:
        return "", ""
    head, sep, rest = text.partition("/")
    if sep and rest and providers and head in providers:
        return head, rest
    return "", text


@dataclass
class Profile:
    name: str
    home: Path
    model: str = ""
    provider: str = ""
    pairs: set = field(default_factory=set)       # {(provider, model)}; provider '' = any provider
    providers: set = field(default_factory=set)
    aliases: dict = field(default_factory=dict)   # alias -> (provider, model)

    def runs(self, model: str = "", provider: str = "") -> bool:
        model = _norm(model)
        if not model:
            return not provider or provider in self.providers
        if model in self.aliases and (not provider or self.aliases[model][0] == provider):
            return True
        if not provider and "/" in model:  # 'provider/model' spelling
            p, _, m = model.partition("/")
            if (p, m) in self.pairs:
                return True
        return any(m == model and (not provider or p in ("", provider)) for p, m in self.pairs)

    def skills(self) -> set[str]:
        out: set[str] = set()
        root = self.home / "skills"
        if not root.is_dir():
            return out
        # plangraph links its skills in as symlinks; rglob doesn't follow linked folders, so walk with followlinks
        found = [Path(d) / "SKILL.md" for d, _dirs, files in os.walk(root, followlinks=True) if "SKILL.md" in files]
        for f in found:
            rel = f.relative_to(root).parts
            if any(p.startswith(".") for p in rel):
                continue
            out.add(f.parent.name)
            try:
                head = f.read_text(encoding="utf-8", errors="replace")[:2000]
            except OSError:
                continue
            m = re.search(r"^name:\s*[\"']?([^\"'\n]+?)[\"']?\s*$", head, re.M)
            if m:
                out.add(m.group(1))
        return out


def _profile_dir(name: str) -> Path:
    return HERMES if name == "default" else HERMES / "profiles" / name


def profile_names() -> list[str]:
    names = ["default"] if (HERMES / "config.yaml").is_file() else []
    pdir = HERMES / "profiles"
    if pdir.is_dir():
        names += sorted(p.name for p in pdir.iterdir() if (p / "config.yaml").is_file())
    return names


def load_profile(name: str) -> Profile | None:
    home = _profile_dir(name)
    cfg_path = home / "config.yaml"
    if not re.fullmatch(r"[\w.-]+", name or "") or not cfg_path.is_file():
        return None
    cfg = _yaml(cfg_path)
    m = cfg.get("model") if isinstance(cfg.get("model"), dict) else {}
    p = Profile(name=name, home=home, model=_norm(str(m.get("default") or "")), provider=str(m.get("provider") or ""))
    if p.model:
        p.pairs.add((p.provider, p.model))
    if p.provider:
        p.providers.add(p.provider)
    entries = _entries(cfg)
    for pname, d in entries:
        p.providers.add(pname)
        if d.get("name"):
            p.providers.add(str(d["name"]))
        models = [d.get("model"), *(d["models"] if isinstance(d.get("models"), (dict, list)) else [])]
        for mod in models:
            if mod:
                p.pairs.add((pname, _norm(str(mod))))
    fb = cfg.get("fallback_providers")
    fb = fb if isinstance(fb, list) else []
    for spec in fb:
        pr = _pair(spec)
        if pr:
            p.pairs.add(pr)
            if pr[0]:
                p.providers.add(pr[0])
    aliases = m.get("aliases") if isinstance(m.get("aliases"), dict) else {}
    for alias, target in aliases.items():
        pr = _pair(target)
        if pr:
            p.aliases[_norm(str(alias))] = pr
            p.pairs.add(pr)
    return p


def boards() -> set[str]:
    out = {"default"}
    bdir = HERMES / "kanban" / "boards"
    if bdir.is_dir():
        out |= {b.name for b in bdir.iterdir() if b.is_dir() and not b.name.startswith("_")}
    return out


def models_for(profile: str) -> list[dict]:
    """[{provider, model}] the profile may be pinned to (provider '' = any). Empty for an unknown profile."""
    p = load_profile(profile)
    return [{"provider": a, "model": b} for a, b in sorted(p.pairs)] if p else []


def check(assignee: str, board: str = "", model: str = "", provider: str = "",
          skills: list[str] | None = None) -> list[str]:
    """Everything wrong with a would-be dispatch, as human-readable messages. Empty list = go."""
    errs: list[str] = []
    if board and board not in (bs := boards()):
        errs.append(f"unknown board '{board}' (boards: {', '.join(sorted(bs)) or 'none'})")
    p = load_profile(assignee)
    if p is None:
        errs.append(f"unknown assignee profile '{assignee}' (profiles: {', '.join(profile_names()) or 'none'})")
        return errs
    if (model or provider) and not p.runs(model, provider):
        pin = f"{provider}/{model}" if provider and model else (model or f"provider {provider}")
        have = ", ".join(sorted(f"{a}/{b}" if a else b for a, b in p.pairs)) or "none"
        errs.append(f"profile '{assignee}' can't run {pin} (it runs: {have})")
    if skills:
        have_skills = p.skills() | repo_skills()
        missing = [s for s in skills if s not in have_skills]
        if missing:
            errs.append(f"profile '{assignee}' has no skill(s): {', '.join(missing)}")
    return errs


# ------------------------------------------------------------------ doctor --
# `plangraph hermes doctor [plan]`: what is missing before a plan can run, in plain words, one fix hint per
# item. Read-only: it looks at the Hermes home, profiles, boards, skills, the gate plugin and the plan's own
# paths, and changes nothing. Each item is {id, state, say, fix}; state is ok | warn (runs, not as wished) | fix.
GATE_PLUGIN = "plangraph-gate"
# Hermes runs pre_tool_call plugins under plugins.hook_callback_timeout (default 30 s, max 600, fails closed) and the
# gate runs the plan's whole test suite, so the builder profile needs the maximum.
HOOK_TIMEOUT_KEY = "plugins.hook_callback_timeout"
HOOK_TIMEOUT_WANT = 600
ROLE_SKILLS = {"builder": ["plangraph-worker"], "reviewer": ["plangraph-review"], "planner": ["plangraph-planner"]}
STATES = ("fix", "warn", "ok")


# Bundled Hermes skills (seeded by Hermes, not shipped by plangraph) each role's kanban card needs. The review lane
# force-loads `sdlc-review` (hermes_cli/kanban_db_dispatch.py:2150, gateway/session_kanban.py:46); a missing one kills the
# worker with kanban_skills_unavailable (session_kanban.py:415). A builder card loads only the plan's own `skills:`
# (checked above); `hermes-agent` is the skill every Hermes system prompt points at.
ROLE_BUNDLED = {"builder": ["hermes-agent"], "reviewer": ["sdlc-review"], "planner": ["hermes-agent"]}


def seed_command(name: str) -> str:
    """The Hermes command that seeds the bundled skills into a profile (and lifts a --no-skills opt-out)."""
    return f"hermes -p {name} skills opt-in --sync"


def _hermes(*args: str, timeout: int = 120) -> subprocess.CompletedProcess:
    """Run the `hermes` command. Tests replace this with a fake."""
    return subprocess.run(["hermes", *args], capture_output=True, text=True, timeout=timeout, stdin=subprocess.DEVNULL)


def _git_config(key: str, repo: str | None = None) -> str:
    """A git setting as the builder would see it: in `repo` (local + global) or, without one, the global config. '' if unset."""
    cmd = ["git", "-C", repo, "config", "--get", key] if repo else ["git", "config", "--global", "--get", key]
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=15, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError):
        return ""
    return r.stdout.strip() if r.returncode == 0 else ""


GATEWAY_FIX_ANY = "hermes gateway install, or hermes gateway start if the service is already installed"
# `hermes gateway status` says the gateway is up although no gateway.pid names a live process yet: the few seconds after
# `hermes gateway install` (or a start) while the new gateway loads, before it writes its pid file.
GATEWAY_SERVICE_UP = "service-up"
_STATUS_RUNNING = re.compile(r"(?im)^\s*\u2713[^\n]*\bis running\b|\bgateway service is running\b")


def _gateway_fix() -> str:
    """The command that gets a gateway going: `install` on a fresh Hermes (no service yet; `start` fails with
    'Gateway service is not installed'), `start` once the service exists. Read from `hermes gateway status`,
    which can be slow, so it is given a short time and its answer is kept for a minute."""
    hit = _GATEWAY_FIX.get("v")
    if hit and time.monotonic() - hit[0] < 60:
        return hit[1]
    out = _gateway_fix_ask()
    # an unclear answer (timeout, odd output) is asked again next time, and so is "up": it lasts only seconds
    if out not in (GATEWAY_FIX_ANY, GATEWAY_SERVICE_UP):
        _GATEWAY_FIX["v"] = (time.monotonic(), out)
    return out


def gateway_service_up() -> bool:
    """True when Hermes says its gateway is running although no live gateway.pid names it yet (it is still loading).
    Asks `hermes gateway status` unless a stopped or missing service was seen in the last minute."""
    return _gateway_fix() == GATEWAY_SERVICE_UP


_GATEWAY_FIX: dict = {}
_SERVICE_UP: dict = {}          # "at": time.monotonic() when the service was first seen up with no gateway.pid yet
GATEWAY_STARTING_SECONDS = 120.0


def _gateway_fix_ask() -> str:
    try:
        r = _hermes("gateway", "status", timeout=10)
        text = (r.stdout or "") + (r.stderr or "")
    except (OSError, subprocess.SubprocessError):
        text = ""
    low = text.lower()
    if _STATUS_RUNNING.search(text):
        return GATEWAY_SERVICE_UP
    if "service is stopped" in low or "gateway start" in low:
        return "hermes gateway start"
    if "not installed" in low or "gateway install" in low:
        return "hermes gateway install"
    return GATEWAY_FIX_ANY


def _item(id: str, state: str, say: str, fix: str = "") -> dict:
    return {"id": id, "state": state, "say": say, "fix": fix if state != "ok" else ""}


def _hook_timeout(cfg: dict) -> float | None:
    """The profile's plugins.hook_callback_timeout as a number, or None when it is unset or not a number."""
    plugins = cfg.get("plugins") if isinstance(cfg, dict) else None
    v = plugins.get("hook_callback_timeout") if isinstance(plugins, dict) else None
    if isinstance(v, bool) or not isinstance(v, (int, float, str)):
        return None
    try:
        return float(v)
    except ValueError:
        return None


def _kanban_cfg() -> dict:
    k = _yaml(HERMES / "config.yaml").get("kanban")
    return k if isinstance(k, dict) else {}


def _pid_alive(pid: int) -> bool:
    """A live gateway process: the pid exists and (where /proc is readable) is a `gateway` command, so a
    recycled pid of something else does not count."""
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        pass
    except OSError:
        return False
    try:
        return b"gateway" in Path(f"/proc/{pid}/cmdline").read_bytes()
    except OSError:
        return True


def _gateway_pid(home: Path) -> int | None:
    import json
    try:
        raw = (home / "gateway.pid").read_text(encoding="utf-8").strip()
        pid = json.loads(raw)
        pid = pid.get("pid") if isinstance(pid, dict) else pid
        pid = int(pid)
    except (OSError, ValueError, TypeError):
        return None
    return pid if _pid_alive(pid) else None


def skill_installed(home: Path, name: str) -> bool:
    """True when `<home>/skills/**/<name>/SKILL.md` exists. Follows the symlinks `plangraph hermes install`
    makes (Path.rglob does not)."""
    root = home / "skills"
    for dirpath, dirs, files in os.walk(root, followlinks=True):
        dirs[:] = [d for d in dirs if not d.startswith(".")]
        if Path(dirpath).name == name and "SKILL.md" in files:
            return True
    return False


def _same_file(a: Path, b: Path) -> bool:
    try:
        return a.resolve() == b.resolve()
    except OSError:
        return a == b


def _dangling_link(home: Path, name: str) -> bool:
    """True when `<home>/skills/plangraph/<name>` is a symlink whose target is gone."""
    link = home / "skills" / "plangraph" / name
    return link.is_symlink() and not link.exists()


def _gate_python(env_file: Path) -> str | None:
    """The interpreter path `PLANGRAPH_GATE_PYTHON` names in a profile .env, or None when unset."""
    ln = _env_line(env_file, "PLANGRAPH_GATE_PYTHON")
    if not ln:
        return None
    val = ln.split("=", 1)[1].strip().strip("\"'")
    return val or None


def _gate_current(plug: Path) -> bool:
    """True when the installed gate files are byte-for-byte the ones this plangraph ships."""
    src = _gate_source()
    try:
        return all((plug / n).read_bytes() == (src / n).read_bytes() for n in ("__init__.py", "plugin.yaml"))
    except OSError:
        return False


def _plan_boards(vault: Path, skip: str) -> dict[str, list[str]]:
    """board -> vault paths of the other live plans that name it. The plan itself is skipped whether it was named
    relative to the vault or by absolute path, and a sample plan (`example: true`) never sends, so it holds no board.
    A shared plan's `board:` is read from this machine's local notes, never from the raw file."""
    from . import localnotes, model, shared
    out: dict[str, list[str]] = {}
    me = vault / skip
    for p in model.find_plans(vault):
        rel = p["path"]
        if rel == skip or p["superseded_by"] or _same_file(vault / rel, me):
            continue
        try:
            head = (vault / rel).read_text(encoding="utf-8")[:4000]
            meta, _ = model.split_frontmatter(head if head.count("---") >= 2 else head + "\n---")
        except OSError:
            continue
        if str(meta.get("example") or "").strip().lower() == "true":
            continue
        if shared.entry(rel) is not None:
            b = str(localnotes.load(rel)["meta"].get("board") or "").strip()
        else:
            b = str(meta.get("board") or "").strip()
        if b:
            out.setdefault(b, []).append(rel)
    return out


def _plan_wish(plan) -> int:
    """How many tasks at once the plan wants: `parallel:` in its frontmatter, else its widest wave."""
    raw = str((plan.meta or {}).get("parallel") or "").strip()
    if raw.isdigit() and int(raw) >= 1:
        return int(raw)
    from .analysis import analyse, owner_held
    try:
        an = analyse(plan)
    except Exception:
        return 0
    human = {"decision", "gate", "milestone"}
    return max((sum(1 for n in w["nodes"] if plan.nodes[n].kind not in human and not owner_held(plan.nodes[n].f("owner")))
                for w in an.waves), default=0)


def _graphify_version(exe: str) -> str:
    """`graphify --version` as one short line, or "" when it cannot be run or says nothing."""
    try:
        r = subprocess.run([exe, "--version"], capture_output=True, text=True, timeout=15)
    except (OSError, subprocess.SubprocessError):
        return ""
    return (r.stdout or r.stderr).strip().splitlines()[0][:80] if r.returncode == 0 and (r.stdout or r.stderr).strip() else ""


def _graphify_item(add) -> None:
    """graphify builds the code map behind the clash and risk checks, so plangraph cannot do without it: a
    missing one is a fix, not a hint. It is a dependency of plangraph, found in plangraph's own environment."""
    exe = overlays.graphify_bin()
    if overlays.graphify_installed():
        ver = _graphify_version(exe)
        add("graphify", "ok", f"graphify is installed ({ver or 'version unknown'}) at {exe}, so plangraph can map your code.")
    elif sys.version_info >= (3, 15):
        add("graphify", "fix", "graphify, which plangraph needs to map your code for clash and risk checks, does not support "
            f"Python {sys.version_info[0]}.{sys.version_info[1]} yet, so it was not installed with plangraph.",
            "install plangraph with Python 3.14 or older (for example `pipx install --python python3.14 plangraph`, "
            "the same way you installed it but with that Python)")
    else:
        add("graphify", "fix", "graphify, which plangraph needs to map your code for clash and risk checks, is missing "
            "from plangraph's environment, so the install is incomplete.",
            "reinstall plangraph the same way you installed it (for example `pipx reinstall plangraph`), "
            "or set PLANGRAPH_GRAPHIFY to a graphify you have")


def _screen_item(add, quick: bool) -> None:
    """Screen checks (`screen:` accept lines, `plangraph see`) need Node, Playwright and Chromium, which are not
    installed with plangraph. A warn, not a fix: a plan without `screen:` lines does not need them. The probe starts
    Node (up to 40 s), so quick mode only reads an answer that is already known."""
    from . import see
    key = os.environ.get("PLANGRAPH_PW_ROOT", "")
    if quick and key not in see._probe_cache:
        add("screen-checks", "ok", "Screen checks (Node, Playwright, Chromium) were not checked in quick mode.")
        return
    why = see.unavailable()
    if why is None:
        add("screen-checks", "ok", "Screen checks can run (Node, Playwright and Chromium are here).")
    else:
        add("screen-checks", "warn", f"Screen checks cannot run here: {why}. Only plans with `screen:` lines need them.",
            "install Node.js, then run `npm i playwright && npx playwright install chromium` in the folder "
            "PLANGRAPH_PW_ROOT points at (see the README)")


def doctor(plan: str | None = None, vault: Path | str | None = None, quick: bool = False) -> list[dict]:
    """Everything standing between this host (and, with `plan`, this plan) and a run, as plain-words items.
    `plan` is a vault-relative plan path; without it only the host is checked. `quick` runs no `hermes` command: a
    gateway that is down gets `hermes gateway install` (or the answer `hermes gateway status` gave last time) instead of
    asking which command applies, which can take many seconds. The Hermes version row obeys the same rule: it reads a
    version cached earlier in this process, or says the version was not checked — it never runs the command itself."""
    items: list[dict] = []
    add = lambda *a: items.append(_item(*a))
    kc = _kanban_cfg()
    meta: dict = {}
    loaded = None
    vault_p = Path(vault).expanduser() if vault else None

    # ---- the plan itself and the paths it names ---------------------------------------------------------
    if plan:
        from . import model
        if vault_p is None or not vault_p.is_dir():
            add("vault", "fix", f"The plans folder {vault_p} does not exist.", "set PLANGRAPH_VAULT (or Settings > Plans folder) to the folder that holds your plans")
        else:
            try:
                loaded = model.load_plan(vault_p, plan)
                meta = loaded.meta
                add("plan", "ok", f"The plan {plan} reads fine.")
            except (OSError, ValueError, KeyError) as e:
                add("plan", "fix", f"The plan {plan} can't be read: {e}", "check the path is relative to the plans folder, e.g. Projects/Name/Plan.md")
    lane = str(meta.get("flow") or "").strip().lower() == "lane"
    if meta:
        repo = str(meta.get("repo") or "").strip()
        if repo:
            rp = Path(repo).expanduser()
            add("repo", "ok" if rp.is_dir() else "fix",
                f"The plan's repo {repo} " + ("is there." if rp.is_dir() else "does not exist."),
                f"clone it to {repo}, or change `repo:` in the plan's frontmatter")
        ws = str(meta.get("workspace") or "").strip()
        if ws.startswith("dir:"):
            wp = Path(ws[4:].strip()).expanduser()
            add("workspace", "ok" if wp.is_dir() else "fix",
                f"The workspace {wp} " + ("is there." if wp.is_dir() else "does not exist."),
                f"create it (for a worktree: git -C <repo> worktree add {wp} -b <branch>) or change `workspace:`")

    # a node-level `repo::` points a lane's code:: and branch:: at another repo: that path must exist too
    if loaded is not None:
        plan_repo = str(meta.get("repo") or "").strip()
        seen: set[str] = set()
        for n in loaded.walk():
            r = str(n.f("repo") or "").strip()
            if not r or r == plan_repo or str(Path(r).expanduser()) in seen:
                continue
            rp = Path(r).expanduser()
            seen.add(str(rp))
            add("repo", "ok" if rp.is_dir() else "fix",
                f"The task repo {r} " + ("is there." if rp.is_dir() else "does not exist."),
                f"clone it to {r}, or change `repo::` on the task")

    # ---- the gateway: something has to hand cards to workers ---------------------------------------------
    if not hermes_available():
        add("hermes", "fix", "Hermes Agent is not installed, so nothing can run tasks.",
            "install Hermes Agent (https://hermes-agent.nousresearch.com)")
    else:
        add("hermes", "ok", "Hermes Agent is installed.")
    # ---- how old is too old: a warning only, nothing here refuses to start ---------------------------------
    # quick mode runs no hermes command (the getting-started quick read promises it): a version cached earlier in
    # this process is used, otherwise the row says the version was not checked, like the screen row does.
    if quick and "v" not in _HERMES_VERSION:
        add("hermes-version", "ok", "Hermes Agent version not checked in quick mode.")
    else:
        ver = hermes_version()
        if ver is not None and _version_at_least(ver, HERMES_MIN):
            add("hermes-version", "ok", f"Hermes Agent {ver} is new enough (plangraph needs {HERMES_MIN} or newer).")
        elif ver is not None:
            add("hermes-version", "warn",
                f"plangraph needs Hermes Agent {HERMES_MIN} or newer; this is {ver}: run hermes update",
                "hermes update")
        else:
            add("hermes-version", "warn", "could not read the Hermes version", "hermes update")
    _graphify_item(add)
    _screen_item(add, quick)
    pid = _gateway_pid(HERMES)
    fix = "" if pid is not None else (_GATEWAY_FIX.get("v") or (0, "hermes gateway install"))[1] if quick else _gateway_fix()
    if pid is None and fix == GATEWAY_SERVICE_UP:
        # the service is up and its gateway is still loading: starting, not missing, until it has had the starting time
        since = _SERVICE_UP.setdefault("at", time.monotonic())
        if time.monotonic() - since < GATEWAY_STARTING_SECONDS:
            items.append({**_item("gateway", "warn", "The Hermes gateway service is up and the gateway is still starting "
                                  "(that can take a minute after it is installed).", "wait a few seconds, then check again"),
                          "starting": True})
        else:
            add("gateway", "fix", "The Hermes gateway service is up but its gateway never finished starting.",
                "hermes gateway restart (hermes logs gateway shows what it says)")
    elif pid is None:
        _SERVICE_UP.clear()
        add("gateway", "fix", "No Hermes gateway is running, so tasks would sit in 'ready' and nobody would pick them up.", fix)
    elif kc.get("dispatch_in_gateway") is False:
        add("gateway", "fix", "The gateway is running but kanban.dispatch_in_gateway is off, so it won't hand tasks to builders.",
            "hermes config set kanban.dispatch_in_gateway true, then hermes gateway restart")
    else:
        _SERVICE_UP.clear()
        add("gateway", "ok", f"The gateway is running (pid {pid}) and handing out tasks.")

    # ---- Kanban settings the lane flow leans on ------------------------------------------------------------
    if kc.get("review_dispatch") is False:
        add("review_dispatch", "fix", "Review dispatch is off, so a task handed over for review would never get a reviewer.",
            "hermes config set kanban.review_dispatch true")
    else:
        add("review_dispatch", "ok", "Review dispatch is on: handed-over tasks go to the reviewer.")
    ad = kc.get("auto_decompose")
    if ad is None or ad is True:
        add("auto_decompose", "fix",
            "Auto-decompose is " + ("on" if ad else "at its default (on)") + ", so Hermes may split tasks the plan already broke down.",
            "hermes config set kanban.auto_decompose false")
    else:
        add("auto_decompose", "ok", "Auto-decompose is off: the plan's own breakdown is what runs.")

    # ---- git: the builder commits as someone ---------------------------------------------------------------
    grepo = str(meta.get("repo") or "").strip()
    grepo = grepo if grepo and Path(grepo).expanduser().is_dir() else None
    grepo = str(Path(grepo).expanduser()) if grepo else None
    gone_ = [k for k in ("user.name", "user.email") if not _git_config(k, grepo)]
    if gone_:
        cmds = {"user.name": 'git config --global user.name "Your Name"', "user.email": 'git config --global user.email "you@example.com"'}
        add("git-identity", "fix", f"git has no {' or '.join(gone_)}{' for ' + grepo if grepo else ''}, so the builder's commit would be refused.",
            " && ".join(cmds[k] for k in gone_))
    else:
        add("git-identity", "ok", "git knows who commits (user.name and user.email are set).")

    # ---- profiles: builder, reviewer, planner ---------------------------------------------------------------
    from . import settings as _st
    roles = {"builder": str(meta.get("assignee") or _st.role("builder")).strip() or "builder",
             "reviewer": str(meta.get("reviewer") or _st.role("reviewer")).strip() or "reviewer",
             "planner": str(meta.get("planner") or _st.role("planner")).strip() or "planner"}
    if lane and not str(meta.get("reviewer") or "").strip():
        add("reviewer-set", "fix", "The plan says flow: lane but names no reviewer, so a builder would review its own work.",
            "add `reviewer: <profile>` to the plan's frontmatter")
    profs: dict[str, Profile | None] = {}
    for role, name in roles.items():
        p = load_profile(name)
        profs[role] = p
        # a missing planner only stops the chat planner, not a run, so it is a warning
        bad = "warn" if role == "planner" else "fix"
        if p is None:
            add(f"profile-{role}", bad, f"There is no Hermes profile '{name}' for the {role}.",
                f"plangraph hermes setup --preset local --apply (or hermes profile create {name} --clone)")
        elif not p.model:
            add(f"profile-{role}", bad, f"The {role} profile '{name}' has no model set, so it can't start.",
                f"hermes -p {name} config set model.default <model>")
        else:
            add(f"profile-{role}", "ok", f"The {role} profile '{name}' exists and runs {p.model}.")
            kk = _provider_key_env(_yaml(p.home / "config.yaml"), p.provider) if p.provider else None
            if kk and not _env_has(p.home / ".env", kk):
                add(f"profile-key-{role}", bad, f"The {role} profile '{name}' reads its key from {kk}, but {kk} is not set in {p.home / '.env'}, "
                    "so every call to its model is refused.",
                    f"plangraph hermes setup --preset <preset> --apply copies it from your default profile, or add {kk} to {p.home / '.env'}")
    if roles["builder"] == roles["reviewer"]:
        add("reviewer-distinct", "fix", f"The builder and the reviewer are both '{roles['builder']}': it would review its own work.",
            "give the plan a different `reviewer:` profile")

    # ---- role personas: a profile still on Hermes's generic SOUL.md ----------------------------------------------
    from . import souls
    for role, name in roles.items():
        p = profs[role]
        if p is None:
            continue
        if souls.classify(p.home, role) == "hermes-default":
            add(f"soul-{role}", "warn", f"The {role} profile '{name}' has Hermes's generic persona, not the plangraph {role} persona.",
                "generic persona; run plangraph hermes setup --preset <preset> --apply")
        else:
            add(f"soul-{role}", "ok", f"The {role} profile '{name}' has its own persona (SOUL.md).")

    # ---- skills --------------------------------------------------------------------------------------------
    shipped = repo_skills()
    for role, name in roles.items():
        p = profs[role]
        if p is None:
            continue
        need = [s for s in ROLE_SKILLS[role] if s in shipped]
        if role == "builder":
            need += [s for s in _meta_skills(meta) if s not in need]
        gone = [s for s in need if not skill_installed(p.home, s)]
        bad = "warn" if role == "planner" else "fix"
        dangling = [s for s in gone if _dangling_link(p.home, s)]
        if dangling:
            add(f"skills-{role}", bad, f"The {role} profile '{name}' has skill link(s) that point nowhere ({', '.join(dangling)}): "
                "plangraph was moved or reinstalled (a new Python version does this too), so Hermes would kill every card that loads them.",
                f"plangraph hermes setup --preset <preset> --apply (re-links them)")
        elif gone:
            ours = [s for s in gone if s in shipped]
            fix = f"plangraph hermes install --profile {name} --write" if ours else f"install the skill(s) {', '.join(gone)} into profile '{name}'"
            add(f"skills-{role}", bad, f"The {role} profile '{name}' is missing skill(s): {', '.join(gone)}.", fix)
        elif need:
            add(f"skills-{role}", "ok", f"The {role} profile '{name}' has its skills ({', '.join(need)}).")

    # ---- Hermes's own bundled skills: a profile made by hand has none, and the review lane needs sdlc-review ------
    for role, name in roles.items():
        p = profs[role]
        if p is None:
            continue
        need = ROLE_BUNDLED[role]
        gone = [s for s in need if not skill_installed(p.home, s)]
        bad = "fix" if role == "reviewer" and (lane or not plan) else "warn"
        if gone:
            why = ("the review task would die with kanban_skills_unavailable" if role == "reviewer"
                   else "Hermes's own guidance is missing from it")
            add(f"skills-bundled-{role}", bad, f"The {role} profile '{name}' has none of Hermes's bundled skills ({', '.join(gone)}), so {why}.",
                seed_command(name))
        else:
            add(f"skills-bundled-{role}", "ok", f"The {role} profile '{name}' has Hermes's bundled skills ({', '.join(need)}).")

    # ---- the gate plugin, installed in the builder's profile ---------------------------------------------------
    b = profs["builder"]
    if b is not None:
        plug = b.home / "plugins" / GATE_PLUGIN
        cfg_plugins = _yaml(b.home / "config.yaml").get("plugins")
        enabled = GATE_PLUGIN in ((cfg_plugins or {}).get("enabled") or []) if isinstance(cfg_plugins, dict) else False
        here = (plug / "__init__.py").is_file() and ((plug / "plugin.yaml").is_file() or (plug / "plugin.yml").is_file())
        bad = "fix" if (lane or not plan) else "warn"
        src = REPO_SKILLS.parent / "plugins" / GATE_PLUGIN
        if not here:
            add("gate-plugin", bad, f"The gate plugin is not installed in the builder profile '{roles['builder']}', so hand-offs aren't checked.",
                f"plangraph hermes setup --preset <preset> --builder {roles['builder']} --apply "
                f"(installs and enables the gate in that profile)")
        elif not enabled:
            add("gate-plugin", bad, f"The gate plugin is installed for '{roles['builder']}' but not enabled, so it never runs.",
                f"hermes -p {roles['builder']} plugins enable {GATE_PLUGIN}")
        elif not _gate_current(plug):
            add("gate-plugin", "warn", f"The gate plugin in '{roles['builder']}' is from an older plangraph than the one you are running, "
                "so it may read verify's answer wrongly and veto or pass hand-offs it should not.",
                f"plangraph hermes setup --preset <preset> --builder {roles['builder']} --apply")
        else:
            add("gate-plugin", "ok", f"The gate plugin is installed, enabled and current for '{roles['builder']}'.")
        if here:
            ht = _hook_timeout(_yaml(b.home / "config.yaml"))
            fixline = (f"hermes -p {roles['builder']} config set {HOOK_TIMEOUT_KEY} {HOOK_TIMEOUT_WANT}, "
                       f"or plangraph hermes setup --preset <preset> --builder {roles['builder']} --apply")
            if ht is None or ht < 0:
                add("gate-timeout", bad, f"{HOOK_TIMEOUT_KEY} is not set for '{roles['builder']}', so Hermes gives the gate 30 s and "
                    "vetoes every hand-off while the plan's checks are still running.", fixline)
            elif 0 < ht < HOOK_TIMEOUT_WANT:
                add("gate-timeout", bad, f"{HOOK_TIMEOUT_KEY} is {ht:g} s for '{roles['builder']}', less than the {HOOK_TIMEOUT_WANT} s the "
                    "gate may need to run the plan's checks, so a long run is vetoed.", fixline)
            else:
                add("gate-timeout", "ok", f"Hermes gives the gate enough time for '{roles['builder']}' ({HOOK_TIMEOUT_KEY}).")

    if b is not None:
        gp = _gate_python(b.home / ".env")
        if gp is not None:
            if Path(gp).expanduser().is_file():
                add("gate-python", "ok", f"PLANGRAPH_GATE_PYTHON names {gp}, which is there.")
            else:
                add("gate-python", "fix", f"PLANGRAPH_GATE_PYTHON in {b.home / '.env'} names {gp}, which does not exist (plangraph moved or "
                    "was reinstalled elsewhere), so the gate cannot start and vetoes every hand-off.",
                    f"plangraph hermes setup --preset <preset> --builder {roles['builder']} --apply (it rewrites the path)")

    # ---- caps against what the plan wants ------------------------------------------------------------------------
    if loaded is not None:
        wish = _plan_wish(loaded)
        caps = []  # Hermes's own limits: the only concurrency cap there is
        per = kc.get("max_in_progress_per_profile")
        if isinstance(per, int) and not isinstance(per, bool) and per > 0:
            caps.append((per, f"Hermes allows {per} running tasks per profile", f"hermes config set kanban.max_in_progress_per_profile {wish}"))
        tot = kc.get("max_in_progress")
        if isinstance(tot, int) and not isinstance(tot, bool) and tot > 0:
            caps.append((tot, f"Hermes allows {tot} running tasks across all profiles", f"hermes config set kanban.max_in_progress {wish}"))
        tight = [c for c in caps if c[0] < wish]
        if tight:
            n, why, fix = min(tight, key=lambda c: c[0])
            add("caps", "warn", f"The plan can use {wish} builders at once but {why}, so only {n} will run together.", fix)
        elif wish and caps:
            n = min(c[0] for c in caps)
            add("caps", "ok", f"Hermes runs up to {n} tasks at once and the plan wants up to {wish}, so nothing waits on the cap.")
        elif wish:
            add("caps", "ok", f"The plan wants up to {wish} at once. Hermes sets no cap in its config, so it uses its own default "
                              "(`hermes config set kanban.max_in_progress_per_profile N` to choose).")

    # ---- one board per plan ------------------------------------------------------------------------------------------
    if loaded is not None:
        board = str(meta.get("board") or "").strip()
        if not board:
            # no `board:` line: Send falls back to Settings > Plans > Work board (default 'default', which every Hermes has)
            fallback = str(_st.get("plans.board") or "default").strip() or "default"
            if fallback in boards():
                add("board", "ok", f"The plan names no board, so tasks go to the '{fallback}' board (Settings > Plans > Work board).")
            else:
                add("board", "fix", f"The plan names no Kanban board and the default '{fallback}' does not exist, so there's nowhere to send tasks.",
                    f"hermes kanban boards create {fallback}, or add `board: <name>` to the plan's frontmatter")
        else:
            if board not in boards():
                add("board", "fix", f"The board '{board}' does not exist yet.", f"hermes kanban boards create {board}")
            else:
                add("board", "ok", f"The board '{board}' exists.")
            sharing = _plan_boards(vault_p, plan).get(board, [])
            if sharing:
                add("board-shared", "fix", f"The board '{board}' is also used by {', '.join(sharing)}: each plan needs its own board.",
                    f"give this plan its own board: hermes kanban boards create {board}-2, then set `board:` in the frontmatter")
            else:
                add("board-shared", "ok", f"No other plan uses the board '{board}'.")
    return items


def _meta_skills(meta: dict) -> list[str]:
    v = str((meta or {}).get("skills") or "").strip()
    if v.startswith("[") and v.endswith("]"):
        v = v[1:-1]
    return [x.strip().strip("\"'") for x in v.split(",") if x.strip()]


def render_doctor(items: list[dict]) -> str:
    """Plain words: what to fix first, then what to watch, then a one-line count of what is fine."""
    n = {s: sum(1 for i in items if i["state"] == s) for s in STATES}
    plural = lambda k: "" if k == 1 else "s"
    if n["fix"]:
        head = f"{n['fix']} thing{plural(n['fix'])} to fix before this can run" + (f", {n['warn']} to watch." if n["warn"] else ".")
    elif n["warn"]:
        head = f"Can run, {n['warn']} thing{plural(n['warn'])} to watch."
    else:
        head = "Ready to run: nothing to fix."
    lines = [head, ""]
    for state, tag in (("fix", "FIX"), ("warn", "WATCH")):
        for i in items:
            if i["state"] == state:
                lines.append(f"{tag}  {i['say']}")
                lines.append(f"      fix: {i['fix']}")
    if n["ok"]:
        lines.append("")
        lines += [f"ok   {i['say']}" for i in items if i["state"] == "ok"]
    return "\n".join(lines)


# ------------------------------------------------------------------- setup --
# `plangraph hermes setup --preset local|cheap-api|subscription`: create the builder / reviewer / planner
# profiles that are missing, link the shipped skills, install and enable the gate plugin in the builder, and give
# each new profile a model taken from what the user's own Hermes (the default profile's config.yaml) already has.
# Plan first, write only on apply=True. It never edits the default config, never writes a secret into config (a provider entry
# comes across as its url and the NAME of its key variable; the key line itself is copied, unseen, from the default
# profile's .env into the new profile's .env, mode 600), never overwrites a profile's existing model, and
# backs up any existing profile config it has to rewrite. Running it twice changes nothing the second time.
# Each action is {id, state, say, fix, done}: state do | ok | warn | todo (by hand) | problem; `done` is the
# past-tense line shown after an apply.
PRESETS = {
    "local": "all three roles run on your local model server",
    "cheap-api": "a cheap API model builds, a stronger API model reviews and plans",
    "subscription": "your default (subscription) model does every role",
}
SETUP_ROLES = ("builder", "reviewer", "planner")
_KNOWN_API_KEYS = {"openrouter": "OPENROUTER_API_KEY", "anthropic": "ANTHROPIC_API_KEY",
                   "openai": "OPENAI_API_KEY", "deepseek": "DEEPSEEK_API_KEY", "gemini": "GEMINI_API_KEY",
                   "google": "GEMINI_API_KEY", "xai": "XAI_API_KEY", "zai": "ZAI_API_KEY", "groq": "GROQ_API_KEY"}
_ENTRY_KEEP = ("name", "api", "base_url", "transport", "api_mode", "model", "models", "discover_models", "key_env")
# What `--preset cheap-api` uses per provider when the user's Hermes names no suitable model of its own. Builder: small,
# fast and cheap (well under $0.50 per million output tokens); reviewer and planner: a stronger model in the
# mid-priced tier (about $2 in / $10 out per million), never the flagship. OpenRouter prices checked 2026. A
# model the user's Hermes already names for the job (a provider entry, an alias or a fallback) beats the table;
# what merely happens to be their default model does not, because that is often the expensive one.
CHEAP_API = {
    "openrouter": {"builder": "deepseek/deepseek-v4.1-flash", "reviewer": "anthropic/claude-sonnet-5.5"},
    "anthropic": {"builder": "claude-haiku-5.5", "reviewer": "claude-sonnet-5.5"},
    "openai": {"builder": "gpt-5-mini", "reviewer": "gpt-5.4"},
}
_CHEAP = re.compile(r"flash|mini|haiku|lite|nano|small|fast|turbo|\bair\b", re.I)


def _act(id: str, state: str, say: str, fix: str = "", done: str = "") -> dict:
    return {"id": id, "state": state, "say": say, "fix": fix, "done": done or say}


def _url(d: dict) -> str:
    return str(d.get("base_url") or d.get("api") or "")


def _is_http(url: str) -> bool:
    return url.startswith(("http://", "https://"))


def _first_model(d: dict) -> str:
    if d.get("model"):
        return _norm(str(d["model"]))
    ms = d.get("models")
    return _norm(str(next(iter(ms), ""))) if isinstance(ms, (dict, list)) and ms else ""


def _clean_entry(name: str, d: dict) -> dict:
    """A provider entry as it may be copied to another profile: only known non-secret fields (the key's NAME, never its value)."""
    out = {k: d[k] for k in _ENTRY_KEEP if k in d}
    out.setdefault("name", name)
    return out


def _subscription(cfg: dict) -> dict | None:
    """The default `model:` as a spec when it runs on a subscription / CLI provider (no key, no url), else None."""
    m = cfg.get("model") if isinstance(cfg.get("model"), dict) else {}
    prov, mod = str(m.get("provider") or ""), _norm(str(m.get("default") or ""))
    if not prov or not mod:
        return None
    entry = dict(_entries(cfg)).get(prov, {})
    url = _url(entry) or str(m.get("base_url") or "")
    if _is_http(url) or prov.lower() in _KNOWN_API_KEYS:  # a server address or a known key-based provider: not a subscription
        return None
    extra = {k: m[k] for k in ("base_url", "api_mode") if m.get(k)} if not _is_http(str(m.get("base_url") or "")) else {}
    return {"provider": prov, "model": mod, "extra": extra, "entry": None}


LOCAL_MISSING = ("Your Hermes has no local model server configured (no provider with a localhost or LAN address).",
                 "tell plangraph where it is and it adds it for you: plangraph hermes setup --preset local "
                 "--base-url http://HOST:PORT/v1 --model MODEL_ID   (add --api-key-env VAR if the server needs a key; "
                 "or use Settings > Agent > Add a model provider)")


def _pick_models(preset: str, cfg: dict, added: dict | None = None) -> tuple[dict[str, dict] | None, list[str], tuple[str, str] | None]:
    """role -> {provider, model, extra, entry}, plus notes, or (None, [], (problem, fix)) when this Hermes has no fit.
    `added` is a provider this very run adds ({name, url, model, key_env}); the local preset then uses it."""
    entries = _entries(cfg)
    index = dict(entries)
    local_names = {n for n, d in entries if _url(d) and _is_local(_url(d))}
    sub = _subscription(cfg)

    def spec(provider: str, model: str, extra: dict | None = None) -> dict:
        d = index.get(provider)
        return {"provider": provider, "model": model, "extra": extra or {},
                "entry": _clean_entry(provider, d) if d is not None else None}

    if preset == "local" and added:
        entry = {"name": added["name"], "base_url": added["url"], "model": added["model"], "discover_models": True}
        if added.get("key_env"):
            entry["key_env"] = added["key_env"]
        s_ = {"provider": added["name"], "model": added["model"], "extra": {}, "entry": entry}
        return {r: s_ for r in SETUP_ROLES}, [], None
    if preset == "local":
        for n, d in entries:
            if n in local_names and _first_model(d):
                s = spec(n, _first_model(d))
                return {r: s for r in SETUP_ROLES}, [], None
        return None, [], LOCAL_MISSING
    if preset == "subscription":
        if sub is None:
            return None, [], ("Your default Hermes model is not on a subscription provider (it needs an API key or a server address), "
                              "so the subscription preset has nothing to copy.",
                              "use --preset cheap-api or --preset local, or set a subscription model as the default in Hermes")
        s = spec(sub["provider"], sub["model"], sub["extra"])
        return {r: s for r in SETUP_ROLES}, [], None
    # cheap-api: every API (provider, model) the user's Hermes names, in the order it names them
    cands: list[tuple[str, str, str]] = []

    def add(pair, source):
        if pair and pair[0] and pair[1] and pair[0] not in local_names and not (sub and pair[0] == sub["provider"]) \
                and pair[0] != "local" and all(pair != (c[0], c[1]) for c in cands):
            cands.append((pair[0], pair[1], source))
    m = cfg.get("model") if isinstance(cfg.get("model"), dict) else {}
    for target in (m.get("aliases") or {}).values() if isinstance(m.get("aliases"), dict) else []:
        add(_pair(target), "alias")
    for fb in cfg.get("fallback_providers") if isinstance(cfg.get("fallback_providers"), list) else []:
        add(_pair(fb), "fallback")
    for n, d in entries:
        for mod in [d.get("model"), *(d["models"] if isinstance(d.get("models"), (dict, list)) else [])]:
            if mod:
                add((n, _norm(str(mod))), "entry")
    if sub is None and m.get("provider") and m.get("default"):
        add((str(m["provider"]), _norm(str(m["default"]))), "default")
    if not cands:
        return None, [], ("Your Hermes names no API model to use: no alias, fallback or provider entry points at a hosted model.",
                          "add one (for example a provider under providers: in ~/.hermes/config.yaml, or an openrouter fallback), then run this again")
    tprov = next((c[0] for c in cands if c[0] in CHEAP_API), None)       # a provider the table knows
    cheap = [c for c in cands if _CHEAP.search(c[1])]
    # the user's default is not a choice they made for this job: with a table entry it gives way to it
    strong = [c for c in cands if not _CHEAP.search(c[1]) and not (c[2] == "default" and tprov)]
    rank = {"entry": 0, "default": 1, "fallback": 2, "alias": 3}
    t = CHEAP_API.get(tprov or "", {})
    if strong:
        rev = sorted(strong, key=lambda c: rank[c[2]])[0]
    elif t:
        rev = (tprov, t["reviewer"], "table")
    else:
        rev = (cheap[1:] or cheap)[0]
    if cheap:
        bld = cheap[0]
    elif t:
        bld = (tprov, t["builder"], "table")
    else:
        bld = ([c for c in strong if c != rev] or [rev])[0]
    notes = [] if (cheap or t) else ["none of your API models looks cheap (flash, mini, haiku, ...), so the builder gets "
                                     f"{bld[0]}/{bld[1]}"]
    return {"builder": spec(bld[0], bld[1]), "reviewer": spec(rev[0], rev[1]), "planner": spec(rev[0], rev[1])}, notes, None


def _append_env(path: Path, name: str, value: str) -> None:
    """Add NAME=value to a profile .env (created 0600 if missing); leaves existing lines alone."""
    path.parent.mkdir(parents=True, exist_ok=True)
    old = path.read_text(encoding="utf-8") if path.is_file() else ""
    sep = "" if (not old or old.endswith("\n")) else "\n"
    path.write_text(old + sep + f"{name}={value}\n", encoding="utf-8")
    os.chmod(path, 0o600)


def _set_env(path: Path, name: str, value: str) -> None:
    """Make NAME=value the one line for NAME in a profile .env (other lines untouched, file kept 0600)."""
    pat = re.compile(rf"\s*(export\s+)?{re.escape(name)}\s*=")
    lines = path.read_text(encoding="utf-8").splitlines() if path.is_file() else []
    out = [ln for ln in lines if not pat.match(ln)]
    out.append(f"{name}={value}")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(out) + "\n", encoding="utf-8")
    os.chmod(path, 0o600)


def _env_has(path: Path, name: str) -> bool:
    try:
        return any(re.match(rf"\s*(export\s+)?{re.escape(name)}\s*=\s*\S", ln) for ln in path.read_text(encoding="utf-8").splitlines())
    except OSError:
        return False


def _env_line(path: Path, name: str) -> str | None:
    """The raw `NAME=value` line of a .env file (last one wins), or None. The caller must never print it."""
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return None
    hit = [ln.strip() for ln in lines if re.match(rf"\s*(export\s+)?{re.escape(name)}\s*=\s*\S", ln)]
    return hit[-1] if hit else None


def _copy_env_keys(src: Path, dst: Path, names: list[str]) -> None:
    """Append the named lines of `src` to `dst` (created 0600; an existing file keeps its mode). Values are never shown."""
    lines = [ln for n in names if (ln := _env_line(src, n))]
    if not lines:
        return
    dst.parent.mkdir(parents=True, exist_ok=True)
    if dst.exists():
        old = dst.read_text(encoding="utf-8")
        with open(dst, "a", encoding="utf-8") as f:
            f.write(("" if not old or old.endswith("\n") else "\n") + "\n".join(lines) + "\n")
    else:
        fd = os.open(dst, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write("\n".join(lines) + "\n")


def _provider_key_env(cfg: dict, provider: str) -> str | None:
    """The NAME of the env variable the config's entry for `provider` reads its key from, if it names one."""
    for n, d in _entries(cfg):
        if (n == provider or d.get("name") == provider) and d.get("key_env"):
            return str(d["key_env"])
    return None


def _write_atomic(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".plangraph-tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def _backup_path(path: Path) -> Path:
    import time
    stamp = time.strftime("%Y%m%d-%H%M%S")
    n, cand = 0, path.with_name(f"{path.name}.bak-plangraph-{stamp}")
    while cand.exists():
        n += 1
        cand = path.with_name(f"{path.name}.bak-plangraph-{stamp}-{n}")
    return cand


def _is_checkout() -> bool:
    """True when plangraph runs from a source checkout (pyproject.toml above the package), not a pip/pipx install."""
    return (REPO_SKILLS.parent.parent.parent / "pyproject.toml").is_file()


def _gate_source() -> Path:
    return REPO_SKILLS.parent / "plugins" / GATE_PLUGIN


_PLAIN_KEY = re.compile(r"[\w-]+")


def _leaf_sets(old: dict, new: dict, prefix: str = "") -> list[tuple[str, str]] | None:
    """The `(dotted key, value text)` pairs `hermes config set` needs to turn `old` into `new`, or None when some change
    cannot be said that way (a removed key, an odd key name, an empty mapping, a string Hermes would read as a number,
    boolean or list, a list of anything but plain values)."""
    import json
    out: list[tuple[str, str]] = []
    if any(k not in new for k in old):
        return None
    for k, v in new.items():
        if not isinstance(k, str) or not _PLAIN_KEY.fullmatch(k):
            return None
        key = f"{prefix}{k}"
        if k in old and old[k] == v:
            continue
        if isinstance(v, dict):
            sub = _leaf_sets(old[k] if isinstance(old.get(k), dict) else {}, v, key + ".")
            if sub is None or (not v):
                return None
            out += sub
        elif isinstance(v, bool):
            out.append((key, "true" if v else "false"))
        elif isinstance(v, (int, float)):
            out.append((key, str(v)))
        elif isinstance(v, list):
            if not all(isinstance(x, (str, int, float, bool)) for x in v):
                return None
            out.append((key, json.dumps(v)))
        elif isinstance(v, str):
            low = v.strip().lower()
            if not v or v != v.strip() or low in ("true", "false", "null", "none", "yes", "no") or v[0] in "[{\"'" or _looks_numeric(v):
                return None
            out.append((key, v))
        else:
            return None
    return out


def _looks_numeric(v: str) -> bool:
    try:
        float(v)
        return True
    except ValueError:
        return False


def _set_via_hermes(s: dict, sets: list[tuple[str, str]]) -> bool:
    """Apply `sets` to the profile with `hermes -p NAME config set KEY VALUE`, then read the file back and check it holds
    `s['new']`. False (the caller rewrites the file) when hermes fails or the result differs."""
    for key, value in sets:
        try:
            if _hermes("-p", s["name"], "config", "set", key, value).returncode != 0:
                return False
        except (OSError, subprocess.SubprocessError):
            return False
    return _yaml(s["cfgp"]) == s["new"]


def looks_own(role: str, home: Path) -> bool:
    """True when the profile folder `home` exists, plangraph did not make or set it up, and it is already someone's own:
    it has a SOUL.md that is neither Hermes's default nor plangraph's, or skills that are not Hermes's bundled ones.
    A profile with plangraph's soul marker, gate plugin or skills folder is plangraph's (an earlier setup got there)."""
    from . import souls
    home = Path(home)
    if not home.is_dir() or (home / souls.MARKER).exists() or (home / "plugins" / GATE_PLUGIN).exists() \
            or (home / "skills" / "plangraph").exists():
        return False
    if souls.classify(home, role) == "edited":
        return True
    try:
        bundled = {ln.split(":", 1)[0].strip() for ln in (home / "skills" / ".bundled_manifest").read_text(encoding="utf-8").splitlines()}
    except OSError:
        return False        # nothing says which skills are Hermes's own, so none is called the user's
    for dirpath, dirs, files in os.walk(home / "skills", followlinks=True):
        dirs[:] = [d for d in dirs if not d.startswith(".")]
        if "SKILL.md" in files and Path(dirpath).name not in bundled:
            return True
    return False


def setup(preset: str, apply: bool = False, names: dict[str, str] | None = None, provider: dict | None = None) -> list[dict]:
    """Plan (and with apply=True, carry out) `plangraph hermes setup`. Returns the actions; nothing is written
    unless apply=True and no action is a problem. `provider` ({name, url, model, key}) is a model server the local
    preset should add to Hermes first (through the hermes CLI); `key` is handed to Hermes and never shown."""
    import copy
    import yaml
    if preset not in PRESETS:
        raise ValueError(f"unknown preset '{preset}' (choose: {', '.join(PRESETS)})")
    roles = {r: ((names or {}).get(r) or r) for r in SETUP_ROLES}
    acts: list[dict] = []
    writes: list = []          # [(key, fn)], run in order, a key only once
    problem = lambda say, fix: acts.append(_act("setup", "problem", say, fix))

    for r, n in roles.items():
        if not re.fullmatch(r"[\w.-]+", n) or n == "default":
            problem(f"'{n}' can't be the {r} profile name.", "pick a plain name (letters, digits, - _ .), not 'default'")
    if len(set(roles.values())) < len(roles):
        problem("The builder, reviewer and planner need different profile names.", "name them apart with --builder / --reviewer / --planner")
    if not (HERMES / "config.yaml").is_file():
        problem(f"No Hermes config found at {HERMES / 'config.yaml'}: setup takes its models from it.",
                "give Hermes a model first (`hermes model`), or set HERMES_HOME to your Hermes folder")
    src_gate = _gate_source()
    if not (src_gate / "__init__.py").is_file():
        problem(f"The gate plugin is missing from this plangraph install ({src_gate}).",
                "update your plangraph checkout" if _is_checkout()
                else "reinstall plangraph (pipx install --force plangraph, or from your clone: pipx install --force .)")
    if acts:
        return acts
    dcfg = _yaml(HERMES / "config.yaml")

    # ---- a model server to add first (--base-url / Settings) ---------------------------------------------------
    added = None
    if provider and preset != "local":
        problem("--base-url and --model only go with --preset local.", "drop them, or use --preset local")
        return acts
    if provider and preset == "local":
        from . import agent_config
        name = str(provider.get("name") or "local")
        if not provider.get("url"):
            problem("The local preset needs the server's address.", "pass --base-url http://HOST:PORT/v1")
            return acts
        if not provider.get("model"):
            problem("The local preset needs the model id to run.", "pass --model MODEL_ID (the id the server lists at /v1/models)")
            return acts
        try:
            steps = agent_config.plan_provider(name, provider["url"], provider["model"], provider.get("key") or "")
        except agent_config.ConfigError as e:
            problem(str(e), "check --base-url (http://HOST:PORT/v1) and --provider-name")
            return acts
        have = dict(_entries(dcfg)).get(name) or {}
        same = _url(have).rstrip("/") == agent_config._base_url(provider["url"]) and _norm(str(have.get("model") or "")) == provider["model"]
        if same and not provider.get("key"):
            acts.append(_act("provider", "ok", f"The provider '{name}' is already in Hermes at {_url(have)} running {provider['model']}."))
        else:
            pr = agent_config.probe(provider["url"], provider.get("key") or "")
            if pr["state"] in ("unreachable", "error") or (pr["state"] == "unauthorized" and provider.get("key")):
                problem(pr["say"], "start the server, or fix --base-url" + (" / the key" if provider.get("key") else ""))
                return acts
            say = f"add the model provider '{name}' to Hermes: {steps[0]['say'].split(' at ', 1)[1]}, model {provider['model']}" + \
                  (f"; hand the key to Hermes as {agent_config.key_env_name(name)}" if provider.get("key") else "")
            acts.append(_act("provider", "do", say, done=f"added the model provider '{name}' to Hermes ({_url({'base_url': pr['url']})})"))
            writes.append(("provider", lambda: agent_config.add_provider(name, provider["url"], provider["model"], provider.get("key") or "")))
        added = {"name": name, "url": agent_config._base_url(provider["url"]), "model": provider["model"],
                 "key_env": agent_config.key_env_name(name) if provider.get("key") else str(have.get("key_env") or "")}

    # ---- which profiles need a model, and which model ---------------------------------------------------------
    state: dict[str, dict] = {}
    for r, n in roles.items():
        home = _profile_dir(n)
        cfgp = home / "config.yaml"
        cfg = _yaml(cfgp) if cfgp.is_file() else {}
        m = cfg.get("model")
        mdl = _norm(str(m.get("default") or "")) if isinstance(m, dict) else _norm(str(m or ""))
        prov = str(m.get("provider") or "") if isinstance(m, dict) else ""
        state[r] = {"name": n, "home": home, "cfgp": cfgp, "cfg": cfg, "new": copy.deepcopy(cfg), "exists": cfgp.is_file(),
                    "model": mdl, "provider": prov, "set": None}
    for r, s in state.items():
        if looks_own(r, s["home"]):
            adds = f"its {GATE_PLUGIN} plugin and skills" if r == "builder" else "its skills"
            acts.append(_act(f"adopt-{r}", "warn",
                             f"{s['name']} already exists and looks like your own profile; plangraph will add {adds} to it.",
                             f"to keep it as it is and use a separate profile, run setup with --{r} plangraph-{r}"))
    key_copy: dict[str, list[str]] = {}   # role -> key variable NAMES to copy from the default profile's .env
    picks, notes = None, []
    if any(not s["model"] for s in state.values()):
        picks, notes, bad = _pick_models(preset, dcfg, added)
        if bad:
            problem(*bad)
            return acts
    for r, s in state.items():
        n, new = s["name"], s["new"]
        if s["model"]:
            acts.append(_act(f"profile-{r}", "ok", f"The {r} profile '{n}' already runs {s['model']}" + (f" on {s['provider']}" if s["provider"] else "") + " (kept)."))
            # a profile an earlier setup made without its key can't reach its model: bring the key over now
            kk = _provider_key_env(s["cfg"], s["provider"]) if s["provider"] else None
            if kk and not _env_has(s["home"] / ".env", kk) and _env_has(HERMES / ".env", kk):
                key_copy.setdefault(r, []).append(kk)
                acts.append(_act(f"key-{r}", "do", f"copy key {kk} into {n}/.env", done=f"copied key {kk} into {n}/.env"))
            continue
        pk = picks[r]
        model_block = {"default": pk["model"], "provider": pk["provider"], **pk["extra"]}
        new["model"] = model_block
        if pk["entry"] is not None:
            new.setdefault("providers", {})
            if not isinstance(new["providers"], dict):
                new["providers"] = {}
            new["providers"].setdefault(pk["provider"], pk["entry"])
        s["set"] = pk
        on = f"{pk['model']} on {pk['provider']}"
        if s["exists"]:
            acts.append(_act(f"profile-{r}", "do", f"set the model of the {r} profile '{n}' to {on} (it had none)",
                             done=f"set the model of the {r} profile '{n}' to {on}"))
        else:
            acts.append(_act(f"profile-{r}", "do", f"create profile '{n}' ({r}) running {on}", done=f"created profile '{n}' ({r}) running {on}"))
        key = (pk["entry"] or {}).get("key_env") if pk["entry"] else None
        if preset == "cheap-api":
            key = key or _KNOWN_API_KEYS.get(pk["provider"].lower())
        if key and not _env_has(s["home"] / ".env", key):
            if _env_has(HERMES / ".env", key) or (added and key == added.get("key_env") and provider.get("key")):
                key_copy.setdefault(r, []).append(key)
                acts.append(_act(f"key-{r}", "do", f"copy key {key} into {n}/.env", done=f"copied key {key} into {n}/.env"))
            else:
                acts.append(_act(f"key-{r}", "todo", f"Profile '{n}' needs {key} and it is not in {HERMES / '.env'} to copy: put it in {s['home'] / '.env'}.",
                                 f"echo '{key}=<your key>' >> {s['home'] / '.env'}"))
        elif not key and preset == "cheap-api":
            acts.append(_act(f"key-{r}", "todo", f"Profile '{n}' runs {pk['provider']}: give it that provider's API key.", f"hermes -p {n} setup"))
    if picks:
        for note in notes:
            acts.append(_act("models", "warn", note))
        models = {r: (s["model"] and (s["provider"], s["model"])) or (s["set"]["provider"], s["set"]["model"]) for r, s in state.items()}
        if models["builder"] == models["reviewer"]:
            acts.append(_act("reviewer-same", "warn",
                             f"The builder and the reviewer run the same model ({models['builder'][1]}), so the review is a second look from the same mind.",
                             f"for a sharper review: hermes -p {roles['reviewer']} config set model.default <other model>"))

    for r, names_ in key_copy.items():
        writes.append((f"env:{r}", lambda r=r, names_=names_: _copy_env_keys(HERMES / ".env", state[r]["home"] / ".env", names_)))

    # ---- skills: link what plangraph ships ----------------------------------------------------------------------
    shipped = sorted(p for p in REPO_SKILLS.iterdir() if (p / "SKILL.md").is_file()) if REPO_SKILLS.is_dir() else []
    for r, s in state.items():
        dest = s["home"] / "skills" / "plangraph"
        todo = []
        for src in shipped:
            link = dest / src.name
            if link.is_symlink() and link.resolve() == src.resolve() or (not link.is_symlink() and (link / "SKILL.md").is_file()):
                continue
            todo.append((link, src))
        if not shipped:
            continue
        if todo:
            names_ = ", ".join(src.name for _l, src in todo)
            acts.append(_act(f"skills-{r}", "do", f"link skills into '{s['name']}': {names_}", done=f"linked skills into '{s['name']}': {names_}"))

            def link_all(todo=todo, dest=dest):
                dest.mkdir(parents=True, exist_ok=True)
                for link, src in todo:
                    if link.is_symlink():
                        link.unlink()
                    link.symlink_to(src)
            writes.append((f"skills:{r}", link_all))
        else:
            acts.append(_act(f"skills-{r}", "ok", f"The {r} profile '{s['name']}' has the plangraph skills."))

    # ---- role personas: SOUL.md, written only when missing or Hermes's own default ---------------------------------
    from . import souls
    for r, s in state.items():
        act, writer = souls.plan(r, s["name"], s["home"])
        acts.append(act)
        if writer is not None:
            writes.append((f"soul:{r}", writer))

    # ---- Hermes's bundled skills ---------------------------------------------------------------------------------
    # plangraph writes these profiles itself, never through `hermes profile create`, and Hermes seeds its bundled
    # skills only on that path (hermes_cli/profile_provision.py:250 -> profiles.seed_profile_skills). Ask Hermes to
    # do it: `hermes -p NAME skills opt-in --sync` (also lifts a --no-skills marker, adds nothing that exists).
    for r, s in state.items():
        need = ROLE_BUNDLED[r]
        cmd = seed_command(s["name"])
        if all(skill_installed(s["home"], k) for k in need):
            acts.append(_act(f"skills-bundled-{r}", "ok", f"The {r} profile '{s['name']}' has Hermes's bundled skills ({', '.join(need)})."))
            continue
        what = f"seed Hermes's bundled skills into '{s['name']}' ({', '.join(need)}: {cmd})"
        if not hermes_available():
            acts.append(_act(f"skills-bundled-{r}", "todo", f"The {r} profile '{s['name']}' needs Hermes's bundled skills ({', '.join(need)}), and `hermes` is not on PATH.", cmd))
            continue
        a = _act(f"skills-bundled-{r}", "do", what, done=f"seeded Hermes's bundled skills into '{s['name']}'")
        acts.append(a)

        def seed(a=a, s=s, cmd=cmd, need=need):
            try:
                ok = _hermes("-p", s["name"], "skills", "opt-in", "--sync").returncode == 0
            except (OSError, subprocess.SubprocessError):
                ok = False
            if ok and all(skill_installed(s["home"], k) for k in need):
                return
            a.update(state="todo", say=f"Hermes would not seed its bundled skills into '{s['name']}' ({', '.join(need)} missing): the review lane needs them.", fix=cmd)
        writes.append((f"seed:{r}", seed))

    # ---- the gate plugin, in the builder only ------------------------------------------------------------------
    b = state["builder"]
    plug = b["home"] / "plugins" / GATE_PLUGIN
    want_yaml = (src_gate / "plugin.yaml").read_text(encoding="utf-8") if (src_gate / "plugin.yaml").is_file() else ""
    have_init = (plug / "__init__.py").read_text(encoding="utf-8") if (plug / "__init__.py").is_file() else None
    have_yaml = (plug / "plugin.yaml").read_text(encoding="utf-8") if (plug / "plugin.yaml").is_file() else None
    if have_init is None and have_yaml is None and not plug.exists():
        acts.append(_act("gate-plugin", "do", f"install the {GATE_PLUGIN} plugin into '{b['name']}'", done=f"installed the {GATE_PLUGIN} plugin into '{b['name']}'"))
    elif have_init != (src_gate / "__init__.py").read_text(encoding="utf-8") or have_yaml != want_yaml:
        acts.append(_act("gate-plugin", "do", f"update the {GATE_PLUGIN} plugin in '{b['name']}' (the installed copy differs)",
                         done=f"updated the {GATE_PLUGIN} plugin in '{b['name']}'"))
    else:
        acts.append(_act("gate-plugin", "ok", f"The {GATE_PLUGIN} plugin is installed in '{b['name']}' and current."))
    if acts[-1]["state"] == "do":
        def put_plugin():
            plug.mkdir(parents=True, exist_ok=True)
            _write_atomic(plug / "__init__.py", (src_gate / "__init__.py").read_text(encoding="utf-8"))
            _write_atomic(plug / "plugin.yaml", want_yaml)
        writes.append(("plugin", put_plugin))
    plugins = b["new"].get("plugins") if isinstance(b["new"].get("plugins"), dict) else {}
    enabled = list(plugins.get("enabled") or [])
    if GATE_PLUGIN in enabled and GATE_PLUGIN not in (plugins.get("disabled") or []):
        acts.append(_act("gate-enabled", "ok", f"The {GATE_PLUGIN} plugin is enabled for '{b['name']}'."))
    else:
        if GATE_PLUGIN not in enabled:
            enabled.append(GATE_PLUGIN)
        plugins = {**plugins, "enabled": enabled}
        if GATE_PLUGIN in (plugins.get("disabled") or []):
            plugins["disabled"] = [x for x in plugins["disabled"] if x != GATE_PLUGIN]
        b["new"]["plugins"] = plugins
        acts.append(_act("gate-enabled", "do", f"enable the {GATE_PLUGIN} plugin for '{b['name']}'", done=f"enabled the {GATE_PLUGIN} plugin for '{b['name']}'"))

    ht = _hook_timeout(b["new"])
    if ht is not None and (ht >= HOOK_TIMEOUT_WANT or ht == 0):
        acts.append(_act("gate-timeout", "ok", f"{HOOK_TIMEOUT_KEY} is already {ht:g} for '{b['name']}'."))
    else:
        b["new"]["plugins"] = {**(b["new"].get("plugins") if isinstance(b["new"].get("plugins"), dict) else {}),
                               "hook_callback_timeout": HOOK_TIMEOUT_WANT}
        acts.append(_act("gate-timeout", "do", f"set {HOOK_TIMEOUT_KEY} to {HOOK_TIMEOUT_WANT} for '{b['name']}' (Hermes gives plugins 30 s, the gate runs the plan's checks)",
                         done=f"set {HOOK_TIMEOUT_KEY} to {HOOK_TIMEOUT_WANT} for '{b['name']}'"))

    # ---- profile configs ------------------------------------------------------------------------------------------
    # A profile that already has a config.yaml is edited key by key with `hermes -p NAME config set`, which keeps the
    # user's comments and layout. Only when a key cannot be set that way (or `hermes` is missing, or it refuses) is the
    # file rewritten through yaml, which drops comments: that is said in the dry run and the original is kept as
    # config.yaml.bak-plangraph-<date>-<time>. A new profile's config is written whole.
    for r, s in state.items():
        if s["new"] == s["cfg"] and s["exists"]:
            continue
        sets = _leaf_sets(s["cfg"], s["new"]) if s["exists"] and hermes_available() else None
        if s["exists"] and sets is None:
            acts.append(_act(f"cfg-{r}", "do",
                             f"rewrite the config.yaml of '{s['name']}' as plain YAML (its comments are not kept; the original is saved as "
                             f"{s['cfgp'].name}.bak-plangraph-<date>-<time> next to it)",
                             done=f"rewrote the config.yaml of '{s['name']}' (comments are not kept; the original is saved next to it as {s['cfgp'].name}.bak-plangraph-*)"))

        def write_cfg(s=s, r=r, sets=sets):
            if sets is not None:
                if _set_via_hermes(s, sets):
                    return
                acts.append(_act(f"cfg-{r}", "warn", f"`hermes config set` would not take every change, so the config.yaml of '{s['name']}' was rewritten "
                                 f"as plain YAML: its comments are not kept, the original is saved next to it as {s['cfgp'].name}.bak-plangraph-*."))
            original = s["cfgp"].read_text(encoding="utf-8") if s["exists"] else ""
            text = yaml.safe_dump(s["new"], sort_keys=False, default_flow_style=False)
            if s["exists"]:
                _backup_path(s["cfgp"]).write_text(original, encoding="utf-8")
            else:
                text = f"# created by plangraph hermes setup --preset {preset}\n" + text
            _write_atomic(s["cfgp"], text)
        writes.insert(0, (f"cfg:{r}", write_cfg))

    # ---- things only the user can do (never done for them) ----------------------------------------------------------
    kc = _kanban_cfg()
    if kc.get("auto_decompose") is None or kc.get("auto_decompose") is True:
        acts.append(_act("auto_decompose", "todo", "Hermes may split tasks the plan already broke down (kanban.auto_decompose is on).",
                         "hermes config set kanban.auto_decompose false"))
    if kc.get("review_dispatch") is False:
        acts.append(_act("review_dispatch", "todo", "Review dispatch is off, so nothing would review a handed-over task.",
                         "hermes config set kanban.review_dispatch true"))
    repo_root = REPO_SKILLS.parent.parent.parent.resolve()
    checkout = _is_checkout()
    if not checkout:
        # Installed with pip/pipx: no checkout to put on PYTHONPATH. The gate runs `<python> -m plangraph.verify`,
        # so tell it which Python has plangraph (this one) and it needs nothing else.
        env_f = b["home"] / ".env"
        have_py = _gate_python(env_f)
        if have_py is None:
            acts.append(_act("gate-python", "do", f"tell the gate where plangraph is installed ({sys.executable}) in {env_f}",
                             done=f"told the gate where plangraph is installed ({sys.executable})"))
            writes.append(("gate-python", lambda env_f=env_f: _append_env(env_f, "PLANGRAPH_GATE_PYTHON", sys.executable)))
        elif not Path(have_py).expanduser().is_file():
            acts.append(_act("gate-python", "do", f"point the gate at the plangraph you are running ({sys.executable}): "
                             f"{have_py} in {env_f} no longer exists",
                             done=f"pointed the gate at {sys.executable} (it named {have_py}, which is gone)"))
            writes.append(("gate-python", lambda env_f=env_f: _set_env(env_f, "PLANGRAPH_GATE_PYTHON", sys.executable)))
    elif not _env_has(b["home"] / ".env", "PLANGRAPH_HOME"):
        acts.append(_act("plangraph-home", "todo", f"The gate does not know where your plangraph checkout is ({repo_root}), so it cannot import it.",
                         f"echo 'PLANGRAPH_HOME={repo_root}' >> {b['home'] / '.env'}"))

    if apply and not any(a["state"] == "problem" for a in acts):
        done: set[str] = set()
        for key, fn in writes:
            if key not in done:
                done.add(key)
                fn()
        _remember_setup(preset, roles, names)
    return acts


def _remember_setup(preset: str, roles: dict[str, str], asked: dict[str, str] | None) -> None:
    """Save what an applied setup ran with (Settings `setup.*`), so `plangraph update` can run it again the same way.
    A role this run named explicitly takes this run's profile; a role it left at its default keeps the profile an
    earlier run gave it (`--builder fastbuild` alone must not reset reviewer and planner to their defaults)."""
    import datetime
    from . import settings
    before = last_setup() or {}
    names = dict(before.get("names") or {})
    for r, n in roles.items():
        given = (asked or {}).get(r)
        if (given and given != r) or r not in names:
            names[r] = n
    if before.get("preset") == preset and before.get("names") == names:
        return          # an idempotent rerun rewrites nothing, not even the time
    settings.save({"setup.preset": preset, "setup.names": names,
                   "setup.at": datetime.datetime.now(datetime.timezone.utc).astimezone().isoformat(timespec="seconds")})


def last_setup() -> dict | None:
    """What the last applied `plangraph hermes setup` ran with: {preset, names: {role: profile}, at}, or None when
    setup has never been applied on this machine (or before plangraph remembered it)."""
    from . import settings
    preset = str(settings.get("setup.preset") or "")
    if not preset:
        return None
    return {"preset": preset, "names": dict(settings.get("setup.names") or {}), "at": str(settings.get("setup.at") or "")}


def render_setup(actions: list[dict], preset: str, apply: bool, plan_hint: str = "") -> str:
    """Plain words: what will be (or was) changed, what is already right, and what is left for the user."""
    do = [a for a in actions if a["state"] == "do"]
    probs = [a for a in actions if a["state"] == "problem"]
    head = f"plangraph hermes setup --preset {preset}: {PRESETS.get(preset, '')}"
    lines = [head]
    if probs:
        lines += ["", *(f"PROBLEM  {a['say']}\n         fix: {a['fix']}" for a in probs), "", "Nothing was changed."]
        return "\n".join(lines)
    if not apply:
        lines.append("Dry run: nothing is written. Add --apply to make these changes." if do else "Dry run: nothing is written.")
    lines.append("")
    if do:
        lines.append("Changes:" if not apply else "Done:")
        lines += [f"  {'+' if not apply else '✓'} {a['done'] if apply else a['say']}" for a in do]
    else:
        lines.append("Nothing to change: this Hermes is already set up for the preset.")
    for state, title in (("warn", "Worth knowing:"), ("todo", "Left for you (setup never does these):")):
        sel = [a for a in actions if a["state"] == state]
        if sel:
            lines += ["", title]
            for a in sel:
                lines.append(f"  - {a['say']}" + (f"\n      {a['fix']}" if a["fix"] else ""))
    ok = [a for a in actions if a["state"] == "ok"]
    if ok:
        lines += ["", *(f"ok   {a['say']}" for a in ok)]
    lines += ["", f"Then check a plan: plangraph hermes doctor {plan_hint or '<plan>'}"]
    return "\n".join(lines)
