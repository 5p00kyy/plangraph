"""One message per stuck card: the factory tells the owner when work stops.

`once(key, text)` sends `text` through `hermes send` - the plan's `notify:` frontmatter names a
target (`telegram`, `telegram:123`, `discord:#ops`, ...); absent it is the home channel, resolved
through `hermes send --list --json` (the real `hermes send` exits 2 without a `-t`), and journals
`factory.notified`. The same key again sends nothing and returns False: the owner is told once per
stuck thing, not once per tick. Dedup is per `plan`; without one, every call sends.

`hermes` missing or failing must never fail the tick: the failure journals `factory.notify_failed`
once per key, `once` returns False, and the next call tries again (a transient gateway outage must
not swallow the message for good). The calls go through `registry._hermes` - the seam the test
suite already fakes - so no test can message a real channel."""
from __future__ import annotations

import json

from . import journal, registry

SEND_TIMEOUT = 60            # one gateway call; a hung `hermes send` must not hold the tick
LIST_TIMEOUT = 15            # `--list` reads the local channel directory; it must not hang the tick either
FAILED_CAP = 300             # error text kept in the journal entry


def _seen(plan: str, kind: str, key: str) -> bool:
    """Whether this plan's journal already carries `kind` for `key` (the once-per-key memory)."""
    if not plan:
        return False
    return any(e.get("key") == key for e in journal.read_entries(plan, kinds=[kind]))


def _home_target() -> tuple[str | None, str]:
    """The `-t` for the home channel, or the error saying why there is none.

    The real `hermes send` refuses a send with no target; `-t <platform>` is the home channel.
    The platforms it can send to are what `hermes send --list --json` reports: the first one with
    a discovered channel wins (an empty list is configured-but-undiscovered; `hermes send` itself
    resolves the platform's home channel and fails with an actionable error if it has none)."""
    try:
        r = registry._hermes("send", "--list", "--json", timeout=LIST_TIMEOUT)
    except Exception as e:  # noqa: BLE001 - FileNotFoundError (no hermes), TimeoutExpired, gateway errors
        return None, f"{type(e).__name__}: {e}"
    rc = getattr(r, "returncode", 1)
    if rc != 0:
        err = (getattr(r, "stderr", "") or getattr(r, "stdout", "") or "").strip()
        return None, err[-FAILED_CAP:] or f"hermes send --list exited {rc}"
    try:
        platforms = json.loads(r.stdout or "").get("platforms") or {}
    except (ValueError, AttributeError):
        return None, "hermes send --list did not return a JSON channel directory"
    for name, channels in platforms.items():
        if channels:
            return str(name), ""
    return None, "no platform with a home channel is configured (hermes send --list)"


def _send(text: str, target: str) -> tuple[bool, str]:
    """One `hermes send <text> -t <target>`. Returns (ok, error): a missing binary, a timeout or a
    non-zero exit is an error string, never an exception - the tick must not fail on a message."""
    args = ["send", text, "-t", target]
    try:
        r = registry._hermes(*args, timeout=SEND_TIMEOUT)
    except Exception as e:  # noqa: BLE001 - FileNotFoundError (no hermes), TimeoutExpired, gateway errors
        return False, f"{type(e).__name__}: {e}"
    rc = getattr(r, "returncode", 1)
    if rc != 0:
        err = (getattr(r, "stderr", "") or getattr(r, "stdout", "") or "").strip()
        return False, err[-FAILED_CAP:] or f"hermes send exited {rc}"
    return True, ""


def once(key: str, text: str, *, plan: str = "", node: str | None = None, target: str | None = None) -> bool:
    """Send `text` once for `key`; True when it went out now.

    Without `target` the home channel is resolved through `hermes send --list --json`; when nothing
    resolves, no send is attempted. The same key again sends nothing and returns False. A failed
    send journals `factory.notify_failed` once per key and returns False; `once` never raises."""
    if not key:
        return False
    if _seen(plan, "factory.notified", key):
        return False
    target = target or ""
    if not target:
        target, err = _home_target()
        if not target:
            if not _seen(plan, "factory.notify_failed", key):
                journal.emit("factory.notify_failed", plan, "factory", node, key=key, error=err)
            return False
    ok, err = _send(text, target)
    if ok:
        journal.emit("factory.notified", plan, "factory", node, key=key, target=target, text=text)
        return True
    if not _seen(plan, "factory.notify_failed", key):
        journal.emit("factory.notify_failed", plan, "factory", node, key=key, error=err)
    return False