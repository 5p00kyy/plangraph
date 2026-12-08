"""Wave deferral reasons: every deferred leaf the conflict-aware wave builder can't start this
wave carries a `reason` — 'clash' when it hard-clashes with a chosen leaf, 'parallel limit' when
it is held only because the max_parallel worker slots are full. The service held map (service.py)
reads that reason and falls back to `d.get("reason", "clash")`, which would mask a reasonless
parallel-cap entry as a clash — so these tests assert the EXACT string, and the service test
proves the API passes it through.

Plan shapes (both self-contained tmp vaults, no shared fixtures):

PLAN — four independent ready leaves, max_parallel=1:
  alpha + beta share src/shared.py (hard clash); gamma, delta own unique files.
  Wave 1 picks alpha; beta is held by the clash AND over the cap (clash arm is first);
  gamma and delta are held by the cap alone.
PLAN_API — six leaves under the service default max_parallel=4:
  alpha + beta clash on src/shared.py; gamma, delta, epsilon fill the four worker slots;
  zeta is held by the cap alone.
"""
import pytest

from plangraph.analysis import analyse
from plangraph.model import load_plan

P = "Projects/DeferralReason/Plan.md"

PLAN = """---
type: plan
project: DeferralReason
---
# Deferral reasons

## Alpha
status:: next
code:: src/shared.py
accept:: run: pytest tests/test_alpha.py

## Beta
status:: next
code:: src/shared.py
accept:: run: pytest tests/test_beta.py

## Gamma
status:: next
code:: src/gamma.py
accept:: run: pytest tests/test_gamma.py

## Delta
status:: next
code:: src/delta.py
accept:: run: pytest tests/test_delta.py
"""

# Six leaves so the cap alone (default max_parallel=4) holds zeta in the service view.
PLAN_API = PLAN + """
## Epsilon
status:: next
code:: src/epsilon.py
accept:: run: pytest tests/test_epsilon.py

## Zeta
status:: next
code:: src/zeta.py
accept:: run: pytest tests/test_zeta.py
"""


def _write(vault, body, rel=P):
    p = vault / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(body, encoding="utf-8")
    return rel


@pytest.fixture()
def vault(tmp_path):
    d = tmp_path / "vault"
    d.mkdir()
    return d


def _analysis(vault):
    return analyse(load_plan(vault, P), max_parallel=1)


def test_clash_deferred_carries_reason_clash(vault):
    _write(vault, PLAN)
    w1 = _analysis(vault).waves[0]
    assert w1["nodes"] == ["alpha"]
    entry = next(d for d in w1["deferred"] if d["node"] == "beta")
    # a leaf held because it hard-clashes with a chosen leaf
    assert entry["reason"] == "clash"
    assert entry["because"] == "alpha"


def test_parallel_cap_deferred_carries_parallel_limit(vault):
    _write(vault, PLAN)
    w1 = _analysis(vault).waves[0]
    # gamma and delta clash with nothing: held ONLY because the one worker slot is full
    cap_held = [d for d in w1["deferred"] if d["node"] in ("gamma", "delta")]
    assert [d["node"] for d in cap_held] == ["gamma", "delta"]
    for d in cap_held:
        # the exact string — not blank, not None, not 'clash'
        assert d["reason"] == "parallel limit"
        assert d["because"] is None


def test_clash_and_cap_together_carries_exactly_one_clash_reason(vault):
    """The adversarial case: beta both clashes with alpha and would exceed the cap (workers=1
    >= max_parallel=1). The clash arm is evaluated first, so the entry carries exactly one
    reason, 'clash' — the parallel-cap arm must not also write to it."""
    _write(vault, PLAN)
    w1 = _analysis(vault).waves[0]
    entry = next(d for d in w1["deferred"] if d["node"] == "beta")
    assert set(entry) == {"node", "because", "reason"}  # one reason field, nothing else
    assert entry["reason"] == "clash"
    assert entry["reason"] != "parallel limit"


def test_every_deferred_entry_in_every_wave_carries_a_reason(vault):
    """Flatten all deferrals: every entry must carry a reason from the closed set. A
    reasonless arm (missing key or blank string) fails membership — the fallback in the
    service held map would otherwise hide it behind 'clash'."""
    _write(vault, PLAN)
    deferred = [d for w in _analysis(vault).waves for d in w["deferred"]]
    assert deferred, "cap of 1 with four ready leaves must defer something"
    for d in deferred:
        assert d["reason"] in {"clash", "parallel limit"}, d


def test_service_held_map_passes_the_exact_reasons(vault, monkeypatch):
    """End-to-end through service.view (default max_parallel=4): the held map's reason is the
    wave builder's reason, not the 'clash' fallback."""
    from plangraph import service

    monkeypatch.setattr(service, "VAULT", vault)
    _write(vault, PLAN_API)
    nodes = {n["id"]: n for n in service.view(P, overlays=False)["nodes"]}

    # the clash-held node: exact reason, held in wave 1, with the shared file
    held = nodes["beta"]["held"]
    assert held is not None
    assert held["reason"] == "clash"
    assert held["because"] == "alpha"
    assert held["wave"] == 1
    assert "src/shared.py" in held["files"]

    # the cap-only node: the exact 'parallel limit' string, held in wave 1
    held = nodes["zeta"]["held"]
    assert held is not None
    assert held["reason"] == "parallel limit"
    assert held["because"] is None
    assert held["wave"] == 1

    # the four chosen workers are not held at all
    for nid in ("alpha", "gamma", "delta", "epsilon"):
        assert nodes[nid]["held"] is None
