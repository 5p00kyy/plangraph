"""Is a newer plangraph out? `plangraph update --check` asks GitHub once and says so in one line.

`latest()` reads the GitHub releases API (tag, wheel asset URL, published date), caches the answer for
24 h in plangraph's data folder, and returns None — never raising — when offline, rate-limited or the
answer is malformed. `how_installed()` says whether this install is pipx, a source checkout, pip, or
unknown. `is_newer()` decides whether a release is worth offering: a pre-release, or a tag older than
the running version, is never offered.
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
    running version are never offered."""
    if not release:
        return False
    if release.get("prerelease"):
        return False
    lat = _parse(release.get("tag") or release.get("version") or "")
    cur = _parse(current)
    if lat is None or cur is None:
        return False
    lat_num, lat_rest = lat
    cur_num, _cur_rest = cur
    if lat_rest.strip():
        return False                                   # a pre-release tag: never offered
    n = max(len(lat_num), len(cur_num))
    lat_num = lat_num + (0,) * (n - len(lat_num))     # 0.3 and 0.3.0 are the same version
    cur_num = cur_num + (0,) * (n - len(cur_num))
    return lat_num > cur_num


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