"""What a profile's work costs: the billing kind of a profile, its fallbacks, and one session's own kind.

The kind is read from the profile's CONFIGURED primary provider (its own config.yaml), never from its
sessions: a subscription profile that fell back to a paid provider once is still a subscription profile.
A session is classified from its own columns instead (billing_provider / billing_mode / billing_base_url),
so the ledger and the dollar limit count a fallback session as what it actually was.

The four kinds are 'per_call', 'subscription', 'local' and 'unknown'. A Role may override the guess with
its own `billing` field (auto | per_call | subscription | local): `billing_for_role` resolves that, taking
`billing_for_profile` of the role's carrier profile when the override is 'auto'.

Nothing here raises. A billing guess feeds pages and limits, so a missing profile, an unreadable config or
a locked state.db is 'unknown', which is the answer that shows no dollars and applies no dollar limit.
"""
from __future__ import annotations

import re
import sqlite3

from . import overlays, registry, roles

PER_CALL = "per_call"
SUBSCRIPTION = "subscription"
LOCAL = "local"
UNKNOWN = "unknown"
KINDS = (PER_CALL, SUBSCRIPTION, LOCAL, UNKNOWN)

# A provider that signs in rather than taking a key: its name says 'subscription' (claude-subscription,
# a *_subscription slug), or it is this one, which does not.
SUBSCRIPTION_PROVIDERS = ("openai-codex",)
# The Role override: 'auto' takes the carrier profile's kind.
AUTO = "auto"
# What 'subscription_included' means in a session's own billing_mode column.
SUBSCRIPTION_MODE = "subscription_included"

_NAME_OK = re.compile(r"^[\w.-]+$")


def _config(profile: str) -> dict:
    """A profile's config.yaml as a dict, {} when the name is unusable or there is no config.

    Read the way plangraph/agent_config.py reads Hermes: registry._yaml over the profile's own directory
    (registry._profile_dir, so the default profile is <HERMES>/config.yaml and any other is
    <HERMES>/profiles/<name>/config.yaml). registry._yaml already answers {} for a missing or broken file.
    """
    name = str(profile or "").strip()
    if not _NAME_OK.match(name) or name in (".", ".."):
        return {}
    return registry._yaml(registry._profile_dir(name) / "config.yaml")


def _custom_entry(cfg: dict, name: str) -> dict:
    """The `custom_providers` entry called `name` (Hermes keeps them as a list or as a mapping)."""
    v = cfg.get("custom_providers")
    if isinstance(v, dict):
        d = v.get(name)
        return d if isinstance(d, dict) else {}
    if isinstance(v, list):
        return next((d for d in v if isinstance(d, dict) and str(d.get("name") or "") == name), {})
    return {}


def _provider_url(cfg: dict, provider: str, base_url: str = "") -> str:
    """The address a provider runs at: for `custom:<name>`, its own custom_providers entry; else base_url."""
    prov = str(provider or "").strip()
    url = str(base_url or "").strip()
    if prov.lower().startswith("custom:"):
        return registry._url(_custom_entry(cfg, prov.split(":", 1)[1].strip())) or url
    return url


def _kind(cfg: dict, provider: str, base_url: str = "") -> str:
    """The kind a (provider, address) pair bills as: the one classification every caller here shares.

    subscription when the provider name says so; local when its address is localhost, a loopback address
    or a private address (registry._is_local); per_call for anything else that names a provider; unknown
    when nothing names a provider at all.
    """
    prov = str(provider or "").strip()
    if not prov:
        return UNKNOWN
    low = prov.lower()
    if "subscription" in low or low in SUBSCRIPTION_PROVIDERS:
        return SUBSCRIPTION
    if registry._is_local(_provider_url(cfg, prov, base_url)):
        return LOCAL
    return PER_CALL


def billing_for_profile(profile: str) -> str:
    """The kind this profile is CONFIGURED to bill as: 'per_call', 'subscription', 'local' or 'unknown'.

    From its config.yaml's `model.provider` (and `model.base_url`, or the provider's own
    `custom_providers` entry for a `custom:<name>`), never from its sessions. 'unknown' for a profile that
    does not exist, has no config, or names no provider; never raises.
    """
    try:
        cfg = _config(profile)
        block = cfg.get("model")
        m = block if isinstance(block, dict) else {}
        return _kind(cfg, m.get("provider") or "", m.get("base_url") or "")
    except Exception:  # noqa: BLE001 - a billing guess must never break a page or a limit
        return UNKNOWN


