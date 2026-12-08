"""Trust ledger: how much autonomy each worker profile has earned.

Trust lives in cells of (profile, task type, risk band): a profile that is
reliable at low-risk work is not a profile to loosen on high-risk work, and
the same profile can earn separate trust for separate kinds of work. The
plan's "Trust ledger" node sets the rules:

- clean outcomes accumulate per cell, and every CLEAN_EVERY (8) of them raise
  the cell's trust by STEP (0.25, capped at MAX_TRUST);
- any escaped bug -- a bug that got past the checks and the reviewer and was
  found after the work landed -- drops that cell to zero, and the profile
  earns its trust back from scratch;
- a breach -- a protected-file change or a deleted test -- revokes the
  profile everywhere: every cell of that profile is zeroed and the profile
  is flagged revoked until the owner reinstates it.

The ledger is pure state: no vault, no journal, no filesystem. Callers
(policy, service, the owner) persist it with to_dict / from_dict and
decide which upstream event is which:

- verify green + reviewer approve, hidden checks green    -> clean()
- a holdout or post-landing failure in work that already   -> escaped_bug()
  landed
- verify scope breach on a protected file, or a deleted    -> breach()
  test

Trust is a float in [0, 1]; downstream policy reads it with trust() and may
use it to relax tier floors, but never past the plan's autonomy and the
owner-set ceiling.
"""
from __future__ import annotations

CLEAN_EVERY = 8       # clean outcomes per trust rise (plan: "rises after 8+ clean outcomes")
STEP = 0.25           # trust gained per rise: four clean runs of 8 reach the cap
MAX_TRUST = 1.0

RISK_BANDS = ("low", "medium", "high", "unknown")
BAND_LOW_BELOW = 25   # same thresholds policy uses for its tier floors
BAND_HIGH_FROM = 55

BREACH_KINDS = ("protected", "deleted-test")


def band(score: object) -> str:
    """Risk band for a risk score (risk.py's 0..100); a node without a score is "unknown".

    Non-numeric scores are a caller bug and raise ValueError.
    """
    if score is None:
        return "unknown"
    try:
        s = float(str(score))
    except (TypeError, ValueError):
        raise ValueError(f"risk score {score!r} is not a number")
    if s < BAND_LOW_BELOW:
        return "low"
    if s < BAND_HIGH_FROM:
        return "medium"
    return "high"


def _blank_cell(profile: str, task_type: str, b: str) -> dict:
    return {"profile": profile, "task_type": task_type, "band": b,
            "clean": 0, "escaped": 0, "trust": 0.0}


