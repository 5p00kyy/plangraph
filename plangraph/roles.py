"""Roles the owner can add: the Role type, its validation, and card-snapshot conversion.

A role is one row in Settings > Roles. The builder is always there; the owner adds build roles around
it (planner, reviewer, quick reviewer, spec writer and researcher stay fixed settings -- the binding
decision on the role-registry plan node). This module does not read or write the settings store;
role-settings wires it in.

Rows are the plain dicts the settings store keeps. validate() turns them into Role objects and raises
ValueError naming the first bad row, so the owner can find it. carrier_profile() is the only code
anywhere that reads role.carrier: today every carrier is a Hermes profile, and any other kind of
agent raises instead of being guessed at -- plangraph builds nothing for other kinds yet.

role_for() is the one reader of the settings store here: it looks a plan's `role::` up among the rows.
It imports settings inside the function, so settings can keep importing this module at the top.

A role also carries a `billing` override (auto | per_call | subscription | local, default auto). It is
only a field here: plangraph.billing resolves it (a role whose billing is auto takes
billing_for_profile of its carrier profile), and this module never reads a Hermes config.
"""
from __future__ import annotations

import math
import re
from dataclasses import dataclass, replace

NAME_RE = re.compile(r"^[a-z][a-z0-9-]{0,31}$")
# The who:: words other than builder (model.WHOS): they name who does a task, not a role the owner adds.
RESERVED_WORDS = ("you", "agent", "researcher")
MAX_SIZES = ("S", "M", "L")
MIN_PARALLEL, MAX_PARALLEL = 1, 32
# The role's billing override: 'auto' takes the kind of the role's carrier profile (plangraph.billing).
BILLING_KINDS = ("auto", "per_call", "subscription", "local")
BUILDER = "builder"


@dataclass(frozen=True)
class Role:
    name: str
    purpose: str
    carrier: dict          # {'kind': 'hermes', 'profile': str}
    parallel: int = 1      # 1-32
    max_size: str = "L"    # 'S', 'M' or 'L'
    vision: bool = False
    dollar_limit: float | None = None
    billing: str = "auto"  # 'auto', 'per_call', 'subscription' or 'local'


def _label(index: int, row) -> str:
    """Where a bad row is, so the owner can find it: its position, and its name when it has one."""
    where = f"row {index + 1}"
    name = row.get("name") if isinstance(row, dict) else None
    if isinstance(name, str) and name:
        where += f" '{name}'"
    return where


def validate(rows: list[dict]) -> list[Role]:
    """The settings rows as Role objects, in row order.

    Raises ValueError naming the first bad row. A row is bad when its name is missing, does not fit
    the role-name pattern, is one of the who:: words, or repeats an earlier name; when its purpose or
    carrier is missing or the wrong shape; when its parallel is outside 1-32; when its max_size is
    not 'S', 'M' or 'L'; when its vision is not true or false; when its dollar_limit is neither
    None nor a finite number above 0; or when its billing is not 'auto', 'per_call', 'subscription'
    or 'local'. The whole list is bad when the builder is not in it:
    builder is always present and cannot be removed.
    """
    seen: dict[str, int] = {}
    roles: list[Role] = []
    for i, row in enumerate(rows):
        label = _label(i, row)
        if not isinstance(row, dict):
            raise ValueError(f"{label}: expected a row, got {type(row).__name__}")

        name = row.get("name")
        if not isinstance(name, str) or not name:
            raise ValueError(f"{label}: name is required")
        if not NAME_RE.match(name):
            raise ValueError(f"{label}: name {name!r} does not fit the role-name pattern "
                             "(a letter, then a-z, 0-9 or -, up to 32 characters)")
        if name in RESERVED_WORDS:
            raise ValueError(f"{label}: {name!r} is one of the who:: words "
                             f"({', '.join(RESERVED_WORDS)}); a role name must not use it")
        if name in seen:
            raise ValueError(f"{label}: duplicate name {name!r} (first seen in row {seen[name] + 1})")
        seen[name] = i

        purpose = row.get("purpose")
        if not isinstance(purpose, str):
            raise ValueError(f"{label}: purpose is required (one line saying what kind of work the role is for)")

        carrier = row.get("carrier")
        if not isinstance(carrier, dict):
            raise ValueError(f"{label}: carrier is required, a dict like "
                             "{'kind': 'hermes', 'profile': 'the-hermes-profile'}")

        parallel = row.get("parallel", 1)
        if isinstance(parallel, bool) or not isinstance(parallel, int):
            raise ValueError(f"{label}: parallel must be a whole number from {MIN_PARALLEL} to {MAX_PARALLEL}, "
                             f"got {parallel!r}")
        if not MIN_PARALLEL <= parallel <= MAX_PARALLEL:
            raise ValueError(f"{label}: parallel must be from {MIN_PARALLEL} to {MAX_PARALLEL}, got {parallel!r}")

        max_size = row.get("max_size", "L")
        if max_size not in MAX_SIZES:
            allowed = ", ".join(repr(s) for s in MAX_SIZES)
            raise ValueError(f"{label}: max_size must be one of {allowed}, got {max_size!r}")

        vision = row.get("vision", False)
        if not isinstance(vision, bool):
            raise ValueError(f"{label}: vision must be true or false, got {vision!r}")

        dollar_limit = row.get("dollar_limit")
        if dollar_limit is not None:
            if isinstance(dollar_limit, bool) or not isinstance(dollar_limit, (int, float)):
                raise ValueError(f"{label}: dollar_limit must be above 0 or none, got {dollar_limit!r}")
            # NaN fails every comparison, so a "<= 0" test lets nan (and inf) through and turns
            # the bound off; accept only a finite number that is truly above 0.
            if not (math.isfinite(dollar_limit) and dollar_limit > 0):
                raise ValueError(f"{label}: dollar_limit must be above 0 or none, got {dollar_limit!r}")

        billing = row.get("billing", "auto")
        if billing not in BILLING_KINDS:
            allowed = ", ".join(repr(k) for k in BILLING_KINDS)
            raise ValueError(f"{label}: billing must be one of {allowed}, got {billing!r}")

        roles.append(Role(name=name, purpose=purpose, carrier=dict(carrier), parallel=parallel,
                          max_size=max_size, vision=vision, dollar_limit=dollar_limit, billing=billing))

    if BUILDER not in seen:
        raise ValueError("builder is missing: the builder role is always present and cannot be removed")
    return roles


