"""Ready-held status: a ready leaf the first wave holds because it hard-clashes with a chosen
leaf reads `ready-held` in analyse() instead of `ready` — it cannot start until the other leaf
lands. A ready leaf held only by the parallel cap stays `ready`: its slot frees up as soon as
any worker finishes. Dispatch is unchanged (it reads the ready list), so a held leaf is still
eligible; the service test proves the status reaches the view.

Plan shapes (self-contained tmp vaults, no shared fixtures):
PLAN — alpha + beta share src/shared.py (hard clash); gamma, delta own unique files.
  At cap 4, wave 1 picks alpha, gamma, delta and holds beta on the clash.
  At cap 1, wave 1 picks alpha; beta is held by the clash, gamma and delta by the cap.
PLAN_CAP — six leaves, only the alpha/beta clash: at the service default cap 4,
  alpha, gamma, delta, epsilon fill the worker slots; beta is held by the clash, zeta by the cap.
PLAN_PHASES / PLAN_PHASES_MIXED — leaves grouped under phase headings; wave 1 picks
  alpha and clash-holds beta, so phase-b's kids are held-only or mixed, and the heading
  must roll up to `ready` either way.
PLAN_GATE — a `kind:: gate` leaf shares the clash file: held on the clash in wave 1, but
  human-kind leaves keep the plain `ready` read so the owner's needs prompt survives.
"""
import pytest

from plangraph.analysis import analyse
from plangraph.model import load_plan

P = "Projects/ReadyHeld/Plan.md"

PLAN = """---
type: plan
project: ReadyHeld
---
# Ready held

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

PLAN_CAP = PLAN + """
## Epsilon
status:: next
code:: src/epsilon.py
accept:: run: pytest tests/test_epsilon.py

## Zeta
status:: next
code:: src/zeta.py
accept:: run: pytest tests/test_zeta.py
"""

PLAN_ACTIVE = """---
type: plan
project: ReadyHeld
---
# Active partner

## Alpha
status:: active
code:: src/shared.py
accept:: run: pytest tests/test_alpha.py

## Beta
status:: next
code:: src/shared.py
accept:: run: pytest tests/test_beta.py
"""

PLAN_PHASES = """---
type: plan
project: ReadyHeld
---
# Phases

## Phase A
status:: next

### Alpha
status:: next
code:: src/shared.py
accept:: run: pytest tests/test_alpha.py

## Phase B
status:: next

### Beta
status:: next
code:: src/shared.py
accept:: run: pytest tests/test_beta.py
"""

PLAN_PHASES_MIXED = PLAN_PHASES + """
### Delta
status:: next
code:: src/delta.py
accept:: run: pytest tests/test_delta.py
"""

PLAN_GATE = """---
type: plan
project: ReadyHeld
---
# Human clash

## Alpha
status:: next
code:: src/shared.py
accept:: run: pytest tests/test_alpha.py

