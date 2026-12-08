"""trust ledger: rises per (profile, task type, risk band) after 8+ clean outcomes, drops on any
escaped bug, and a protected-file or deleted-test breach revokes the profile everywhere."""
from plangraph import trust
from plangraph.trust import TrustLedger, band

P, T = "builder", "task"


def led(n=0, p=P, t=T, b="low"):
    l = TrustLedger()
    for _ in range(n):
        l.clean(p, t, b)
    return l


def test_no_rise_below_eight_clean():
    assert led(7).trust(P, T, "low") == 0.0
    assert led(0).trust(P, T, "low") == 0.0


def test_rise_on_eighth_clean():
    l = led(8)
    assert l.trust(P, T, "low") > 0.0
    assert l.trust(P, T, "low") == 0.25


def test_rises_every_eight_and_caps():
    assert led(16).trust(P, T, "low") == 0.5
    assert led(24).trust(P, T, "low") == 0.75
    assert led(32).trust(P, T, "low") == 1.0
    assert led(40).trust(P, T, "low") == 1.0   # past the cap: stays there


def test_cells_are_independent():
    l = led(8)
    assert l.trust(P, T, "low") == 0.25
    assert l.trust(P, T, "medium") == 0.0      # same profile, other band
    assert l.trust(P, "review", "low") == 0.0  # same profile, other task type
    assert l.trust("reviewer", T, "low") == 0.0  # other profile


def test_escaped_bug_drops_the_cell():
    l = led(16)
    assert l.trust(P, T, "low") == 0.5
    l.escaped_bug(P, T, "low", why="hidden check failed after landing")
    assert l.trust(P, T, "low") == 0.0
    c = l.cell(P, T, "low")
    assert c["escaped"] == 1
    assert c["last_escape"] == "hidden check failed after landing"


def test_escaped_bug_only_drops_its_cell():
    l = TrustLedger()
    for _ in range(8):
        l.clean(P, T, "low")
        l.clean(P, T, "medium")
        l.clean("reviewer", T, "low")
    l.escaped_bug(P, T, "low")
    assert l.trust(P, T, "low") == 0.0
    assert l.trust(P, T, "medium") == 0.25
    assert l.trust("reviewer", T, "low") == 0.25


def test_trust_reearned_from_scratch_after_escape():
    l = led(16)
    l.escaped_bug(P, T, "low")
    assert l.trust(P, T, "low") == 0.0
    for _ in range(8):
        l.clean(P, T, "low")
    assert l.trust(P, T, "low") == 0.25   # a fresh run of 8, not the old 16


def test_protected_file_breach_revokes_everywhere():
    l = TrustLedger()
    for _ in range(16):
        l.clean(P, T, "low")
    for _ in range(8):
        l.clean(P, "review", "high")
        l.clean("reviewer", T, "low")
    assert l.trust(P, T, "low") == 0.5
    l.breach(P, "protected", file="plangraph/ops.py")
    assert l.is_revoked(P) is True
    b = l.breach_of(P)
    assert b is not None and b["kind"] == "protected"
    assert l.trust(P, T, "low") == 0.0
    assert l.trust(P, "review", "high") == 0.0
    assert l.trust(P, "review", "low") == 0.0       # even cells with no history
    assert l.trust("reviewer", T, "low") == 0.25    # other profiles untouched


def test_deleted_test_breach_revokes_everywhere():
    l = led(8)
    l.breach(P, "deleted-test", file="tests/test_policy.py")
    assert l.is_revoked(P) is True
    b = l.breach_of(P)
    assert b is not None and b["file"] == "tests/test_policy.py"
    assert l.trust(P, T, "low") == 0.0


def test_revoked_profile_earns_nothing():
    l = led(8)
    l.breach(P, "protected")
    for _ in range(16):
        l.clean(P, T, "low")
    assert l.trust(P, T, "low") == 0.0


def test_reinstate_starts_from_zero():
    l = led(16)
    l.breach(P, "deleted-test", file="tests/test_trust.py")
    l.reinstate(P)
    assert l.is_revoked(P) is False
    assert l.breach_of(P) is None
    assert l.trust(P, T, "low") == 0.0
    for _ in range(8):
        l.clean(P, T, "low")
    assert l.trust(P, T, "low") == 0.25


def test_band_from_risk_score():
    assert band(0) == "low"
    assert band(24) == "low"
    assert band(25) == "medium"
    assert band(54) == "medium"
    assert band(55) == "high"
    assert band(100) == "high"
    assert band(None) == "unknown"


def test_unknown_band_is_its_own_cell():
    l = led(8, b="unknown")
    assert l.trust(P, T, "unknown") == 0.25
    assert l.trust(P, T, "low") == 0.0


def test_profile_summary_shape():
    l = led(16)
    l.breach(P, "protected", file="plangraph/ops.py")
    s = l.profile(P)
    assert s["revoked"] is True
    assert s["breach"]["kind"] == "protected"
    assert s["breach"]["file"] == "plangraph/ops.py"
    assert s["cells"]["task/low"]["trust"] == 0.0
    assert "task/medium" not in s["cells"]


def test_bad_inputs_are_rejected():
    l = TrustLedger()
    for bad in (lambda: l.clean("", T, "low"),
                lambda: l.clean(P, "", "low"),
                lambda: l.clean(P, T, "extreme"),
                lambda: l.escaped_bug(P, T, "extreme"),
                lambda: l.breach(P, "nuke"),
                lambda: l.breach("", "protected"),
                lambda: l.trust(P, T, "nope"),
                lambda: band("high")):
        try:
            bad()
        except ValueError:
            pass
        else:
            raise AssertionError("expected ValueError")


def test_roundtrip_preserves_state():
    l = TrustLedger()
    for _ in range(16):
        l.clean(P, T, "low")
    l.escaped_bug(P, T, "medium")
    l.breach("reviewer", "protected", file="plangraph/ops.py")
    l2 = TrustLedger.from_dict(l.to_dict())
    assert l2.trust(P, T, "low") == 0.5
    assert l2.cell(P, T, "low")["clean"] == 16
    assert l2.cell(P, T, "medium")["escaped"] == 1
    assert l2.trust(P, T, "medium") == 0.0
    assert l2.is_revoked("reviewer") is True
    assert l2.trust("reviewer", T, "low") == 0.0
    assert l2.to_dict() == l.to_dict()


def test_roundtrip_rejects_foreign_state():
    for bad in ({"cells": [{"profile": "x", "task_type": "t", "band": "weird"}]},
                {"cells": [{"profile": "x", "task_type": "t", "band": "low", "clean": -1}]},
                {"cells": [{"profile": "x", "task_type": "t", "band": "low", "clean": "many"}]},
                {"revoked": [{"profile": "x", "kind": "nuke"}]}):
        try:
            TrustLedger.from_dict(bad)
        except ValueError:
            pass
        else:
            raise AssertionError(f"expected ValueError for {bad}")