def carrier_profile(role: Role) -> str:
    """The Hermes profile that carries this role. The only reader of role.carrier anywhere.

    Raises ValueError for any carrier that is not kind 'hermes': plangraph builds nothing for other
    kinds of agent yet, so handing back a profile for one would send work somewhere undefined.
    """
    carrier = role.carrier
    if not isinstance(carrier, dict):
        raise ValueError(f"role {role.name!r}: carrier must be a dict, got {type(carrier).__name__}")
    kind = carrier.get("kind")
    if kind != "hermes":
        raise ValueError(f"role {role.name!r}: carrier kind {kind!r} is not supported; only 'hermes' is")
    profile = carrier.get("profile")
    if not isinstance(profile, str) or not profile.strip():
        raise ValueError(f"role {role.name!r}: carrier has no profile")
    return profile


def _builder_role(plan_meta: dict | None) -> Role:
    """The builder: the builder row of Settings > Roles, wearing the plan's own `builder:` frontmatter.

    A plan that sets `builder:` in its frontmatter builds its builder tasks on that profile, whatever the
    settings rows say -- the precedence settings.role('builder', plan_meta) has today. Only the carrier
    profile changes: the row's purpose, size, parallelism and billing stay as they are.
    """
    from . import settings      # imported here, not at the top: settings imports this module
    role = settings.get_role(BUILDER)
    if role is None:            # validate() refuses a list without the builder, so this guards a broken store only
        role = Role(name=BUILDER, purpose=settings.BUILDER_PURPOSE,
                    carrier={"kind": "hermes", "profile": settings.role(BUILDER)})
    profile = str((plan_meta or {}).get(BUILDER) or "").strip()
    if not profile:
        return role
    return replace(role, carrier={**role.carrier, "profile": profile})


def role_for(plan_meta: dict, node) -> tuple[Role, str | None]:
    """The role that builds this task, and a plain-words warning when the plan names a role nobody has.

    `node.f('role')` is read stripped and lower-cased, so `role:: Designer ` finds the 'designer' row. An
    empty role, the builder's own name, and a name no row carries all give the builder -- so a plan that
    names a role the owner has since removed, or one that is not a build role at all (reviewer, planner),
    is built by the builder rather than refused, and the warning names the role as it was resolved. A name
    that is a row gives that row, unchanged.

    The builder keeps the plan's own `builder:` frontmatter over its settings profile (see _builder_role);
    a role the owner added has no such override.
    """
    from . import settings      # imported here, not at the top: settings imports this module
    name = str(node.f("role") or "").strip().lower()
    if not name or name == BUILDER:
        return _builder_role(plan_meta), None
    role = settings.get_role(name)
    if role is not None:
        return role, None
    return _builder_role(plan_meta), f"unknown role '{name}', built by the builder"


def to_dict(role: Role) -> dict:
    """A snapshot of the role for a card: plain data, safe to store. The carrier is copied.

    `billing` is written only when it is not 'auto', so the snapshot of an ordinary role is exactly the
    dict older releases wrote (and reading one back still gives 'auto').
    """
    snap = {
        "name": role.name,
        "purpose": role.purpose,
        "carrier": dict(role.carrier),
        "parallel": role.parallel,
        "max_size": role.max_size,
        "vision": role.vision,
        "dollar_limit": role.dollar_limit,
    }
    if role.billing != "auto":
        snap["billing"] = role.billing
    return snap


def from_dict(d: dict) -> Role:
    """The Role a card snapshot (to_dict) recorded. Missing optional fields take the Role's defaults.
    The carrier is copied, so later edits to the snapshot cannot change the frozen role."""
    carrier = d["carrier"]
    return Role(
        name=d["name"],
        purpose=d["purpose"],
        carrier=dict(carrier) if isinstance(carrier, dict) else carrier,
        parallel=d.get("parallel", 1),
        max_size=d.get("max_size", "L"),
        vision=d.get("vision", False),
        dollar_limit=d.get("dollar_limit"),
        billing=d.get("billing", "auto"),
    )