## Gate G
kind:: gate
status:: next
code:: src/shared.py
accept:: you: confirm the shared module works
"""


def _write(vault, body):
    p = vault / P
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(body, encoding="utf-8")
    return P


@pytest.fixture()
def vault(tmp_path):
    d = tmp_path / "vault"
    d.mkdir()
    return d


def _analysis(vault, max_parallel=4):
    return analyse(load_plan(vault, P), max_parallel=max_parallel)


def test_clash_held_ready_leaf_reads_ready_held(vault):
    _write(vault, PLAN)
    an = _analysis(vault)
    # wave 1 started the non-clashing leaves and held beta on the clash
    assert an.waves[0]["nodes"] == ["alpha", "gamma", "delta"]
    deferred = [d["node"] for d in an.waves[0]["deferred"]]
    assert deferred == ["beta"]
    assert an.waves[0]["deferred"][0]["reason"] == "clash"
    assert an.eff_status["beta"] == "ready-held"
    # the leaves the wave starts stay plain ready
    for nid in ("alpha", "gamma", "delta"):
        assert an.eff_status[nid] == "ready"
    # dispatch is unchanged: the held leaf is still in the ready list
    assert "beta" in an.ready


def test_parallel_cap_held_leaf_stays_ready(vault):
    """Adversarial: a ready leaf the first wave holds ONLY because the parallel cap is full
    is plain ready — not ready-held."""
    _write(vault, PLAN_CAP)
    an = _analysis(vault)  # cap 4
    w1 = an.waves[0]
    assert w1["nodes"] == ["alpha", "gamma", "delta", "epsilon"]
    zeta = next(d for d in w1["deferred"] if d["node"] == "zeta")
    assert zeta["reason"] == "parallel limit"
    assert an.eff_status["zeta"] == "ready"
    # the clash-held leaf in the same wave is the only ready-held one
    assert an.eff_status["beta"] == "ready-held"
    for nid in ("alpha", "gamma", "delta", "epsilon"):
        assert an.eff_status[nid] == "ready"


def test_clash_and_cap_together_at_cap_one(vault):
    """Cap 1: beta both clashes with alpha and would exceed the cap. The clash arm wins the
    reason, so beta is ready-held; gamma and delta, held by the cap alone, stay ready."""
    _write(vault, PLAN)
    an = _analysis(vault, max_parallel=1)
    w1 = an.waves[0]
    assert w1["nodes"] == ["alpha"]
    reasons = {d["node"]: d["reason"] for d in w1["deferred"]}
    assert reasons == {"beta": "clash", "gamma": "parallel limit", "delta": "parallel limit"}
    assert an.eff_status["beta"] == "ready-held"
    assert an.eff_status["gamma"] == "ready"
    assert an.eff_status["delta"] == "ready"
    assert an.eff_status["alpha"] == "ready"


def test_active_clash_partner_keeps_its_status(vault):
    """ready-held only ever replaces the `ready` read: a leaf the first wave holds on the
    clash that is not in the ready list (status active) keeps its own status."""
    _write(vault, PLAN_ACTIVE)
    an = _analysis(vault)
    assert "beta" in an.ready and "alpha" not in an.ready
    assert an.eff_status["alpha"] == "active"
    assert an.eff_status["beta"] == "ready-held"


def test_no_deferrals_no_ready_held(vault):
    """A wave with nothing deferred: every ready leaf stays ready, and a plan with no waves
    at all analyses without error."""
    _write(vault, PLAN[:PLAN.index("## Beta")])
    an = _analysis(vault)
    assert an.waves[0]["nodes"] == ["alpha"]
    assert an.waves[0]["deferred"] == []
    assert an.eff_status["alpha"] == "ready"
    assert "ready-held" not in an.eff_status.values()
    body = PLAN.replace("# Ready held\n", "# Empty plan\n")
    body = body[:body.index("## Alpha")]
    _write(vault, body)
    an = _analysis(vault)
    assert an.waves == []
    assert "ready-held" not in an.eff_status.values()


def test_service_view_reports_ready_held(vault, monkeypatch):
    """End-to-end through service.view (default max_parallel=4): the clash-held leaf reports
    ready-held, the cap-held leaf reports ready, and the held leaf stays in the ready list the
    dispatch reads."""
    from plangraph import service

    monkeypatch.setattr(service, "VAULT", vault)
    _write(vault, PLAN_CAP)
    nodes = {n["id"]: n for n in service.view(P, overlays=False)["nodes"]}
    assert nodes["beta"]["eff"] == "ready-held"
    assert nodes["zeta"]["eff"] == "ready"
    for nid in ("alpha", "gamma", "delta", "epsilon"):
        assert nodes[nid]["eff"] == "ready"
    assert nodes["beta"]["ready"] is True
    assert nodes["zeta"]["ready"] is True


def test_parent_whose_only_held_kids_roll_up_ready(vault):
    """A phase whose only open leaf is clash-held rolls up to `ready`, not to its literal
    heading status — before ready-held existed the held leaf itself read `ready`, so the
    parent's read must be unchanged by the new leaf status."""
    _write(vault, PLAN_PHASES)
    an = _analysis(vault)
    assert an.waves[0]["nodes"] == ["alpha"]
    deferred = [d["node"] for d in an.waves[0]["deferred"]]
    assert deferred == ["beta"]
    assert an.waves[0]["deferred"][0]["reason"] == "clash"
    assert an.eff_status["alpha"] == "ready"
    assert an.eff_status["beta"] == "ready-held"
    # phase-b carries `status:: next`; the rollup must not fall through to that literal
    assert an.eff_status["phase-b"] == "ready"
    assert an.eff_status["phase-a"] == "ready"


def test_parent_with_mixed_ready_and_held_kids_rolls_up_ready(vault):
    """A phase holding one clash-held leaf alongside a plain ready leaf reads `ready`."""
    _write(vault, PLAN_PHASES_MIXED)
    an = _analysis(vault)
    assert an.eff_status["beta"] == "ready-held"
    assert an.eff_status["delta"] == "ready"
    assert an.eff_status["phase-b"] == "ready"
    assert an.eff_status["phase-a"] == "ready"


def test_human_gate_held_on_clash_stays_ready(vault, monkeypatch):
    """A gate the first wave holds on a clash keeps the plain `ready` read (not ready-held),
    so needs.py still raises the owner's 'Your check' item for it — needs.py prompts only
    for eff in (ready, review, blocked), and a ready-held gate would drop out of the owner's
    needs list. The gate stays dispatch-invisible as before: it is in the ready list but the
    wave never counts it as a worker slot."""
    from plangraph import needs, service

    monkeypatch.setattr(service, "VAULT", vault)
    _write(vault, PLAN_GATE)
    an = _analysis(vault)
    held = [d for d in an.waves[0]["deferred"] if d["node"] == "gate-g"]
    assert held and held[0]["reason"] == "clash"
    assert an.eff_status["gate-g"] == "ready"
    assert an.eff_status["alpha"] == "ready"
    assert "gate-g" in an.ready
    nodes = {n["id"]: n for n in service.view(P, overlays=False)["nodes"]}
    assert nodes["gate-g"]["eff"] == "ready"
    assert needs._need(nodes["gate-g"], "manual") == ("check", "Your check")
