"""Is a newer plangraph out? `plangraph update --check` asks GitHub once and says so in one line.

`latest()` reads the GitHub releases API (tag, wheel asset URL, published date), caches the answer for
24 h in plangraph's data folder, and returns None — never raising — when offline, rate-limited or the
answer is malformed. `how_installed()` says whether this install is pipx, a source checkout, pip, or
unknown. `is_newer()` decides whether a release is worth offering: a pre-release, or a tag older than
the running version, is never offered.

`run()` is `plangraph update` itself: for a pipx install it reinstalls with `pipx install --force`
from the wheel URL, re-runs `plangraph hermes setup --apply` with the preset and names the last
applied setup left behind, restarts the user service when that unit exists, and then says plainly
what it found — the version the server reports, the plans folder still the one in Settings, and
whether `hermes doctor` is clean. A source checkout or a plain pip install prints the exact commands
instead of running anything. One confirmation unless `--yes`. Every external call goes through
`_run` (a subprocess), `_get_json`, `_sleep` and `_clock`, the stub points the tests replace: no test
touches the network or the real install. After a restart the server version is polled until it reports
the new release or a bounded deadline passes, because a `Type=simple` unit answers only once its
process has come up.
"""
from __future__ import annotations

import json
import os
import re
import sys
import time
from pathlib import Path

from . import paths

RELEASES_URL = "https://api.github.com/repos/5p00kyy/plangraph/releases/latest"
CACHE_SECONDS = 24 * 3600
CACHE_NAME = "update-latest.json"
POLL_INTERVAL_SECONDS = 1.0      # gap between polls of /api/version after a restart
POLL_DEADLINE_SECONDS = 30.0     # a restarted server gets this long to answer the new version


def _cache_path() -> Path:
    """Where the 24 h answer lives: plangraph's data folder."""
    return paths.data_dir() / CACHE_NAME