class TrustLedger:
    """One ledger per plan repo (persisted by its owner; see to_dict/from_dict)."""

    def __init__(self) -> None:
        self._cells: dict[tuple[str, str, str], dict] = {}
        self._revoked: dict[str, dict] = {}   # profile -> breach record

    # -- validation -----------------------------------------------------------

    @staticmethod
    def _check(profile: object, task_type: object, b: object) -> tuple[str, str, str]:
        profile = str(profile or "").strip()
        task_type = str(task_type or "").strip().lower()
        b = str(b or "").strip().lower()
        if not profile:
            raise ValueError("profile is required")
        if not task_type:
            raise ValueError("task type is required")
        if b not in RISK_BANDS:
            raise ValueError(f"risk band must be one of {RISK_BANDS}, got {b!r}")
        return profile, task_type, b

    def _cell(self, profile: str, task_type: str, b: str) -> dict:
        key = (profile, task_type, b)
        if key not in self._cells:
            self._cells[key] = _blank_cell(profile, task_type, b)
        return self._cells[key]

    # -- events ---------------------------------------------------------------

    def clean(self, profile: str, task_type: str, band: str) -> dict:
        """One clean outcome (checks green, reviewer approved, no breach).

        Trust rises by STEP every CLEAN_EVERY accumulations; a revoked
        profile accumulates nothing. Returns the cell after the update.
        """
        profile, task_type, band = self._check(profile, task_type, band)
        c = self._cell(profile, task_type, band)
        if profile not in self._revoked:
            c["clean"] += 1
            if c["clean"] % CLEAN_EVERY == 0:
                c["trust"] = round(min(MAX_TRUST, c["trust"] + STEP), 4)
        return dict(c)

    def escaped_bug(self, profile: str, task_type: str, band: str, why: str = "") -> dict:
        """A bug that got past checks and review: that cell drops to zero.

        The accumulation resets too, so the profile earns the same trust back
        from scratch. Returns the cell after the update.
        """
        profile, task_type, band = self._check(profile, task_type, band)
        c = self._cell(profile, task_type, band)
        c["escaped"] += 1
        c["trust"] = 0.0
        c["clean"] = 0
        if why:
            c["last_escape"] = str(why)[:200]
        return dict(c)

    def breach(self, profile: str, kind: str, file: str = "") -> dict:
        """A protected-file change or a deleted test: revoke the profile everywhere.

        Every cell of the profile is zeroed and it is flagged revoked; no
        outcome raises anything until the owner reinstates it. Returns
        the profile summary.
        """
        profile = str(profile or "").strip()
        if not profile:
            raise ValueError("profile is required")
        kind = str(kind or "").strip().lower()
        if kind not in BREACH_KINDS:
            raise ValueError(f"breach kind must be one of {BREACH_KINDS}, got {kind!r}")
        for c in self._cells.values():
            if c["profile"] == profile:
                c["trust"] = 0.0
                c["clean"] = 0
        self._revoked[profile] = {"kind": kind, "file": str(file or "").strip()}
        return self.profile(profile)

    # -- reads -----------------------------------------------------------------

    def trust(self, profile: str, task_type: str, band: str) -> float:
        """Trust in [0, 1] for the cell; 0.0 while the profile is revoked or it has no history."""
        profile, task_type, band = self._check(profile, task_type, band)
        if profile in self._revoked:
            return 0.0
        c = self._cells.get((profile, task_type, band))
        return float(c["trust"]) if c else 0.0

    def cell(self, profile: str, task_type: str, band: str) -> dict:
        """The cell (empty history if never recorded) plus the profile's revoked flag."""
        profile, task_type, band = self._check(profile, task_type, band)
        c = self._cells.get((profile, task_type, band))
        out = dict(c) if c else _blank_cell(profile, task_type, band)
        out["revoked"] = self.is_revoked(profile)
        return out

    def is_revoked(self, profile: str) -> bool:
        return str(profile or "").strip() in self._revoked

    def breach_of(self, profile: str) -> dict | None:
        """The recorded breach for a revoked profile (kind, file), else None."""
        r = self._revoked.get(str(profile or "").strip())
        return dict(r) if r else None

    def profile(self, profile: str) -> dict:
        """Dashboard shape: revoked flag, the breach if any, and one row per cell."""
        profile = str(profile or "").strip()
        if not profile:
            raise ValueError("profile is required")
        cells = {}
        for (p, t, b), c in sorted(self._cells.items(), key=lambda kv: (kv[0][0], kv[0][1], kv[0][2])):
            if p == profile:
                cells[f"{t}/{b}"] = {"clean": c["clean"], "escaped": c["escaped"], "trust": c["trust"]}
        rev = self._revoked.get(profile)
        return {"profile": profile, "revoked": rev is not None,
                "breach": dict(rev) if rev else None, "cells": cells}

    # -- owner acts --------------------------------------------------------------

    def reinstate(self, profile: str) -> dict:
        """The owner re-admits a revoked profile: the flag clears and it starts from zero."""
        profile = str(profile or "").strip()
        if not profile:
            raise ValueError("profile is required")
        self._revoked.pop(profile, None)
        for c in self._cells.values():
            if c["profile"] == profile:
                c["trust"] = 0.0
                c["clean"] = 0
                c["escaped"] = 0
                c.pop("last_escape", None)
        return self.profile(profile)

    # -- persistence ---------------------------------------------------------------

    def to_dict(self) -> dict:
        """JSON-able snapshot for the caller's store."""
        return {"cells": [dict(c) for c in self._cells.values()],
                "revoked": [dict(r, profile=p) for p, r in sorted(self._revoked.items())]}

    @classmethod
    def from_dict(cls, d: dict) -> "TrustLedger":
        """Round-trip of to_dict; rejects anything not in that shape."""
        led = cls()
        if not isinstance(d, dict):
            raise ValueError("ledger is not an object")
        for c in d.get("cells") or []:
            if not isinstance(c, dict):
                raise ValueError("cell is not an object")
            profile, task_type, band = led._check(c.get("profile"), c.get("task_type"), c.get("band"))
            try:
                clean = int(c.get("clean") or 0)
                escaped = int(c.get("escaped") or 0)
                trust = float(c.get("trust") or 0.0)
            except (TypeError, ValueError):
                raise ValueError(f"cell counts must be numbers: {c!r}")
            if clean < 0 or escaped < 0:
                raise ValueError(f"cell counts must not be negative: {c!r}")
            trust = min(MAX_TRUST, max(0.0, trust))
            cell = _blank_cell(profile, task_type, band)
            cell.update({"clean": clean, "escaped": escaped, "trust": trust})
            if c.get("last_escape"):
                cell["last_escape"] = str(c["last_escape"])[:200]
            led._cells[(profile, task_type, band)] = cell
        for r in d.get("revoked") or []:
            if not isinstance(r, dict):
                raise ValueError("revoked entry is not an object")
            profile = str(r.get("profile") or "").strip()
            if not profile:
                raise ValueError("revoked entry has no profile")
            kind = str(r.get("kind") or "").strip().lower()
            if kind not in BREACH_KINDS:
                raise ValueError(f"breach kind must be one of {BREACH_KINDS}, got {kind!r}")
            led._revoked[profile] = {"kind": kind, "file": str(r.get("file") or "").strip()}
        return led