def fallbacks_for_profile(profile: str) -> list[dict]:
    """The profile's `fallback_providers`, in order, as {provider, model, kind}.

    The kind is classified by the same rules as the primary provider. A missing or empty list gives [];
    a fallback that names nothing usable is skipped; never raises.
    """
    try:
        cfg = _config(profile)
        specs = cfg.get("fallback_providers")
        out: list[dict] = []
        for spec in specs if isinstance(specs, list) else []:
            pair = registry._pair(spec)
            if pair is None:      # a provider with no model is still a fallback that can cost money
                pair = (str(spec.get("provider") or ""), "") if isinstance(spec, dict) else ("", "")
            provider, model = pair
            if not provider and not model:
                continue
            url = registry._url(spec) if isinstance(spec, dict) else ""
            out.append({"provider": provider, "model": model, "kind": _kind(cfg, provider, url)})
        return out
    except Exception:  # noqa: BLE001
        return []


def may_bill(profile: str) -> bool:
    """True when this profile's primary provider or any of its fallbacks is billed per call.

    A subscription profile with a paid fallback can cost money once its window is spent, so it may bill
    too. A local or unknown profile cannot.
    """
    if billing_for_profile(profile) == PER_CALL:
        return True
    return any(f["kind"] == PER_CALL for f in fallbacks_for_profile(profile))


def billing_for_role(role) -> str:
    """The kind a role bills as: its own `billing` override, else its carrier profile's.

    A role whose override is 'auto' takes billing_for_profile of its carrier profile. A role whose carrier
    is not a Hermes profile (carrier_profile raises) is 'unknown' rather than an exception.
    """
    override = str(getattr(role, "billing", AUTO) or AUTO).strip().lower()
    if override and override != AUTO:
        return override if override in KINDS else UNKNOWN
    try:
        return billing_for_profile(roles.carrier_profile(role))
    except Exception:  # noqa: BLE001 - a carrier plangraph builds nothing for
        return UNKNOWN


def _field(row, name: str) -> str:
    """One column of a session row (a dict or a sqlite3.Row), '' when the row or the column is missing."""
    if row is None:
        return ""
    if isinstance(row, dict):
        return str(row.get(name) or "")
    try:
        return str(row[name] or "")
    except (KeyError, IndexError, TypeError):
        return str(getattr(row, name, "") or "")


def session_kind(row) -> str:
    """The kind ONE session billed as, from its own columns.

    `billing_mode` 'subscription_included' means subscription; otherwise billing_provider and
    billing_base_url are classified by the same rules as a profile. A row that is missing (None), or has
    no billing columns at all (a state.db written by an older Hermes), is 'unknown'; never raises.
    """
    try:
        if str(_field(row, "billing_mode") or "").strip().lower() == SUBSCRIPTION_MODE:
            return SUBSCRIPTION
        return _kind({}, _field(row, "billing_provider"), _field(row, "billing_base_url"))
    except Exception:  # noqa: BLE001
        return UNKNOWN


def session_row(profile: str, session_id: str) -> dict | None:
    """One session's own row, read-only from the running profile's state.db, or None.

    The same read overlays.session_usage makes (mode=ro, 2 s timeout, no path traversal) but of the whole
    row, so the billing columns come with it. None when the profile or session is unknown, or the db is
    missing or locked — a ledger must never fail on billing.
    """
    sid = str(session_id or "").strip()
    if not sid:
        return None
    row = None
    cols: list[str] = []
    try:
        db = overlays._profile_db(profile)
        if db is None or not db.is_file():
            return None
        con = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=2)
        try:
            cur = con.execute("select * from sessions where id=?", (sid,))
            row = cur.fetchone()
            cols = [d[0] for d in (cur.description or [])]
        finally:
            con.close()
    except (sqlite3.Error, OSError, ValueError):
        return None          # locked, missing, or a name the filesystem will not take
    if row is None:
        return None
    return dict(zip(cols, row))


def session_kind_for(profile: str, session_id: str) -> str:
    """The kind the session `session_id` of `profile` billed as, read from its own row.

    'unknown' when the session, the profile or the db cannot be read (locked or absent included).
    """
    return session_kind(session_row(profile, session_id))