def _fetch(timeout: float = 5):
    """One GET of the releases endpoint: the parsed JSON, or None on any failure (offline, rate limit,
    malformed body). This is the stub point the tests replace."""
    import urllib.request
    from . import __version__
    req = urllib.request.Request(
        RELEASES_URL,
        headers={"Accept": "application/vnd.github+json",
                 "User-Agent": f"plangraph {__version__}"},
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except Exception:
        return None


def _release_dict(payload) -> dict | None:
    """The GitHub release object as the shape latest() returns; None when it is not one (no tag)."""
    if not isinstance(payload, dict):
        return None
    tag = payload.get("tag_name")
    if not isinstance(tag, str) or not tag.strip():
        return None
    tag = tag.strip()
    wheel_url = None
    for asset in payload.get("assets") or []:
        if isinstance(asset, dict) and str(asset.get("name") or "").endswith(".whl"):
            url = asset.get("browser_download_url")
            if isinstance(url, str) and url:
                wheel_url = url
                break
    published = payload.get("published_at")
    return {"tag": tag,
            "version": re.sub(r"^[vV]", "", tag, count=1),
            "wheel_url": wheel_url,
            "published": published if isinstance(published, str) else "",
            "prerelease": bool(payload.get("prerelease"))}


def _read_cache(cache: Path) -> dict | None:
    """A fresh cached answer, or None: a missing, corrupt or stale (older than 24 h) cache is no cache."""
    try:
        cached = json.loads(cache.read_text(encoding="utf-8"))
        if float(cached.get("cached_at", 0)) + CACHE_SECONDS <= time.time():
            return None
        d = cached.get("latest")
        if isinstance(d, dict) and d.get("tag"):
            return d
    except Exception:
        pass
    return None


def _write_cache(cache: Path, d: dict) -> None:
    """Store the answer for the next 24 h (atomically); a cache that cannot be written changes nothing."""
    try:
        cache.parent.mkdir(parents=True, exist_ok=True)
        tmp = cache.with_name(cache.name + ".tmp")
        tmp.write_text(json.dumps({"cached_at": time.time(), "latest": d}), encoding="utf-8")
        os.replace(tmp, cache)
    except Exception:
        pass


def latest(timeout: float = 5) -> dict | None:
    """The newest published release — {"tag", "version", "wheel_url", "published", "prerelease"} — or None.

    The answer is cached for 24 h in plangraph's data folder; a fresh cache is served without a request.
    Offline, rate-limited or malformed answers return None; nothing here raises.
    """
    try:
        cache = _cache_path()
    except Exception:
        cache = None
    if cache is not None:
        d = _read_cache(cache)
        if d is not None:
            return d
    try:
        d = _release_dict(_fetch(timeout))
    except Exception:
        d = None
    if d is None:
        return None
    if cache is not None:
        _write_cache(cache, d)
    return d


_VERSION_RE = re.compile(r"[vV]?(\d+(?:\.\d+)*)(.*)")


def _parse(version: str) -> tuple[tuple[int, ...], str] | None:
    """'v0.3.0rc1' -> ((0, 3, 0), 'rc1'); None when there is no leading numeric version."""
    m = _VERSION_RE.match(str(version).strip())
    if m is None:
        return None
    return tuple(int(x) for x in m.group(1).split(".")), m.group(2)


def is_newer(release: dict | None, current: str) -> bool:
    """True only when `release` is a stable version strictly newer than `current`. A pre-release (a tag
    like 0.3.0rc1, or the payload's own prerelease flag) and a tag older than — or equal to — the
    running version are never offered. A test version (0.3.0rc1) is older than its own release (0.3.0),
    while a build of main (0.3.0+gabc) is not."""
    if not release:
        return False
    if release.get("prerelease"):
        return False
    lat = _parse(release.get("tag") or release.get("version") or "")
    cur = _parse(current)
    if lat is None or cur is None:
        return False
    lat_num, lat_rest = lat
    cur_num, cur_rest = cur
    if lat_rest.strip():
        return False                                   # a pre-release tag: never offered
    n = max(len(lat_num), len(cur_num))
    lat_num = lat_num + (0,) * (n - len(lat_num))     # 0.3 and 0.3.0 are the same version
    cur_num = cur_num + (0,) * (n - len(cur_num))
    return lat_num > cur_num or (lat_num == cur_num and re.match(r"(?:a|b|rc)\d", cur_rest) is not None)


def how_installed() -> str:
    """How this plangraph was installed: "pipx" (sys.prefix under a pipx/venvs folder), a source
    checkout ("source", which registry already detects), "pip", or "unknown"."""
    parts = Path(sys.prefix).parts
    if any(a == "pipx" and b == "venvs" for a, b in zip(parts, parts[1:])):
        return "pipx"
    try:
        from . import registry
        if registry._is_checkout():
            return "source"
    except Exception:
        pass
    try:
        from importlib.metadata import version
        version("plangraph")
        return "pip"
    except Exception:
        return "unknown"


# ---- plangraph update: do the update the way this install was made ------------------------------------------

def _run(argv: list[str], timeout: float = 300):
    """One subprocess `plangraph update` runs (pipx, plangraph itself, systemctl): the stub point the
    tests replace, so no test touches the real install."""
    import subprocess
    return subprocess.run(argv, capture_output=True, text=True, timeout=timeout)


def _get_json(url: str, timeout: float = 5):
    """One GET of the server's /api/version: the parsed JSON, or None on any failure (no server, offline,
    malformed). The other stub point: no test touches the network."""
    import urllib.request
    try:
        with urllib.request.urlopen(url, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except Exception:
        return None


def _sleep(seconds: float) -> None:
    """The wait between version polls: a stub point, so tests never spend real time waiting."""
    time.sleep(seconds)


def _clock() -> float:
    """The monotonic clock the poll deadline is measured against: a stub point for tests."""
    return time.monotonic()


def _poll_version(url: str, new: str, wait: bool) -> str:
    """The version the server reports, waited for when `wait`: `systemctl restart` returns as soon as a
    `Type=simple` unit forks, and the server takes a second or two to listen, so a check right after the
    restart would call a successful update a failure. Poll until the server reports `new`, or until the
    bounded deadline passes; with `wait` false, one call, for the paths where nothing was restarted."""
    started = _clock()
    while True:
        ver = str((_get_json(url) or {}).get("version") or "")
        if ver == new or not wait:
            return ver
        if _clock() - started >= POLL_DEADLINE_SECONDS:
            return ver
        _sleep(POLL_INTERVAL_SECONDS)


def manual_commands(current: str, new: str, release: dict, mode: str) -> str:
    """The exact commands a source checkout or a plain pip install updates with — printed, never run."""
    url = str(release.get("wheel_url") or "")
    if mode == "source":
        root = Path(__file__).resolve().parents[1]
        cmds = [f"cd {root}", "git pull", "pipx install --force ."]
    elif url:
        cmds = [f"python -m pip install --upgrade {url}"]
    else:
        cmds = ["# the release has no wheel asset: download the .whl from",
                "#   https://github.com/5p00kyy/plangraph/releases, then:",
                "python -m pip install --upgrade <that .whl>"]
    return f"{current} -> {new} ({mode}): update it by hand" + "\n" + "\n".join(f"  {c}" for c in cmds)


def _unit_exists() -> bool | None:
    """True when the `plangraph` user service unit exists, False when it does not, None when systemctl
    is not on PATH to ask."""
    try:
        r = _run(["systemctl", "--user", "list-unit-files", "plangraph.service", "--no-legend"], timeout=30)
    except OSError:
        return None
    return bool(r.stdout.strip())


def _checks(new: str, before_plans: str, wait: bool = False) -> tuple[list[str], bool]:
    """What is true once the update is done, in plain lines: the version the server reports, the plans
    folder still the one in Settings, `hermes doctor` clean. A problem is said plainly too; the bool is
    whether anything came back wrong. `wait` polls the server version (`_poll_version`) — set it when
    this run restarted the service, which needs a moment before the new process listens."""
    from . import settings
    lines: list[str] = []
    bad = False
    host = str(settings.get("host") or "127.0.0.1")
    port = settings.get("port") or 8470
    url = f"http://{host}:{port}/api/version"
    ver = _poll_version(url, new, wait)
    if ver == new:
        lines.append(f"server: plangraph {ver} at {url}")
    elif ver:
        lines.append(f"server: still {ver} at {url}; it was not restarted, or runs another install")
        bad = True
    else:
        lines.append(f"server: nothing answering at {url}")
        bad = True
    after_plans = str(settings.plans_dir())
    if after_plans != before_plans:
        lines.append(f"plans folder moved: {before_plans} -> {after_plans} (Settings changed underneath the update)")
        bad = True
    elif not Path(after_plans).is_dir():
        lines.append(f"plans folder: {after_plans} is gone (Settings still names it)")
        bad = True
    else:
        lines.append(f"plans folder: {after_plans} (Settings), still there")
    r = _run(["plangraph", "hermes", "doctor", "--json"], timeout=180)
    try:
        items = json.loads(r.stdout)
    except Exception:
        items = None
    fixes = [i for i in items if isinstance(i, dict) and i.get("state") == "fix"] if isinstance(items, list) else []
    if isinstance(items, list) and r.returncode == 0 and not fixes:
        lines.append("hermes doctor: clean")
    else:
        lines.append("hermes doctor: not clean — " + (fixes[0].get("say") or fixes[0].get("id") or "?")
                     if fixes else f"hermes doctor: its answer could not be read (exit {r.returncode})")
        bad = True
    return lines, bad


def run(yes: bool = False, ask=None) -> tuple[str, int]:
    """`plangraph update` without --check: update this install the way it was installed, then say plainly
    what is now true. Returns (text, exit code) for the CLI to print.

    pipx: `pipx install --force <wheel url>`, then `plangraph hermes setup --apply` with the last
    applied setup's preset and names, then `systemctl --user restart plangraph` when that unit exists,
    then the checks (`_checks`), waiting for the restarted server to answer the new version. A source
    checkout or plain pip install prints the exact commands instead of running anything. One
    confirmation unless `yes`; `ask` replaces input() in tests. A failed reinstall stops before setup
    and restart and says the old version is still installed.
    """
    from . import __version__, registry, settings
    ask = ask or input
    current = str(__version__)
    d = latest()
    if d is None:
        return ("ERROR: no answer from the releases page (offline, rate-limited or malformed); "
                "nothing changed"), 1
    new = str(d.get("version") or d.get("tag") or "")
    if not is_newer(d, current):
        return f"up to date: {current} is the newest stable release", 0
    mode = how_installed()
    if mode != "pipx":
        return manual_commands(current, new, d, mode), 0
    if not yes:
        print(f"Update {current} -> {new} via pipx? [y/N] ")
        try:
            answer = str(ask()).strip().lower()
        except (EOFError, KeyboardInterrupt):
            answer = ""
        if answer not in ("y", "yes"):
            return f"nothing changed: {current} stays installed", 0
    url = str(d.get("wheel_url") or "")
    if not url:
        return f"ERROR: the {d.get('tag') or new} release has no wheel asset; {current} stays installed", 1
    lines = [f"{current} -> {new} (pipx)"]
    bad = False
    before_plans = str(settings.plans_dir())
    r = _run(["pipx", "install", "--force", url], timeout=900)
    if r.returncode != 0:
        why = (r.stderr or r.stdout or "").strip()
        tail = why.splitlines()[-1][:200] if why else f"exit {r.returncode}"
        return (f"ERROR: pipx install --force {url} failed ({tail}); "
                f"{current} is still installed; setup and restart were not run"), 1
    lines.append(f"installed {new} (pipx install --force)")
    last = registry.last_setup()
    if last:
        argv = ["plangraph", "hermes", "setup", "--preset", str(last.get("preset") or ""), "--apply"]
        for role in registry.SETUP_ROLES:
            argv += [f"--{role}", str((last.get("names") or {}).get(role) or role)]
        r = _run(argv, timeout=300)
        if r.returncode != 0:
            lines.append(f"ERROR: plangraph hermes setup failed (exit {r.returncode}); the reinstall is in "
                         f"place but Hermes is not set up again")
            bad = True
        else:
            lines.append(f"hermes setup re-applied (preset {last.get('preset')})")
    else:
        lines.append("hermes setup: nothing remembered on this machine (never applied); skipped")
    unit = _unit_exists()
    restarted = False
    if unit is None:
        lines.append("systemctl is not on PATH: the server was not restarted; restart it by hand")
    elif not unit:
        lines.append("no plangraph.service unit: the server was not restarted; restart it by hand")
    else:
        r = _run(["systemctl", "--user", "restart", "plangraph"], timeout=120)
        if r.returncode == 0:
            lines.append("restarted plangraph.service")
            restarted = True
        else:
            lines.append(f"ERROR: systemctl --user restart plangraph failed (exit {r.returncode})")
            bad = True
    found, found_bad = _checks(new, before_plans, wait=restarted)
    lines += found
    return "\n".join(lines), (1 if bad or found_bad else 0)