"""The first-run checklist behind GET /api/getting-started.

Six steps, each ticked by a live check and never by a click. Five of them are read straight off the doctor
(`registry.doctor`, the code behind `plangraph hermes doctor`: Hermes, gateway, git identity, profiles, skills, gate
plugin). The gateway step comes before the provider step because the hosted provider form reads Hermes's provider
catalogue, and saves its key, through the gateway. The model-provider step reads Hermes's own config the way the doctor does, and the runner step asks the same
question `plangraph serve` asks at startup. Nothing here writes: no profile, no setting, no file. The result is kept a
few seconds so a screen that re-asks does not re-run the doctor; `refresh` ("Check again") skips the keep. Whether the
owner dismissed the panel is read fresh from plangraph's settings on every call, so it is never stale.

Each step is {id, title, ok, say, fix, action}: `say` is one plain sentence, `fix` the exact command to run when the
step is not ticked, `action` names a screen the app can open instead of a command (`settings:agent:add` opens
Settings > Agent and models with the Add a model provider form already open).
"""
from __future__ import annotations

import os
import threading
import time
from pathlib import Path

from . import registry
from . import service as svc
from . import settings

CACHE_SECONDS = 5.0
INSTALL_HERMES = "curl -fsSL https://hermes-agent.nousresearch.com/install.sh | bash"
DISMISSED = "ui.getting_started_dismissed"
# the doctor items that together mean "Hermes setup applied": profiles, their skills, Hermes's bundled skills, the gate
SETUP_ITEMS = ("profile-builder", "profile-reviewer", "profile-planner")
_lock = threading.Lock()
_kept: dict = {"at": 0.0, "steps": None}


def forget() -> None:
    """Drop the kept answer (tests, and anything that has just changed what the checks would see)."""
    with _lock:
        _kept.update(at=0.0, steps=None)


def _step(id: str, title: str, ok: bool, say: str, fix: str = "", action: str = "") -> dict:
    return {"id": id, "title": title, "ok": ok, "say": say, "fix": "" if ok else fix, "action": "" if ok else action}


def _has_key(name: str) -> bool:
    return bool(os.environ.get(name, "").strip()) or registry._env_has(registry.HERMES / ".env", name)


def _entry_usable(d: dict, name: str = "") -> bool:
    """A provider entry Hermes can call: it names a key that exists (in the environment or Hermes's .env) or holds one,
    or it is a server address with no key to find."""
    key_env = str(d.get("key_env") or "").strip() or ("" if registry._url(d) else registry._KNOWN_API_KEYS.get(name.lower(), ""))
    if key_env:
        return _has_key(key_env)
    if str(d.get("api_key") or "").strip():
        return True
    if registry._url(d) and not registry._is_local(registry._url(d)):
        return _hosted_keyed(name, d)       # a hosted address needs a key, filed under the name Hermes uses
    return bool(registry._url(d))


def _hosted_keyed(name: str, d: dict) -> bool:
    """A `providers:` entry at a hosted (non-local) address whose key is there: the one it names (`key_env`), one written
    in the entry, or, with none named, the one Hermes files a custom provider's key under (`HERMES_CUSTOM_<NAME>_API_KEY`,
    what Add a model provider writes) or the provider's usual variable."""
    url = registry._url(d)
    if not url or registry._is_local(url):
        return False
    if str(d.get("key_env") or "").strip():
        return _has_key(str(d["key_env"]).strip())
    if str(d.get("api_key") or "").strip():
        return True
    from .agent_config import key_env_name
    names = {name, str(d.get("name") or name)}
    return any(_has_key(k) for n in names for k in (key_env_name(n), registry._KNOWN_API_KEYS.get(n.lower(), "")) if k)


def _named_key(prov: str) -> str:
    """The variable holding a named known provider's key: its usual one, else the HERMES_CUSTOM_ one; '' when neither is set."""
    from .agent_config import key_env_name
    return next((k for k in (registry._KNOWN_API_KEYS.get(prov.lower(), ""), key_env_name(prov)) if k and _has_key(k)), "")


