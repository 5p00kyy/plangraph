"""The agent side of Settings: what the agent has, what plangraph wants, and making them match.

Plangraph says what it wants (the builder role runs model X on provider Y); an adapter reads what the agent
really has and makes it match. Only Hermes has an adapter so far; the four calls are the contract another agent
would implement:

    describe()            providers, models, and each role's profile with the model it runs and its health
    plan(changes)         the difference in plain words, nothing written
    apply(changes)        make it so, then describe() again
    test(role)            ask the role's profile to answer, report the real result

Hermes is read from its own files (registry.py already parses profiles) and, for the provider catalogue, from its
gateway (`model.options`), the same connection the chat panel uses. Writes go through the `hermes` command
(`profile create`, `config set`), never by editing Hermes's files by hand, so Hermes validates them.

Keys: `save_key` hands an API key to Hermes over the gateway (`model.save_key`) and forgets it; a hosted provider
Hermes keeps no key slot for (OpenRouter) is added the way a server is (`add_provider`). A key is never put on a
command line, in a log, the journal or a reply; the only place plangraph writes one is Hermes's own `.env` (0600),
for a provider it just added.
"""
from __future__ import annotations

import asyncio
import json
import os
import re
import shutil
import subprocess
import time

from . import journal, registry, settings

ROLES = ("builder", "reviewer", "reviewer_light", "planner", "spec_writer", "researcher")
ROLE_SKILL = {"builder": "plangraph-worker", "reviewer": "plangraph-review", "reviewer_light": "plangraph-review",
              "planner": "plangraph-planner", "spec_writer": "plangraph-planner"}
_NAME = re.compile(r"^[\w.-]+$")
_CACHE: dict = {}


class ConfigError(ValueError):
    pass


class GatewayRefused(ConfigError):
    """The Hermes gateway answered a call with an error; `code` is its code (4002 unknown provider, 4003 sign-in only...)."""
    def __init__(self, message: str, code: int | None = None):
        super().__init__(message)
        self.code = code


class GatewayNotAnswering(ConfigError):
    """The gateway process is up (its pid file is live) but its socket does not answer: refused, timed out, or the
    handshake failed. Right after `hermes gateway install` this is normal for up to a minute."""


# How long a gateway process that is up but silent counts as "starting" before the form says it is stuck.
STARTING_SECONDS = 120.0
RETRY_SECONDS = 4
_WAITING: dict = {}     # pid -> time.monotonic() when it was first seen up but not answering


# Hosted providers Hermes lists but keeps no key slot for in the gateway (`model.save_key` answers "unknown provider"):
# they are added like a server, at their own address. OpenRouter is the one that matters: Hermes finds its key by
# special-casing the name, and a `providers:` entry with the key under HERMES_CUSTOM_<NAME>_API_KEY runs just as well.
HOSTED_URLS = {"openrouter": "https://openrouter.ai/api/v1"}


def _hermes(*args: str, timeout: int = 60) -> subprocess.CompletedProcess:
    if not shutil.which("hermes"):
        raise ConfigError("Hermes isn't installed here (no `hermes` command on PATH)")
    return subprocess.run(["hermes", *args], capture_output=True, text=True, timeout=timeout, stdin=subprocess.DEVNULL)


