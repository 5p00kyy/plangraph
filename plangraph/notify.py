"""One message per stuck card: the factory tells the owner when work stops.

`once(key, text)` sends `text` through `hermes send` - the plan's `notify:` frontmatter names a
target (`telegram`, `telegram:123`, `discord:#ops`, ...); absent it is the home channel, resolved
through `hermes send --list --json` (the real `hermes send` exits 2 without a `-t`), and journals
`factory.notified`. The same key again sends nothing and returns False: the owner is told once per
stuck thing, not once per tick. Dedup is per `plan`; without one, every call sends.

`off`, `none` and `false` (any case, or a real YAML False) turn messaging off: `is_off` reads a notify
value and `skipped(key, plan, node, reason)` journals `factory.notify_skipped` once per key - the same
once-per-key memory - instead of sending. None is not off: it means "nothing said here", so the caller
falls through to the next source. The `notify.target` setting registered at the bottom of this module is
the target every plan gets when its own `notify:` line says nothing.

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


def skipped(key: str, plan: str = "", node: str | None = None, reason: str = "") -> bool:
    """Journal `factory.notify_skipped` once for `key`: nothing was sent, and why.

    The once-per-key memory is `once`'s, over `factory.notify_skipped` instead of `factory.notified`, so two
    ticks that find the same stuck card write one line. Returns True when this call wrote it; never raises.
    """
    if not key:
        return False
    if _seen(plan, "factory.notify_skipped", key):
        return False
    return journal.emit("factory.notify_skipped", plan, "factory", node, key=key, reason=reason) is not None


OFF = ("off", "none", "false")          # the words that turn messaging off, any case


def is_off(v) -> bool:
    """Whether a notify value turns messaging off: `off`, `none` or `false` in any case, or a real YAML False.

    None is not off - it means "nothing said here", so the caller falls through to the next source - and
    neither is True: only a value that means "no messages" is off.
    """
    if v is None:
        return False
    if isinstance(v, bool):
        return not v
    return str(v).strip().lower() in OFF


# ---- the setting ---------------------------------------------------------------------------------------------
# `notify.target` (Settings > factory): where the factory messages the owner when a plan's own `notify:` line
# says nothing. Registered here, at import, the way api.py registers `updates.check` (see _register_updates_check):
# settings.SCHEMA grows by one string, so the Settings screen, POST /api/settings and settings.get learn the key
# the same way they learn every other one. `off` is a value like any other: the factory then sends nothing
# (factory._notify_owner). A process that never imports notify does not list the key - the same gap api.py
# documents for the CLI - and wiring it in belongs to whoever next owns cli.py.
def _register_notify_target() -> None:
    from . import settings
    if "notify.target" in settings.BY_KEY:
        return
    s = settings.Setting(
        key="notify.target", section="factory", label="Where the factory messages you",
        help="Where the factory tells you a task is stuck: a channel like `telegram` or `discord:#ops`, or "
             "`off` to send nothing at all. Empty uses the home channel. A plan's own `notify:` line wins.",
        type="str", default="", order=1)
    settings.SCHEMA = settings.SCHEMA + (s,)
    settings.BY_KEY[s.key] = s
    settings.SECTIONS.setdefault("factory", "Where the factory tells you a task is stuck.")


_register_notify_target()