def _provider() -> dict:
    """A model Hermes can really run: a server added under `providers:`/`custom_providers:`, a key for a hosted
    provider, or a named sign-in provider. A fresh Hermes ships `model.default` set with `provider: auto` and no key at
    all, which runs nothing, so a model name alone does not tick this step."""
    cfg = registry._yaml(registry.HERMES / "config.yaml")
    m = cfg.get("model")
    model = str(m.get("default") or m.get("model") or "").strip() if isinstance(m, dict) else str(m or "").strip()
    prov = str(m.get("provider") or "").strip() if isinstance(m, dict) else ""
    title = "Model provider added"
    entries = registry._entries(cfg)
    usable = [n for n, d in entries if _entry_usable(d, n)]
    if usable:
        return _step("provider", title, True, f"Hermes has a model provider ({usable[0]}).")
    keyless = next(((n, d) for n, d in entries if n == prov or d.get("name") == prov), None) if prov else None
    if keyless:      # the default model sits on an entry whose key is missing: say which, never tick
        return _step("provider", title, False, f"Hermes is set to {keyless[0]}, but its key {keyless[1].get('key_env') or registry._KNOWN_API_KEYS.get(keyless[0].lower(), '')} is not set.",
                     action="settings:agent:add")
    none = _step("provider", title, False, "Hermes has no model provider yet, so no agent has a model to run. "
                 "Add your model server or a hosted provider's key.", action="settings:agent:add")
    low = prov.lower()
    if low in ("", "auto"):
        keyed = sorted({k for k in registry._KNOWN_API_KEYS.values() if _has_key(k)})
        if model and keyed:
            return _step("provider", title, True, f"Hermes runs {model}, with a key for it ({keyed[0]}).")
        return none
    if low in registry._KNOWN_API_KEYS:
        if _named_key(low):
            return _step("provider", title, True, f"Hermes runs {model or 'its default model'} on {prov}.")
        return _step("provider", title, False, f"Hermes is set to {prov}, but has no {registry._KNOWN_API_KEYS[low]} key yet.",
                     action="settings:agent:add")
    if model:  # a sign-in provider (subscription, OAuth): Hermes holds its own login, so trust the name
        return _step("provider", title, True, f"Hermes runs {model} on {prov}.")
    return none


PRESET_SAYS = {
    "local": "They will all use the model server you added.",
    "subscription": "They will all use the model Hermes already signs in with (your subscription).",
    "cheap-api": "They will use your hosted provider: a small fast model builds, a stronger one reviews.",
}


def _preset(cfg: dict) -> str:
    """The `hermes setup --preset` that fits the user's own default model: it is on a local server -> local; on a
    subscription / sign-in provider -> subscription; on a hosted provider with a key -> cheap-api. With no default
    provider, whatever Hermes has: a local server, then a hosted key, then a subscription."""
    entries = registry._entries(cfg)
    has_local = any(registry._url(d) and registry._is_local(registry._url(d)) for _, d in entries)
    raw = cfg.get("model")
    m: dict = raw if isinstance(raw, dict) else {}
    prov = str(m.get("provider") or "").strip()
    if prov.lower() in ("", "auto"):  # Hermes picks the provider from whichever key it finds
        if has_local:
            return "local"
        keyed = [p for p in registry.CHEAP_API if p in registry._KNOWN_API_KEYS and _has_key(registry._KNOWN_API_KEYS[p])]
        # a hosted entry under `providers:` with its key (however Hermes files it) is a hosted provider just the same
        hosted = any(_hosted_keyed(n, d) for n, d in entries)
        return "cheap-api" if keyed or hosted else "subscription"
    entry = next((d for n, d in entries if n == prov or d.get("name") == prov), None)
    url = registry._url(entry or {}) or str(m.get("base_url") or "")
    if url and registry._is_local(url):
        return "local"
    if registry._subscription(cfg):
        return "subscription"
    if prov.lower() in registry._KNOWN_API_KEYS or url:
        return "cheap-api"        # a hosted provider (a key, or a remote address)
    return "subscription"


def _own_profiles() -> list[str]:
    """Roles whose profile exists, was not made by plangraph and already holds the user's own persona or skills."""
    return [r for r in registry.SETUP_ROLES if registry.looks_own(r, registry._profile_dir(settings.role(r)))]


def _setup(items: dict[str, dict]) -> dict:
    """Profiles, their skills and the gate plugin, as the doctor sees them. Anything but `ok` counts: the doctor's
    'warn' (a planner that is missing) still means setup has not been applied."""
    title = "Hermes setup applied"
    names = {"gate-plugin": "gate plugin", "gate-timeout": "gate timeout"}
    gone: list[str] = []
    for id, it in items.items():
        if it["state"] == "ok":
            continue
        if id in SETUP_ITEMS:
            label = f"{id.split('-', 1)[1]} profile"
        elif id.startswith("profile-key-"):
            label = f"{id.rsplit('-', 1)[1]} profile key"
        elif id.startswith("skills-bundled-"):
            label = f"{id.rsplit('-', 1)[1]} bundled skills"
        elif id.startswith("skills-"):
            label = f"{id.split('-', 1)[1]} skills"
        elif id in names:
            label = names[id]
        else:
            continue
        if label not in gone:
            gone.append(label)
    # Hermes splits big tasks by itself unless told not to; setup leaves that switch to the owner, so the step says it
    ad = items.get("auto_decompose", {"state": "ok"})["state"] != "ok"
    off = "hermes config set kanban.auto_decompose false"
    if not gone and ad:
        return _step("setup", title, False, "The profiles are in place, but Hermes may still split tasks the plan already "
                     "broke down (kanban.auto_decompose is on).", off)
    if not gone:
        return _step("setup", title, True, "The builder, reviewer and planner profiles, their skills and the gate plugin are in place.")
    if not _provider()["ok"]:
        return _step("setup", title, False, "Add a model first (the step above); this step then shows the one command to run.",
                     action="settings:agent:add")
    cfg = registry._yaml(registry.HERMES / "config.yaml")
    preset = _preset(cfg)
    own = _own_profiles()
    cmd = f"plangraph hermes setup --preset {preset} --apply"
    follow: list[str] = []
    if own:      # keep the user's profiles as they are: plangraph's own go under plangraph-<role>, and Settings > Roles follows
        cmd = f"plangraph hermes setup --preset {preset} " + " ".join(f"--{r} plangraph-{r}" for r in own) + " --apply"
        follow = [f"plangraph config set roles.{r} plangraph-{r}" for r in own]
    mine = ", ".join(f"'{settings.role(r)}'" for r in own)
    head = (f"{mine} already exists and looks like your own profile, so this makes " + ", ".join(f"plangraph-{r}" for r in own)
            + " instead and leaves yours alone. It also creates the others that are missing. " if own else
            "Creates the builder, reviewer and planner in Hermes. ")
    return _step("setup", title, False,
                 f"{head}{PRESET_SAYS[preset]} Missing now: {', '.join(gone)}."
                 + (" The last command stops Hermes splitting tasks the plan already broke down." if ad and own else
                    " The second command stops Hermes splitting tasks the plan already broke down." if ad else ""),
                 " && ".join([cmd, *follow, *([off] if ad else [])]))


