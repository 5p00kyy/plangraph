"""Who is using this plangraph: the GitHub name from Settings, else the login `gh` is signed in as.

A person on a shared plan is their GitHub username. The name comes from the `github.name` setting, or, when
that is empty, from `gh api user -q .login`, asked once and kept for the life of the process. Nothing here
runs `gh` at import or for a plan that is not shared: only me() reaches for it, and only when the setting
is empty.
"""
from __future__ import annotations

import os
import re
import subprocess

from . import settings

# GitHub's rule: letters, digits and single hyphens, up to 39 characters, not starting or ending with a hyphen.
MAX_LEN = 39
_NAME = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9]|-(?=[A-Za-z0-9])){0,38}")

# me() must answer within 10 seconds even when gh hangs.
GH_TIMEOUT = 8

# What `gh api user -q .login` said, kept for the life of the process. Filled once, even when the answer is
# '' (gh missing or signed out), so a slow or absent gh is not asked again on every call.
_LOGIN: dict[str, str] = {}


def valid(name) -> bool:
    """True when `name` follows GitHub's rule for a username: ASCII letters, digits and single hyphens, at
    most 39 characters, and not starting or ending with a hyphen. Anything that is not a string is not valid."""
    return isinstance(name, str) and _NAME.fullmatch(name) is not None


def same(a, b) -> bool:
    """True when two GitHub names are the same person; GitHub names are not case sensitive. Two empty (or
    missing) names are not the same person: neither side says who it is."""
    x, y = str(a or "").strip().lower(), str(b or "").strip().lower()
    return bool(x) and x == y


def _from_gh() -> str:
    """The login `gh` is signed in as, or '' when gh is missing, signed out, too slow or says something that
    is not a GitHub name. Never raises."""
    try:
        p = subprocess.run(
            ["gh", "api", "user", "-q", ".login"],
            capture_output=True, text=True, errors="replace", timeout=GH_TIMEOUT,
            stdin=subprocess.DEVNULL,
            env={**os.environ, "GH_PROMPT_DISABLED": "1", "NO_COLOR": "1"},
        )
    except Exception:
        return ""
    login = (p.stdout or "").strip() if p.returncode == 0 else ""
    return login if valid(login) else ""


def _login() -> str:
    if "login" not in _LOGIN:
        _LOGIN["login"] = _from_gh()
    return _LOGIN["login"]


def me() -> str:
    """The GitHub name of the person using this plangraph: the `github.name` setting when set, else the login
    `gh` is signed in as (asked once, kept for the life of the process), else ''. Never raises and answers
    within 10 seconds."""
    name = str(settings.get("github.name") or "").strip()
    return name or _login()