# ---------------------------------------------------------------- providers --
def _gateway_call(method: str, params: dict, timeout: float = 30):
    from . import hermes_gateway as hg
    import websockets
    if registry._gateway_pid(registry.HERMES) is None:
        # no gateway process: `hermes gateway attach` would take its whole timeout to say so
        raise ConfigError("the Hermes gateway isn't running")

    async def go():
        g = hg.grant()
        async with websockets.connect(g["url"], subprotocols=g["protocols"] or None, max_size=32 * 2**20,
                                      open_timeout=15) as ws:
            await ws.send(json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": params}))
            while True:
                r = json.loads(await asyncio.wait_for(ws.recv(), timeout))
                if r.get("id") == 1:
                    if "error" in r:
                        err = r["error"] or {}
                        raise GatewayRefused(f"Hermes refused {method}: {err.get('message')}", err.get("code"))
                    return r.get("result")
    try:
        return asyncio.run(go())
    except ConfigError:
        raise           # the gateway answered, with an error: that is not "not answering"
    except Exception as e:  # noqa: BLE001 - attach failed, refused, timed out, handshake failed...
        raise GatewayNotAnswering(f"the Hermes gateway process is up but not answering ({type(e).__name__})") from None


def providers(refresh: bool = False) -> list[dict]:
    """Hermes's whole provider catalogue: [{id, name, models, ready, local, url?, source, user}]. `ready` is false for a
    provider with no key yet; the hosted form lists those so a key can be given, every other screen filters to the
    usable ones (ready, or user-defined). From the gateway's catalogue when it answers (cached 5 min), else from the
    default profile's config, which only lists what is already configured; see `gateway_state()` for which it was."""
    return _providers(refresh)[0]


def _key_route(slug: str, name: str, auth: str, key_env: str, user: bool) -> tuple[str, str]:
    """How the hosted form can give this catalogue provider a key, decided from the catalogue row before anyone types one:
    ("gateway", "") Hermes takes the key (`model.save_key`); ("server", "") Hermes has no slot for it but it is a hosted API
    plangraph knows the address of, so it is added like a server; ("", why) it cannot take a key here. `why` is Hermes's own
    reason when the provider signs in instead of taking a key. The row says `auth_type` and `key_env` only for a provider
    still without a key; one that already works carries neither and stays offered, to give it a new key."""
    if slug in HOSTED_URLS:
        return "server", ""
    if user:
        return "", ""                       # a server the user added: it has its own key
    if auth and auth != "api_key":
        return "", f"{name} uses {auth} auth: run `hermes model` to configure"
    if auth == "api_key" and not key_env:
        return "", ""                       # a name Hermes keeps no key for (custom, moa): the server form covers it
    return "gateway", ""


def gateway_state(refresh: bool = False) -> dict:
    """{up, say, fix}: whether the catalogue came from the gateway. Saving a hosted key goes through it, so when it is
    not answering the hosted form says why. Three failures are told apart: no gateway process (`fix` starts one), a
    process that is up but not answering yet (`starting: true`, no command, `retry` seconds), and one that has been
    silent for STARTING_SECONDS (`stalled: true`, `fix` restarts it)."""
    return _providers(refresh)[1]


def providers_and_state(refresh: bool = False) -> tuple[list[dict], dict]:
    """The catalogue and the gateway state from one check, so the two always agree. `refresh` never serves a kept answer."""
    return _providers(refresh)


def _gateway_down() -> dict:
    if not registry.hermes_available():
        return {"up": False, "say": "Hermes isn't installed here, so there is no provider list to pick from.",
                "fix": "curl -fsSL https://hermes-agent.nousresearch.com/install.sh | bash"}
    return {"up": False, "fix": "hermes gateway install",
            "say": "The Hermes gateway isn't running, so its list of hosted providers can't be read and a key can't be saved. "
                   "Run this in a terminal in a real login session (not a bare ssh command or a container with no service "
                   "manager), then press Check again. If the gateway is already installed, `hermes gateway start` starts it."}


def _gateway_trouble(e: Exception) -> dict:
    """What a failed gateway call means, in plain words: refused (it answered with an error), starting or stalled (the
    process is up but silent), or down (no process)."""
    if isinstance(e, GatewayRefused):
        return {"up": False, "fix": "", "say": f"The Hermes gateway is running but refused to list its providers ({e}). "
                "`hermes logs gateway` shows why."}
    pid = registry._gateway_pid(registry.HERMES)
    if pid is None and not registry.gateway_service_up():
        _WAITING.clear()
        return _gateway_down()
    # one wait for the whole start: the seconds before the new gateway writes its pid count, and carry over to its pid
    since = _WAITING.setdefault(pid or 0, _WAITING.get(0, time.monotonic()))
    return starting_state() if time.monotonic() - since < STARTING_SECONDS else stalled_state()


def starting_state() -> dict:
    """The gateway is up (or its service is) but not answering yet: no command, and the screen asks again by itself."""
    return {"up": False, "starting": True, "fix": "", "retry": RETRY_SECONDS,
            "say": "The Hermes gateway is starting. That can take a minute after it is installed. This checks "
                   "again by itself every few seconds."}


def stalled_state() -> dict:
    return {"up": False, "stalled": True, "fix": "hermes gateway restart",
            "say": "The Hermes gateway process is running but still isn't answering. Run this in a terminal, then press "
                   "Check again. If it keeps happening, `hermes logs gateway` shows what the gateway says."}


def gateway_answering(fresh: bool = False) -> dict:
    """The gateway state for Getting started: the process being up is not enough, it has to answer. `fresh` skips the
    kept answer (Check again) without asking Hermes to rebuild its catalogue."""
    return _providers(False, fresh)[1]


def _providers(refresh: bool, fresh: bool = False) -> tuple[list[dict], dict]:
    hit = _CACHE.get("providers")
    # a failure is kept 10 s, but never a "starting" one: the point of that answer is that the next ask sees the change
    if hit and not (refresh or fresh) and not hit[2].get("starting") and time.time() - hit[0] < (300 if hit[2]["up"] else 10):
        return hit[1], hit[2]
    out: list[dict] = []
    state: dict = {"up": True, "say": "", "fix": ""}
    try:
        res = _gateway_call("model.options", {"refresh": bool(refresh), "include_unconfigured": True}) or {}
        for p in res.get("providers") or []:
            url = p.get("api_url") or ""
            row = {"id": p["slug"], "name": p.get("name") or p["slug"], "models": list(p.get("models") or [])[:200],
                   "ready": bool(p.get("authenticated")), "local": bool(url) and registry._is_local(url),
                   "url": url if registry._is_local(url) else "", "source": p.get("source") or "",
                   "user": bool(p.get("is_user_defined"))}
            row["how"], row["why"] = _key_route(row["id"], row["name"], p.get("auth_type") or "", p.get("key_env") or "",
                                                row["user"])
            out.append(row)
    except Exception as e:  # noqa: BLE001 - gateway down, starting or old: fall back to the config file
        out = []
        state = _gateway_trouble(e)
        cfg = registry._yaml(registry.HERMES / "config.yaml")
        for n, d in registry._entries(cfg):
            url = registry._url(d)
            # `model` is usually also a key of `models`: list each model once, the default first
            models = list(dict.fromkeys(m for m in [d.get("model"), *(d.get("models") or [])] if isinstance(m, str)))
            out.append({"id": n, "name": str(d.get("name") or n), "models": models, "ready": True,
                        "local": registry._is_local(url), "url": url if registry._is_local(url) else "",
                        "source": "config", "user": True, "how": "", "why": ""})
    if state["up"]:
        _WAITING.clear()
    _CACHE["providers"] = (time.time(), out, state)
    return out, state


def key_env_name(provider: str) -> str:
    """The Hermes .env variable a custom provider's key lives in (Hermes's own naming, so `hermes` finds it)."""
    slug = re.sub(r"[^A-Z0-9]+", "_", provider.upper()).strip("_")
    return f"HERMES_CUSTOM_{slug}_API_KEY" if slug else "HERMES_CUSTOM_API_KEY"


def _scrub(text: str, key: str = "") -> str:
    return text.replace(key, "***") if key and len(key) >= 4 else text


def _base_url(url: str) -> str:
    """The address as Hermes wants it: no trailing slash; a bare host gets /v1 (llama.cpp, Ollama, vLLM all serve there)."""
    from urllib.parse import urlparse
    url = (url or "").strip().rstrip("/")
    if not re.match(r"^https?://", url):
        raise ConfigError("the server address starts with http:// or https://")
    if urlparse(url).path in ("", "/"):
        url += "/v1"
    return url


def probe(url: str, key: str = "", timeout: float = 8) -> dict:
    """Ask a server's /models list, with the key when given. Returns {ok, state, say, models, url} where state is
    reachable | unauthorized | unreachable | error. Read-only; the key goes in one header and nowhere else."""
    import urllib.error
    import urllib.request
    try:
        url = _base_url(url)
    except ConfigError as e:
        return {"ok": False, "state": "unreachable", "say": str(e), "models": [], "url": url}
    req = urllib.request.Request(url + "/models", headers={"Authorization": f"Bearer {key}"} if key else {})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            data = json.load(r)
        models = [m.get("id") for m in (data.get("data") or []) if isinstance(m, dict) and m.get("id")]
        n = len(models)
        return {"ok": True, "state": "reachable", "models": models, "url": url,
                "say": f"Reachable: {url} lists {n} model{'' if n == 1 else 's'}."}
    except urllib.error.HTTPError as e:
        if e.code in (401, 403):
            say = (f"The server rejected that key ({e.code}). Check it, or leave the key empty if the server needs none."
                   if key else f"The server answered {e.code}: it wants an API key. Add one and test again.")
            return {"ok": False, "state": "unauthorized", "say": say, "models": [], "url": url}
        return {"ok": False, "state": "error", "models": [], "url": url,
                "say": f"{url} answered {e.code}; is that the right address?"}
    except Exception as e:  # noqa: BLE001 - refused, DNS, timeout, not JSON...
        return {"ok": False, "state": "unreachable", "models": [], "url": url,
                "say": f"nothing answered at {url} ({type(e).__name__}); is the server running and reachable from here?"}


def plan_provider(name: str, url: str, model: str = "", key: str = "") -> list[dict]:
    """What add_provider will do, in plain words. Writes nothing and makes no request."""
    name = (name or "").strip()
    if not _NAME.match(name):
        raise ConfigError("a provider name is letters, digits and - _ .")
    url = _base_url(url)
    steps = [{"do": "provider", "say": f"add the provider '{name}' to Hermes at {url}"},
             {"do": "model", "say": f"set {model} as its default model" if model else "set the first model the server lists as its default model"}]
    if key:
        steps.append({"do": "key", "say": f"hand your key to Hermes as {key_env_name(name)} in Hermes's own .env"})
    return steps


def add_provider(name: str, url: str, model: str = "", key: str = "") -> dict:
    """Add an OpenAI-compatible server (llama.cpp, vLLM, Ollama, LM Studio, a hosted API...) to Hermes as a provider,
    through `hermes config set`. The server is asked first, so a typo or a wrong key is caught here, not at the first
    build. The key is handed to Hermes (its .env) and is never stored, journaled, logged or returned by plangraph."""
    steps = plan_provider(name, url, model, key)
    name, key = name.strip(), (key or "").strip()
    if key:
        _check_key(key_env_name(name), key)
    pr = probe(url, key)
    if pr["state"] in ("unreachable", "error") or (pr["state"] == "unauthorized" and key):
        raise ConfigError(pr["say"])
    found = pr["models"]
    model = (model or "").strip() or (found[0] if found else "")
    if not model:
        raise ConfigError("the server wouldn't list its models without a key: type the model id")
    base = pr["url"]
    sets = [(f"providers.{name}.base_url", base), (f"providers.{name}.discover_models", "true"),
            (f"providers.{name}.model", model)]
    if key:
        sets.append((f"providers.{name}.key_env", key_env_name(name)))
    try:
        for k, v in sets:
            r = _hermes("config", "set", k, v, "--force")
            if r.returncode:
                raise ConfigError(f"Hermes refused the provider: {_scrub((r.stderr or r.stdout).strip()[-300:], key)}")
        if key:
            _write_key(key_env_name(name), key)
            try:
                _gateway_call("reload.env", {}, timeout=10)    # a running gateway re-reads .env now; none running is fine
            except Exception:  # noqa: BLE001
                pass
    finally:
        key = ""  # noqa: F841 - drop our copy
    _CACHE.pop("providers", None)
    _record("settings.provider_added", {"provider": name, "url": base, "models": found[:20], "key": bool(sets[-1][0].endswith(".key_env"))})
    return {"provider": name, "url": base, "models": found or [model], "model": model, "steps": [s["say"] for s in steps]}


def _check_key(var: str, key: str) -> None:
    if not re.fullmatch(r"[A-Z][A-Z0-9_]*", var):
        raise ConfigError(f"{var} is not a name Hermes can read a key from")
    if re.search(r"[\s'\"\\#$`]", key):
        raise ConfigError("that key has spaces, quotes or other characters a key never has; paste only the key")


def _write_key(var: str, key: str) -> None:
    """Put `var=key` in Hermes's own .env (a new file is mode 600, an old one keeps its mode; the one line for that name, other lines untouched). `hermes config set`
    takes the value as an argument, which anyone on the machine can read in the process list while it runs, so the key is
    written to the file directly instead. It is the file `hermes config set NAME_API_KEY` writes, read the same way."""
    _check_key(var, key)
    env = registry.HERMES / ".env"
    try:
        old = env.read_text(encoding="utf-8").splitlines() if env.is_file() else []
        pat = re.compile(rf"\s*(export\s+)?{re.escape(var)}\s*=")
        text = "\n".join([*(ln for ln in old if not pat.match(ln)), f"{var}={key}"]) + "\n"
        env.parent.mkdir(parents=True, exist_ok=True)
        if env.exists():
            env = env.resolve()
        mode = (env.stat().st_mode & 0o777) if env.exists() else 0o600
        tmp = env.with_name(env.name + ".plangraph-tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
        os.chmod(tmp, mode)
        os.replace(tmp, env)
    except OSError as e:
        raise ConfigError(f"couldn't save the key in Hermes's .env ({type(e).__name__})") from None


def add_local(name: str, url: str, model: str = "") -> dict:
    """Older name for add_provider without a key."""
    return add_provider(name, url, model)


def plan_key(provider: str) -> list[dict]:
    """What save_key will do for this catalogue provider, in plain words. Writes nothing."""
    provider = (provider or "").strip()
    if not provider:
        raise ConfigError("pick a provider")
    how, why = _route(provider)
    if why:
        raise ConfigError(why)
    if how == "server":
        url = HOSTED_URLS[provider]
        name = next((p["name"] for p in providers() if p["id"] == provider), provider)
        return [{"do": "key", "say": f"check your key with {url}"},
                {"do": "provider", "say": f"add {name} to Hermes as the provider '{provider}' at {url}"},
                {"do": "key", "say": f"hand your key to Hermes as {key_env_name(provider)} in Hermes's own .env"}]
    return [{"do": "key", "say": f"hand your {provider} key to Hermes, which stores it in its own .env"}]


def _route(provider: str) -> tuple[str, str]:
    """`_key_route` for a provider id, from the catalogue; with no row for it, the route its name implies."""
    row = next((p for p in providers() if p["id"] == provider), None)
    if row:
        return row["how"], row["why"]
    return ("server", "") if provider in HOSTED_URLS else ("gateway", "")


def _hosted_model(slug: str, listed: list[str]) -> str:
    """The default model a hosted provider is added with: the reviewer model plangraph's table names for it when the
    provider lists it, else the first one listed. A model listed first by chance would otherwise become the reviewer."""
    want = registry.CHEAP_API.get(slug, {}).get("reviewer", "")
    return want if want in listed else (listed[0] if listed else want)


def _key_rejected(url: str, key: str) -> str:
    """A hosted API's own answer to this key ('' when it is fine or cannot be told): its /models list is public, so the
    key is checked against /key, which answers 401 or 403 to one it does not know. Network trouble is not a verdict."""
    import urllib.error
    import urllib.request
    req = urllib.request.Request(url + "/key", headers={"Authorization": f"Bearer {key}"})
    try:
        urllib.request.urlopen(req, timeout=8).close()
    except urllib.error.HTTPError as e:
        if e.code in (401, 403):
            return f"{url} rejected that key ({e.code}). Check it and paste it again."
    except Exception:  # noqa: BLE001 - offline, DNS, timeout...
        pass
    return ""


def _save_hosted_as_server(provider: str, key: str) -> dict:
    """Give a hosted provider Hermes has no key slot for its key by adding it as a provider at its own address."""
    url = HOSTED_URLS[provider]
    try:
        _check_key(key_env_name(provider), key)
        bad = _key_rejected(url, key)
        if bad:
            raise ConfigError(bad)
        pr = probe(url, key)
        if not pr["ok"]:
            raise ConfigError(pr["say"])
        res = add_provider(provider, url, _hosted_model(provider, pr["models"]), key)
    finally:
        key = ""  # noqa: F841 - drop our copy
    return {"provider": provider, "ready": True, "model": res["model"]}


def save_key(provider: str, key: str) -> dict:
    """Give a catalogue provider its API key, straight to Hermes. The key is not kept, logged or returned. What the
    catalogue says about the provider decides the route before the key goes anywhere: Hermes's own key slot
    (`model.save_key`), an address plangraph knows (OpenRouter), or a plain refusal with Hermes's reason."""
    provider, key = (provider or "").strip(), (key or "").strip()
    if not provider or len(key) < 8:
        raise ConfigError("pick a provider and paste its key")
    row = next((p for p in providers() if p["id"] == provider), None)
    how, why = _route(provider)
    try:
        if why:
            raise ConfigError(why)
        if how == "server":
            res = _save_hosted_as_server(provider, key)
            _record("settings.key_saved", {"provider": provider, "as": "server"})
            return res
        try:
            res = _gateway_call("model.save_key", {"slug": provider, "api_key": key})
        except GatewayRefused as e:
            if e.code != 4002 or provider not in HOSTED_URLS:
                raise
            # Hermes has no key slot for it (the catalogue row did not say so): add it at its own address instead
            res = _save_hosted_as_server(provider, key)
            _record("settings.key_saved", {"provider": provider, "as": "server"})
            return res
    except ConfigError as e:
        raise ConfigError(_scrub(str(e), key)) from None     # whatever a refusal quotes, never the key
    finally:
        key = ""  # noqa: F841 - drop our copy
    _CACHE.pop("providers", None)
    _record("settings.key_saved", {"provider": provider})   # the fact, never the key
    p = (res or {}).get("provider") or {}
    return {"provider": provider, "ready": bool(p.get("authenticated", True))}


# ---------------------------------------------------------------- roles --
def _profile_state(name: str) -> dict:
    p = registry.load_profile(name) if name else None
    if p is None:
        return {"profile": name, "exists": False, "model": "", "provider": ""}
    st = {"profile": name, "exists": True, "model": p.model, "provider": p.provider,
          "skills": sorted(s for s in p.skills() if s.startswith("plangraph"))}
    return st


def describe() -> dict:
    """Roles with the profile each uses and what it runs, plus health notes in plain words."""
    if not registry.hermes_available():
        return {"agent": "hermes", "installed": False, "roles": [], "providers": [],
                "notes": [{"state": "fix", "say": "Hermes isn't installed here. Install it, then come back to this page.",
                           "fix": "curl -fsSL https://hermes-agent.nousresearch.com/install.sh | bash"}]}
    roles = []
    for r in ROLES:
        s = next(e for e in settings.effective() if e["key"] == f"roles.{r}")
        st = _profile_state(str(s["value"] or ""))
        st.update({"role": r, "label": s["label"], "help": s["help"], "optional": r == "reviewer_light"})
        notes = []
        if not st["profile"]:
            notes.append("not used" if r == "reviewer_light" else "no profile set")
        elif not st["exists"]:
            notes.append(f"profile '{st['profile']}' doesn't exist yet")
        elif not st["model"]:
            notes.append("its profile has no model")
        if st.get("exists") and ROLE_SKILL.get(r) and ROLE_SKILL[r] not in (st.get("skills") or []):
            notes.append(f"missing the {ROLE_SKILL[r]} skill")
        st["notes"] = notes
        st["ok"] = not notes or notes == ["not used"]
        roles.append(st)
    b = next(x for x in roles if x["role"] == "builder")
    rv = next(x for x in roles if x["role"] == "reviewer")
    notes = []
    if b["exists"] and rv["exists"] and b["model"] and b["model"] == rv["model"] and b["provider"] == rv["provider"]:
        notes.append({"state": "warn", "say": "The builder and the reviewer run the same model, so the review is a second look from the same mind."})
    kc = registry._kanban_cfg()
    if kc.get("auto_decompose") in (None, True):
        notes.append({"state": "warn", "say": "Hermes may split tasks the plan already broke down (kanban.auto_decompose is on).",
                      "fix": "kanban.auto_decompose=false"})
    if b["exists"]:
        plug = registry._profile_dir(b["profile"]) / "plugins" / registry.GATE_PLUGIN
        if not (plug / "__init__.py").is_file():
            notes.append({"state": "fix", "say": f"The builder profile '{b['profile']}' has no check plugin, so a red check can reach review.",
                          "fix": "gate"})
    return {"agent": "hermes", "installed": True, "roles": roles, "notes": notes,
            "profiles": registry.profile_names(), "concurrency": {"per_profile": kc.get("max_in_progress_per_profile"),
                                                                    "total": kc.get("max_in_progress")}}


def _label(role: str) -> str:
    return str(settings.BY_KEY[f"roles.{role}"].label).lower()


def plan(changes: dict) -> list[dict]:
    """changes: {role: {profile?, model?, provider?}}. Returns steps [{role, do, say}] in plain words."""
    steps = []
    for role, want in (changes or {}).items():
        if role not in ROLES:
            raise ConfigError(f"unknown role '{role}'")
        want = want or {}
        cur_name = settings.role(role)
        name = str(want.get("profile") or cur_name).strip()
        if name and not _NAME.match(name) or name == "default":
            raise ConfigError(f"'{name}' can't be a role profile name")
        if not name:
            if role == "reviewer_light" and cur_name:
                steps.append({"role": role, "do": "setting", "say": "stop using a quick reviewer (all reviews go to the reviewer)"})
            continue
        st = _profile_state(name)
        if name != cur_name:
            steps.append({"role": role, "do": "setting", "say": f"the {_label(role)} job uses profile '{name}'"})
        model, prov = str(want.get("model") or "").strip(), str(want.get("provider") or "").strip()
        if not st["exists"]:
            if not model:
                raise ConfigError(f"pick a model for the new profile '{name}'")
            steps.append({"role": role, "do": "create", "say": f"create profile '{name}' running {model}" + (f" on {prov}" if prov else "")})
        elif model and (model != st["model"] or (prov and prov != st["provider"])):
            steps.append({"role": role, "do": "model",
                          "say": f"switch '{name}' from {st['model'] or 'no model'} to {model}" + (f" on {prov}" if prov else "")})
        if (not st["exists"] or ROLE_SKILL.get(role) and ROLE_SKILL[role] not in (st.get("skills") or [])) and ROLE_SKILL.get(role):
            steps.append({"role": role, "do": "skills", "say": f"give '{name}' the plangraph skills"})
    return steps


def apply(changes: dict) -> dict:
    """Carry out plan(changes). Each step is checked; the first failure stops and says what was done so far."""
    steps = plan(changes)
    done: list[str] = []
    try:
        for role, want in (changes or {}).items():
            want = want or {}
            name = str(want.get("profile") if "profile" in want else settings.role(role)).strip()
            if name != settings.role(role):
                settings.save({f"roles.{role}": name})
                done.append(f"{role.replace('_', ' ')} is now '{name or 'not used'}'")
            if not name:
                continue
            model, prov = str(want.get("model") or "").strip(), str(want.get("provider") or "").strip()
            st = _profile_state(name)
            if not st["exists"]:
                r = _hermes("profile", "create", name, "--no-alias", "--description", f"plangraph {role.replace('_', ' ')}", timeout=120)
                if r.returncode:
                    raise ConfigError(f"Hermes couldn't create '{name}': {(r.stderr or r.stdout).strip()[-300:]}")
                done.append(f"created profile '{name}'")
            if model and (model != st["model"] or (prov and prov != st["provider"])):
                if prov:
                    _copy_provider(prov, name)
                    r = _hermes("-p", name, "config", "set", "model.provider", prov)
                    if r.returncode:
                        raise ConfigError(f"Hermes refused provider {prov} for '{name}': {(r.stderr or r.stdout).strip()[-300:]}")
                r = _hermes("-p", name, "config", "set", "model.default", model)
                if r.returncode:
                    raise ConfigError(f"Hermes refused model {model} for '{name}': {(r.stderr or r.stdout).strip()[-300:]}")
                done.append(f"'{name}' runs {model}" + (f" on {prov}" if prov else ""))
            if ROLE_SKILL.get(role):
                registry.install_skills([name], write=True)
    except subprocess.TimeoutExpired:
        raise ConfigError("Hermes took too long to answer; " + (f"done so far: {'; '.join(done)}" if done else "nothing was changed")) from None
    except ConfigError as e:
        raise ConfigError(f"{e}" + (f" (done so far: {'; '.join(done)})" if done else " (nothing was changed)")) from None
    _record("settings.roles_applied", {"steps": [s["say"] for s in steps], "done": done})
    return {"done": done, "steps": steps, "state": describe()}


def _copy_provider(prov: str, profile: str) -> None:
    """A role profile running a user-defined provider (a local server) needs that provider's entry in its own
    config; copy it from the main Hermes config, keys by name only (the profile's .env gets the same line)."""
    main = registry._yaml(registry.HERMES / "config.yaml")
    entry = next((d for n, d in registry._entries(main) if n == prov or d.get("name") == prov), None)
    if entry is None:
        return                      # a catalogue provider (OpenRouter, Anthropic...) needs no entry
    home = registry._profile_dir(profile)
    mine = registry._yaml(home / "config.yaml")
    if any(n == prov for n, _d in registry._entries(mine)):
        return
    for k, v in registry._clean_entry(prov, entry).items():
        if isinstance(v, (str, int, float, bool)):
            _hermes("-p", profile, "config", "set", f"providers.{prov}.{k}", str(v).lower() if isinstance(v, bool) else str(v), "--force")
    kenv = entry.get("key_env")
    if kenv and not registry._env_has(home / ".env", kenv) and registry._env_has(registry.HERMES / ".env", kenv):
        registry._copy_env_keys(registry.HERMES / ".env", home / ".env", [kenv])


def test(role: str, timeout: int = 180) -> dict:
    """Ask the role's profile to answer one line. {ok, secs, said | error}."""
    name = settings.role(role)
    if not name:
        return {"ok": False, "error": "no profile set for this role"}
    t0 = time.time()
    try:
        r = _hermes("-p", name, "chat", "-q", "Reply with exactly: OK", "--oneshot", "-Q", "--max-turns", "1", timeout=timeout)
    except subprocess.TimeoutExpired:
        return {"ok": False, "secs": round(time.time() - t0), "error": f"no answer in {timeout} s"}
    out = (r.stdout or "").strip()
    secs = round(time.time() - t0, 1)
    if r.returncode or not out:
        err = (r.stderr or r.stdout or "").strip().splitlines()
        return {"ok": False, "secs": secs, "error": (err[-1] if err else f"exit {r.returncode}")[:300]}
    return {"ok": True, "secs": secs, "said": out.splitlines()[-1][:120]}


def set_kanban(key: str, value) -> dict:
    allowed = {"auto_decompose": bool, "review_dispatch": bool, "max_in_progress": int, "max_in_progress_per_profile": int}
    if key not in allowed:
        raise ConfigError(f"plangraph doesn't change kanban.{key}")
    v = str(value).lower() if allowed[key] is bool else str(int(value))
    r = _hermes("config", "set", f"kanban.{key}", v)
    if r.returncode:
        raise ConfigError(f"Hermes refused kanban.{key}: {(r.stderr or r.stdout).strip()[-300:]}")
    _record("settings.kanban", {"key": key, "value": v})
    return {"ok": True}


def install_gate() -> dict:
    acts = registry.setup("subscription", apply=False, names={"builder": settings.role("builder"),
                                                               "reviewer": settings.role("reviewer"),
                                                               "planner": settings.role("planner")})
    if any(a["state"] == "problem" for a in acts):
        raise ConfigError("; ".join(a["say"] for a in acts if a["state"] == "problem"))
    registry.setup("subscription", apply=True, names={"builder": settings.role("builder"),
                                                      "reviewer": settings.role("reviewer"),
                                                      "planner": settings.role("planner")})
    return {"ok": True, "done": [a["done"] or a["say"] for a in acts if a["state"] == "do"]}


def _record(kind: str, data: dict) -> None:
    try:
        journal.append(journal.envelope(kind, "_settings", "web", **data))
    except Exception:  # noqa: BLE001 - the journal is a record, not a gate
        pass
