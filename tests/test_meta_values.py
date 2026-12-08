"""Truth checks for the plan's own switches: Demoapp carried `autonomy: ask`, `policy.decide`
read it as `off` and nothing landed while the plan looked live — and `check` said Clean. Now an unknown
frontmatter value is an `unknown-value` error in `analyse`, and `decide` names the value it treated as off.

Adversarial (from the brief): `autonomy: Auto ` (case and whitespace) is a valid `auto`, not an error."""
from plangraph import policy
from plangraph.analysis import analyse
from plangraph.model import load_plan

PLAN = "P/Switches.md"
GREEN = {"ok": True, "criteria": [{"kind": "run", "ok": True}], "manual": [],
         "scope": {"ok": True, "outside": []}, "tamper": {"ok": True, "files": []},
         "regression": {"ok": True}, "summary": "1 check green"}
APPROVE = {"verdict": "approve", "lines": ["- crit | `pytest -q` | exit 0"], "card": "t_rev1",
           "model": "m", "probes": 1}


def plan_with(tmp_path, meta=""):
    (tmp_path / "P").mkdir(exist_ok=True)
    (tmp_path / "P" / "a.md").write_text(f"---\ntype: plan\n{meta}---\n# A\n\n## Ship\nid:: ship\n"
                                         "accept:: run: true\n")
    return load_plan(tmp_path, "P/a.md")


def unknown(plan):
    return [c for c in analyse(plan).checks if c["code"] == "unknown-value"]


def test_unknown_autonomy_is_an_error(tmp_path):
    got = unknown(plan_with(tmp_path, "autonomy: ask\n"))
    assert len(got) == 1, got
    c = got[0]
    assert c["severity"] == "error" and c["node"] is None
    assert "'ask'" in c["msg"] and "off, shadow, auto" in c["msg"], c["msg"]


def test_case_and_whitespace_autonomy_is_valid_not_an_error(tmp_path):
    # the brief's adversarial case: `Auto ` (case and trailing whitespace) is `auto`
    assert unknown(plan_with(tmp_path, "autonomy: Auto \n")) == []
    assert unknown(plan_with(tmp_path, "autonomy: SHADOW\n")) == []


def test_unknown_flow_is_an_error(tmp_path):
    got = unknown(plan_with(tmp_path, "flow: waves\n"))
    assert len(got) == 1, got
    c = got[0]
    assert c["severity"] == "error" and c["node"] is None
    assert "'waves'" in c["msg"] and "lane" in c["msg"], c["msg"]
    assert unknown(plan_with(tmp_path, "flow: lane\n")) == []


def test_unknown_autosend_is_an_error(tmp_path):
    got = unknown(plan_with(tmp_path, "autosend: maybe\n"))
    assert len(got) == 1, got
    c = got[0]
    assert c["severity"] == "error" and c["node"] is None
    assert "'maybe'" in c["msg"] and "true, false, yes, no, 1, 0" in c["msg"], c["msg"]
    assert unknown(plan_with(tmp_path, "autosend: yes\n")) == []


def test_unknown_commit_on_accept_is_an_error(tmp_path):
    got = unknown(plan_with(tmp_path, "commit_on_accept: sometimes\n"))
    assert len(got) == 1, got
    c = got[0]
    assert c["severity"] == "error" and c["node"] is None
    assert "'sometimes'" in c["msg"] and "true, false, yes, no, 1, 0" in c["msg"], c["msg"]
    assert unknown(plan_with(tmp_path, "commit_on_accept: 1\n")) == []


def test_valid_switches_together_are_not_flagged(tmp_path):
    meta = "autonomy: shadow\nflow: lane\nautosend: no\ncommit_on_accept: 0\n"
    assert unknown(plan_with(tmp_path, meta)) == []


def test_absent_switches_are_not_flagged(tmp_path):
    assert unknown(plan_with(tmp_path)) == []


def test_blank_switch_value_counts_as_absent(tmp_path):
    # every reader of these switches treats blank as absent (`str(meta.get(k) or "")`): no false error
    assert unknown(plan_with(tmp_path, "autosend:\ncommit_on_accept:\n")) == []


def test_several_unknown_switches_are_each_named(tmp_path):
    meta = "autonomy: ask\nflow: old\nautosend: quiet\ncommit_on_accept: on-merge\n"
    got = unknown(plan_with(tmp_path, meta))
    assert len(got) == 4, got
    msgs = " ".join(c["msg"] for c in got)
    assert all(s in msgs for s in ("'ask'", "'old'", "'quiet'", "'on-merge'")), msgs


# ------------------------------------------------------------------ decide --
def pick_node(want_spot: bool) -> str:
    for i in range(500):
        if policy.spot_check(PLAN, f"n{i}") == want_spot:
            return f"n{i}"
    raise AssertionError("no node found")


def node(nid, score=10):
    return {"id": nid, "plan": PLAN, "kind": "task", "code": ["src/a.py"],
            "accept": ["run: pytest -q"], "risk": {"score": score, "floors": [], "calibrated": False}}


def d(meta):
    return policy.decide(node(pick_node(False)), GREEN, APPROVE, meta, record=False)


def test_decide_unknown_autonomy_falls_back_to_off_and_says_so():
    r = d({"autonomy": "ask"})
    assert r["mode"] == "off" and r["action"] == "you" and r["would"] == "land"
    assert "unknown autonomy 'ask', treated as off" in r["reasons"], r["reasons"]


def test_decide_case_and_whitespace_autonomy_is_a_mode():
    r = d({"autonomy": "Auto "})
    assert r["mode"] == "auto" and r["action"] == "land"
    assert not any("treated as off" in x for x in r["reasons"]), r["reasons"]


def test_decide_absent_autonomy_stays_off_silently():
    # no switch, no note: the default is not an error
    r = d({})
    assert r["mode"] == "off" and not any("autonomy" in x for x in r["reasons"]), r["reasons"]