def _runner() -> dict:
    """Whether `plangraph serve` runs the factory loop (api.runner_on_serve), and if not, which switch says so."""
    from . import api
    title = "Runner on"
    if api.runner_on_serve():
        return _step("runner", title, True, "The app runs your plans while it is open.")
    row = next(e for e in settings.effective() if e["key"] == "advanced.runner")
    if row["source"] == "env":
        return _step("runner", title, False, f"{row['env']} switches the runner off, so finished tasks wait for you to run the loop. Restart plangraph serve after changing it.",
                     f"unset {row['env']}")
    if row["value"] is False:
        return _step("runner", title, False, "The runner is off in Settings, so finished tasks wait for you to run the loop. Restart plangraph serve after changing it.",
                     "plangraph config set advanced.runner true")
    if (Path(svc.VAULT) / ".plangraph-scratch").is_file():
        return _step("runner", title, False, "This plans folder is marked scratch, so the runner stays off here.", "")
    return _step("runner", title, False, "The runner is off.", "plangraph config set advanced.runner true")


def _gateway(g: dict, quick: bool, fresh: bool) -> dict:
    """Running means answering. The doctor ticks on the process being up, which is true for a minute or so after
    `hermes gateway install` while the hosted provider form still cannot reach it; this step asks the same question the
    form does, so the two agree. A quick read makes no call, so it keeps the process-only answer until the full one."""
    title = "Hermes gateway running"
    from . import agent_config
    if g.get("starting"):
        # the service is up and the gateway is still loading (no pid file yet): the form's words, and ask again soon
        st = agent_config.starting_state()
        return {**_step("gateway", title, False, st["say"]), "retry": st["retry"]}
    if g["state"] != "ok" or quick:
        return _step("gateway", title, g["state"] == "ok", g["say"], g["fix"])
    st = agent_config.gateway_answering(fresh)
    if st["up"] or "starting" not in st and "stalled" not in st:
        return _step("gateway", title, True, g["say"])
    step = _step("gateway", title, False, st["say"], st["fix"])
    if st.get("starting"):
        step["retry"] = st.get("retry", 4)       # the screen asks again by itself while this is set
    return step


def _compute(quick: bool = False, fresh: bool = False) -> list[dict]:
    items = {i["id"]: i for i in registry.doctor(None, svc.VAULT, quick=quick)}
    out: list[dict] = []
    h = items["hermes"]
    out.append(_step("hermes", "Hermes installed", h["state"] == "ok", h["say"], INSTALL_HERMES))
    # the gateway comes before the provider: the hosted provider form reads Hermes's catalogue and saves the key through it
    out.append(_gateway(items["gateway"], quick, fresh))
    out.append(_provider())
    out.append(_setup(items))
    i = items["git-identity"]
    out.append(_step("git", "Git name and email set", i["state"] == "ok", i["say"], i["fix"]))
    out.append(_runner())
    return out


def checklist(refresh: bool = False, quick: bool = False) -> dict:
    """{steps, all_ok, dismissed, checked_at, quick}. Read-only. `quick` reads files only and runs no `hermes` command
    (a stopped gateway then gets `hermes gateway install` until the full check says which command applies), so a screen can show the list at once and ask again, without
    `quick`, for the exact command; a kept full answer is used when there is one, a quick answer is never kept."""
    with _lock:
        fresh = _kept["steps"] is not None and not refresh and time.monotonic() - _kept["at"] < CACHE_SECONDS
        steps = _kept["steps"] if fresh else None
        at = _kept.get("wall", time.time())
    rough = False
    if refresh:
        registry._GATEWAY_FIX.clear()       # "Check again" asks Hermes which gateway command applies afresh
    if steps is None and quick:
        steps, at, rough = _compute(quick=True), time.time(), True
    elif steps is None:
        steps = _compute(fresh=refresh)
        at = time.time()
        with _lock:
            _kept.update(at=time.monotonic(), steps=steps, wall=at)
    return {"steps": steps, "all_ok": all(s["ok"] for s in steps), "dismissed": bool(settings.get(DISMISSED)), "checked_at": at,
            "quick": rough}
