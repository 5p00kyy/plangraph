"""policy.decide tier table, shadow/off semantics, rework-once, spot check; parse_verdict."""
import pytest

from plangraph import journal, policy

PLAN = "P/Policy.md"
GREEN = {"ok": True, "criteria": [{"kind": "run", "ok": True}], "manual": [],
         "scope": {"ok": True, "outside": []}, "tamper": {"ok": True, "files": []},
         "regression": {"ok": True}, "summary": "1 check green"}
APPROVE = {"verdict": "approve", "lines": ["- crit | `pytest -q` | exit 0"], "card": "t_rev1", "model": "m", "probes": 1}


def pick_node(want_spot: bool, plan: str = PLAN) -> str:
    for i in range(500):
        if policy.spot_check(plan, f"n{i}") == want_spot:
            return f"n{i}"
    raise AssertionError("no node found")


def node(nid, score=10, floors=(), accept=("run: pytest -q",), kind="task", code=("src/a.py",)):
    return {"id": nid, "plan": PLAN, "kind": kind, "code": list(code), "accept": list(accept),
            "risk": {"score": score, "floors": list(floors), "calibrated": False}}


def auto(**kw):
    return {"autonomy": "auto", **kw}


@pytest.fixture()
def clean(tmp_path, monkeypatch):
    monkeypatch.setenv("PLANGRAPH_JOURNAL_DIR", str(tmp_path / "j"))


def d(n, v=GREEN, r=APPROVE, meta=None, **kw):
    return policy.decide(n, v, r, auto() if meta is None else meta, **kw)


def test_tier_table(clean):
    n0 = pick_node(False)
    r = d(node(n0, 10))
    assert (r["tier"], r["action"], r["would"], r["mode"]) == ("T0", "land", "land", "auto")
    assert d(node(n0, 30))["tier"] == "T1" and d(node(n0, 30))["action"] == "digest"
    assert d(node(n0, 24))["tier"] == "T0" and d(node(n0, 25))["tier"] == "T1"
    assert d(node(n0, 54))["tier"] == "T1" and d(node(n0, 55))["tier"] == "T2"
    r = d(node(n0, 80))
    assert (r["tier"], r["action"]) == ("T2", "you")
    assert d(node(n0, 10, floors=[{"tier": "T3", "why": "x"}]))["tier"] == "T3"
    assert d(node(n0, 10, floors=[{"tier": "T2", "why": "x"}]))["tier"] == "T2"
    assert d(node(n0, 10, floors=[{"tier": "T3", "why": "x"}]))["action"] == "stop"


def test_missing_risk_or_review_caps_at_t1(clean):
    n0 = pick_node(False)
    n = node(n0)
    del n["risk"]
    assert d(n)["tier"] == "T1"
    assert d(node(n0), r=None)["tier"] == "T1"
    assert d(node(n0), r=None, meta=auto(review_required="false"))["tier"] == "T0"


def test_you_line_caps_at_t2(clean):
    n0 = pick_node(False)
    r = d(node(n0, 5, accept=("run: pytest -q", "you: it feels snappy")))
    assert r["tier"] == "T2" and any("only a person can check" in x for x in r["reasons"])
    assert d(node(n0, 5, accept=()))["tier"] == "T2"
    assert d(node(n0, 5, accept=("you: it feels snappy",)))["tier"] == "T2"          # nothing a machine runs either


def test_prose_accept_line_is_a_note_not_a_manual_floor(clean):
    n0 = pick_node(False)
    n = node(n0, 5, accept=("run: pytest -q", "it feels snappy"))
    r = d(n)
    assert r["tier"] == "T0" and not any("only a person" in x for x in r["reasons"])
    assert any("no machine runs" in x for x in r["reasons"])
    assert d(node(n0, 5, accept=("it feels snappy",)))["tier"] == "T2"             # still nothing a machine runs
    assert d(n, v={**GREEN, "notes": ["it feels snappy"]})["tier"] == "T0"


def test_legacy_manual_restores_the_old_floor(clean):
    n0 = pick_node(False)
    r = d(node(n0, 5, accept=("run: pytest -q", "it feels snappy")), meta=auto(legacy_manual="true"))
    assert r["tier"] == "T2" and any("only a person can check" in x for x in r["reasons"])


def test_red_verification_scope_tamper_regression_are_t3(clean):
    n0 = pick_node(False)
    for patch in ({"ok": False, "criteria": [{"ok": False, "source_line": "run: pytest"}]},
                  {"scope": {"ok": False, "outside": ["x.py"]}},
                  {"tamper": {"ok": False, "files": ["tests/t.py"]}},
                  {"regression": {"ok": False}}):
        r = d(node(n0, 0), v={**GREEN, **patch})
        assert r["tier"] == "T3" and r["action"] == "stop", patch
    assert d(node(n0, 0), v=None)["tier"] == "T2"          # nothing to go on


def test_risk_never_overrides_verification(clean):
    n0 = pick_node(False)
    assert d(node(n0, 0), v={**GREEN, "ok": False})["tier"] == "T3"


def test_protected_files_and_human_kinds_are_t3(clean):
    n0 = pick_node(False)
    r = d(node(n0, 0, code=("src/locked.py",)), meta=auto(protected="src/locked.py, db/*.sql"))
    assert r["tier"] == "T3" and any("protected" in x for x in r["reasons"])
    assert d(node(n0, 0, code=("db/001.sql",)), meta=auto(protected="db/*.sql"))["tier"] == "T3"
    assert d(node(n0, 0, code=("src/ok.py",)), meta=auto(protected="src/locked.py"))["tier"] == "T0"
    assert d(node(n0, 0, kind="decision"))["tier"] == "T3"


def test_review_block_is_t3(clean):
    n0 = pick_node(False)
    r = d(node(n0, 0), r={**APPROVE, "verdict": "block", "lines": ["touches ops.py"]})
    assert r["tier"] == "T3" and r["action"] == "stop"


def test_review_without_probe_does_not_count_as_approval(clean):
    n0 = pick_node(False)
    assert d(node(n0, 0), r={**APPROVE, "probes": 0})["tier"] == "T2"
    assert d(node(n0, 0), r={k: v for k, v in APPROVE.items() if k != "probes"})["tier"] == "T0"  # tolerate old shape
    assert d(node(n0, 0), r={"verdict": "unknown"})["tier"] == "T2"


def test_changes_means_rework_once_then_t3(clean):
    n0 = pick_node(False)
    ch = {**APPROVE, "verdict": "changes", "lines": ["fix the edge case"], "card": "t_rev1"}
    r = d(node(n0, 0), r=ch)
    assert (r["action"], r["tier"], r["would"]) == ("rework", "T2", "rework")
    journal.review_verdict(PLAN, n0, "changes", card="t_rev1")          # first round recorded
    r = d(node(n0, 0), r=ch)                                            # same card: still the first round
    assert r["action"] == "rework"
    journal.review_verdict(PLAN, n0, "changes", card="t_rev2")          # a second round happened
    r = d(node(n0, 0), r={**ch, "card": "t_rev3"})
    assert (r["tier"], r["action"]) == ("T3", "stop") and any("again" in x for x in r["reasons"])
    other = d(node(pick_node(False, PLAN) + "x", 0), r=ch)              # other nodes unaffected
    assert other["action"] == "rework"


def test_shadow_and_off_always_you_but_would_is_set(clean):
    n0 = pick_node(False)
    for mode in ("shadow", "off"):
        r = d(node(n0, 10), meta={"autonomy": mode})
        assert (r["action"], r["mode"], r["would"], r["tier"]) == ("you", mode, "land", "T0")
        r = d(node(n0, 10, floors=[{"tier": "T3", "why": "x"}]), meta={"autonomy": mode})
        assert (r["action"], r["would"]) == ("you", "stop")
        r = d(node(n0, 10), r={**APPROVE, "verdict": "changes", "card": "c9"}, meta={"autonomy": mode})
        assert (r["action"], r["would"]) == ("you", "rework")
    for meta in ({}, {"autonomy": ""}, {"autonomy": "banana"}, None):
        r = policy.decide(node(n0, 10), GREEN, APPROVE, meta or {})
        assert r["mode"] == "off" and r["action"] == "you" and r["would"] == "land"


def test_spot_check_is_deterministic_and_one_in_five(clean):
    assert [policy.spot_check(PLAN, f"n{i}") for i in range(50)] == [policy.spot_check(PLAN, f"n{i}") for i in range(50)]
    hits = sum(policy.spot_check(PLAN, f"n{i}") for i in range(1000))
    assert 150 < hits < 250
    s = pick_node(True)
    r = d(node(s, 5))
    assert r["tier"] == "T1" and r["would"] == "digest" and any("audit sample" in x for x in r["reasons"])
    assert d(node(s, 5), meta={"autonomy": "shadow"})["would"] == "digest"
    # a spot check never rescues a stop
    assert d(node(s, 5, floors=[{"tier": "T3", "why": "x"}]))["tier"] == "T3"


def test_ceiling(clean):
    assert d(node(pick_node(False), 0), meta=auto(ceiling="T1"))["tier"] == "T1"


def test_decision_is_journaled(clean):
    n0 = pick_node(False)
    r = d(node(n0, 10), meta={"autonomy": "shadow"})
    ev = journal.read_entries(PLAN, kinds=["decision.made"])
    assert len(ev) == 1 and ev[0]["node"] == n0
    assert (ev[0]["tier"], ev[0]["action"], ev[0]["would"], ev[0]["mode"]) == (r["tier"], "you", "land", "shadow")
    assert ev[0]["reasons"] == r["reasons"]
    d(node(n0, 10), record=False)
    assert len(journal.read_entries(PLAN, kinds=["decision.made"])) == 1


def test_tolerates_sparse_inputs(clean):
    r = policy.decide({}, None, None, {})
    assert r["mode"] == "off" and r["action"] == "you" and r["tier"] in ("T2", "T3")
    assert policy.decide({"id": "x", "risk": {"score": "wat"}}, {}, {"verdict": "???"}, {"autonomy": "auto"})["tier"] != "T0"


# ------------------------------------------------------------------ parse_verdict --
def test_parse_verdict_plain():
    r = policy.parse_verdict("VERDICT: approve\n- all tests pass | `pytest -q` | exit 0, 12 passed\n- no stray files | `git status` | clean",
                             card="t_1", model="m")
    assert r["verdict"] == "approve" and r["parsed"] and r["card"] == "t_1" and r["model"] == "m"
    assert len(r["lines"]) == 2 and r["probes"] == 2 and r["lines"][0].startswith("all tests pass")


@pytest.mark.parametrize("text,want", [
    ("verdict: CHANGES\n- x", "changes"),
    ("**VERDICT:** Approve\n", "approve"),
    ("## Verdict: block\n", "block"),
    ("> **Verdict**: `changes`\n", "changes"),
    ("VERDICT - Blocked\n", "block"),
    ("\n\n  VERDICT: approve.\n", "approve"),
    ("Verdict: reject\n", "block"),
    # a verdict line buried under a preamble is still the verdict (the old parser only read the first line)
    ("Review of the build\n\nVERDICT: approve\n- all tests pass | `pytest -q` | exit 0, 12 passed", "approve"),
    ("Some prose first.\nMore prose.\n\n### Verdict: changes\n- fix the edge case", "changes"),
    # only the first word after VERDICT: counts; the rest of the sentence is ignored
    ("VERDICT: approve with one nit\n- the nit", "approve"),
    ("VERDICT: approve or changes\n", "approve"),
    # markdown decoration around the whole line
    ("**VERDICT: approve**\n- fine | `true` | exit 0", "approve"),
    ("_Verdict: changes_\n- x", "changes"),
    # lowercase word
    ("verdict: block\n- x", "block"),
])
def test_parse_verdict_tolerant(text, want):
    assert policy.parse_verdict(text)["verdict"] == want


@pytest.mark.parametrize("text", ["", "all good, ship it", "VERDICT: approve|changes|block", "VERDICT: maybe",
                                  "VERDICT: whatever the reviewer thought", "VERDICT\n"])
def test_parse_verdict_unknown_never_approves(text):
    r = policy.parse_verdict(text)
    assert r["verdict"] == "unknown" and not r["parsed"]


def test_parse_verdict_only_scans_the_first_twelve_non_blank_lines():
    # a verdict on the 12th non-blank line still counts ...
    filler = "\n".join(f"line {i} of the review" for i in range(11))
    r = policy.parse_verdict(filler + "\nVERDICT: approve\n")
    assert r["verdict"] == "approve" and r["probes"] == 0
    # ... but on the 20th it is just prose: unknown, never approval
    filler20 = "\n".join(f"line {i} of the review" for i in range(19))
    r = policy.parse_verdict(filler20 + "\n\n\nVERDICT: approve\n")
    assert r["verdict"] == "unknown" and not r["parsed"]


def test_parse_verdict_counts_probes():
    r = policy.parse_verdict("VERDICT: approve\n- crit one: looks right\n")
    assert r["probes"] == 0 and policy.decide(node("n", 0), GREEN, r, auto())["tier"] != "T0"


def test_ask_line_skips_evidence_and_headings():
    from plangraph.policy import ask_line
    lines = ["npm test | `npm test` | exit 0, tests 76 / pass 76 / fail 0",
             "Required change (src/main.js):",
             "The milestone chime only fires once per page load; beginRun() never resets it.",
             "Scope: only owned files changed."]
    assert ask_line(lines).startswith("The milestone chime")
    assert ask_line(["looks fine"]) == "looks fine" and ask_line([]) == ""


# ------------------------------------------------------------------ lead --
LEAD_REPLY = """VERDICT: changes
1. endpoints return 200 | `curl localhost` | exit 22, got 500
2. probe | `git diff HEAD` | exit 0, one line changed
1. src/api.py: return 200 from /health (proves it: run: pytest tests/test_api.py)
2) src/api.py: drop the stale import (proves it: run: python -c 'import api')
- 3. README.md: document the flag (proves it: file: README.md)
ADD-CHECK: run: pytest tests/test_api.py -q
- **ADD-CHECK**: `screen: no overlap`
ADD-CHECK: run: pytest tests/test_api.py -q
ADD-CHECK: shell: rm -rf /
"""


def test_numbered_fixes_and_add_checks_are_parsed():
    r = policy.parse_verdict(LEAD_REPLY, card="t_rev1")
    assert r["verdict"] == "changes"
    assert r["fixes"] == ["1. src/api.py: return 200 from /health (proves it: run: pytest tests/test_api.py)",
                          "2. src/api.py: drop the stale import (proves it: run: python -c 'import api')",
                          "3. README.md: document the flag (proves it: file: README.md)"]   # evidence lines are not fixes
    assert r["add_checks"] == ["run: pytest tests/test_api.py -q", "screen: no overlap"]   # deduped, known kinds only
    assert not any("ADD-CHECK" in l for l in r["lines"]) and r["probes"] >= 2


def test_changes_without_numbered_fixes_keeps_plain_lines():
    r = policy.parse_verdict("VERDICT: changes\n- ship speed is wrong | `pytest` | exit 1, 2 != 3\nmake it slower")
    assert r["fixes"] == [] and r["add_checks"] == [] and r["lines"][0].startswith("ship speed is wrong")
    assert r["lines"][-1] == "make it slower"


def test_only_changes_verdicts_carry_fixes():
    r = policy.parse_verdict("VERDICT: approve\n1. a.py: x (proves it: y)\nADD-CHECK: run: true")
    assert r["fixes"] == [] and r["add_checks"] == []


def test_lead_rounds_default_two_and_frontmatter(clean):
    n0 = pick_node(False)
    ch = {**APPROVE, "verdict": "changes", "fixes": ["1. src/a.py: do it (proves it: run: true)"], "card": "t_rev1"}
    journal.review_verdict(PLAN, n0, "changes", card="t_old1")
    assert d(node(n0, 0), r=ch)["action"] == "rework"                       # second verdict: still allowed by default
    journal.review_verdict(PLAN, n0, "changes", card="t_old2")
    r = d(node(n0, 0), r={**ch, "card": "t_rev3"})
    assert (r["tier"], r["action"]) == ("T3", "stop") and "do it" in " ".join(r["reasons"])   # reviewer's line is the reason
    assert d(node(n0, 0), r={**ch, "card": "t_rev3"}, meta=auto(lead_rounds="3"))["action"] == "rework"
    assert d(node(n0, 0), r={**ch, "card": "t_rev3"}, meta=auto(lead_rounds="junk"))["action"] == "stop"


def test_diagnosed_check_failures_can_be_reworked_but_tamper_cannot(clean):
    n0 = pick_node(False)
    red = {**GREEN, "ok": False, "criteria": [{"kind": "run", "ok": False, "source_line": "run: x"}]}
    ch = {**APPROVE, "verdict": "changes", "fixes": ["1. a: b (proves it: c)"], "card": "t_rev1"}
    assert d(node(n0, 0), v=red, r=ch)["tier"] == "T3"                         # an ordinary review of red work still stops
    assert d(node(n0, 0), v=red, r={**ch, "diagnose": True})["action"] == "rework"
    tampered = {**red, "tamper": {"ok": False, "files": ["tests/t.py"]}}
    assert d(node(n0, 0), v=tampered, r={**ch, "diagnose": True})["action"] == "stop"
    assert d(node(n0, 0), v=red, r={**APPROVE, "diagnose": True})["tier"] == "T3"   # a diagnose that approves red work is no pass


def test_unknown_verdict_reason_names_the_missing_line(clean):
    n0 = pick_node(False)
    r = d(node(n0, 0), r={"verdict": "unknown"})
    assert r["tier"] == "T2" and "the reviewer's answer had no verdict line" in " ".join(r["reasons"])


# ------------------------------------------------- factory: unknown verdict --
from test_factory import APPROVE as REVIEW_APPROVE, Env  # noqa: E402


@pytest.fixture()
def env(tmp_path, monkeypatch):
    return Env(tmp_path, monkeypatch)


def did(r):
    return [a["did"] for a in r["actions"]]


NO_VERDICT = "Review of the build.\n\nI ran the checks and read the diff, it all looks right to me."


def test_factory_unknown_verdict_resends_the_review_once(env):
    from plangraph import factory, journal, needs
    env.write_plan()
    env.build_done()
    factory.tick(env.plan)                                  # verified, review requested
    rc1 = env.review_card()
    env.reviewer_says(NO_VERDICT)                           # finished, but no VERDICT: line
    r = factory.tick(env.plan)
    assert did(r) == ["review read", "review re-sent"]
    rc2 = r["actions"][1]["card"]
    assert rc2 != rc1 and len(env.reviews()) == 2           # a fresh review card, not the old one
    retried = [a for a in r["actions"] if a["did"] == "review re-sent"][0]
    assert retried.get("old_card") == rc1
    ev = journal.read_entries(env.plan, kinds=["factory.review_retry"])
    assert len(ev) == 1 and ev[0]["card"] == "t_build1" and ev[0]["review_card"] == rc2
    # the re-sent review is a normal review card: same parent, its own idempotency key
    retry = [c for c in env.created if c["args"][3].startswith("Review:")][-1]
    a = retry["args"]
    assert a[a.index("--parent") + 1] == "t_build1"
    assert a[a.index("--idempotency-key") + 1] == f"plangraph:{env.plan}:ship:review-retry:t_build1"
    # while the retry is out, the node is with a reviewer - not a needs-you item
    p = env.node()["pipeline"]
    assert p["stage"] == "reviewing" and needs.open_items(env.plan) == []
    assert did(factory.tick(env.plan)) == []                # idempotent: reviewer still working


def test_factory_second_unknown_verdict_goes_to_the_owner(env):
    from plangraph import factory, journal, needs
    env.write_plan()
    env.build_done()
    factory.tick(env.plan)
    env.reviewer_says(NO_VERDICT)
    factory.tick(env.plan)                                  # -> review re-sent
    env.reviewer_says("Looks fine, I promise.")             # the retry has no verdict line either
    r = factory.tick(env.plan)
    assert "review re-sent" not in did(r) and len(env.reviews()) == 2   # one retry only
    dec = next(a for a in r["actions"] if a["did"] == "decided")
    assert dec["tier"] == "T2" and dec["action"] == "you"
    p = env.node()["pipeline"]
    assert p["stage"] == "stopped" and p["tier"] == "T2"
    assert "the reviewer's answer had no verdict line" in " ".join(p["reasons"])
    # a visible needs-you item with the plain reason, not a silent wait
    items = needs.open_items(env.plan)
    assert len(items) == 1 and items[0]["node"] == "ship"
    assert "no verdict line" in items[0]["reason"]
    assert env.node()["status"] != "done"
    ev = [e for e in journal.read_entries(env.plan, kinds=["decision.made"]) if e.get("verdict") == "unknown"]
    assert len(ev) == 1
    assert did(factory.tick(env.plan)) == []                # stable: it waits for the owner, visibly


def test_factory_retry_review_can_still_land(env):
    from plangraph import factory
    env.write_plan()
    env.build_done()
    factory.tick(env.plan)
    env.reviewer_says(NO_VERDICT)
    r = factory.tick(env.plan)
    assert did(r) == ["review read", "review re-sent"]
    env.reviewer_says(REVIEW_APPROVE)                        # the retry answers with a real verdict
    r = factory.tick(env.plan)
    assert did(r)[-1] == "landed" and env.node()["status"] == "done"
    assert env.node()["pipeline"]["stage"] == "landed"


def test_factory_unknown_verdict_without_a_board_stops_visibly(env):
    from plangraph import factory, needs
    (env.vault / env.plan).write_text(
        f"---\ntype: plan\nrepo: {env.repo}\nworkspace: dir:{env.repo}\nautonomy: auto\n---\n# Game\n\n"
        f"## Ship\nid:: ship\ncode:: src/ship.py\naccept:: run: true\ncard:: t_build1\n")
    env.cards["t_build1"] = {"status": "running"}
    (env.repo / "src" / "ship.py").write_text("X = 2\n")
    env.cards["t_build1"]["status"] = "done"
    r = factory.tick(env.plan)
    assert "waiting" in did(r) and "no board" in r["actions"][-1].get("why", "")   # nothing to review with
    # a review card that answers without a verdict line, with no board to re-send on
    from plangraph import journal
    journal.card_dispatched(env.plan, "ship", "t_rev1", role="review", reviews_card="t_build1")
    env.cards["t_rev1"] = {"status": "done", "result": NO_VERDICT}
    r = factory.tick(env.plan)
    assert did(r)[-1] == "decided"
    p = env.node()["pipeline"]
    assert p["stage"] == "stopped" and "no verdict line" in " ".join(p["reasons"])
    assert len(needs.open_items(env.plan)) == 1
    assert did(factory.tick(env.plan)) == []


def test_failing_set_and_checks_only_red():
    red = {"ok": False, "criteria": [{"ok": False, "source_line": "run: b"}, {"ok": True, "source_line": "run: z"},
                                     {"ok": False, "source_line": "run: a"}], "regression": {"ok": False}}
    assert policy.failing_set(red) == ("(test suite)", "run: a", "run: b") and policy.checks_only_red(red)
    assert not policy.checks_only_red({**red, "scope": {"ok": False}}) and not policy.checks_only_red({**red, "tamper": {"ok": False}})
    assert not policy.checks_only_red({"ok": True}) and not policy.checks_only_red(None)


def test_screen_only_accept_lines_count_as_machine_checks(clean):
    """A card whose accepts are all screen: lines is machine-checkable; policy must not send it to the owner."""
    n0 = pick_node(False)
    r = d(node(n0, 14, accept=("screen: no-bars @phone", "screen: fills-viewport")))
    assert (r["tier"], r["action"], r["would"]) == ("T0", "land", "land")
    assert not any("nothing here a machine can check" in x for x in r["reasons"])
    r = d(node(n0, 14, accept=("it feels snappy",)))      # prose alone still is not
    assert r["tier"] == "T2" and any("nothing here a machine can check" in x for x in r["reasons"])


def test_docs_only_build_approved_without_probe_lands_in_digest(clean):
    """A research note has nothing a reviewer can run; reading it is the review."""
    n0 = pick_node(False)
    docs = {**GREEN, "scope": {"ok": True, "outside": [], "owned_changed": ["docs/research/m365-signin.md"]}}
    r = d(node(n0, 15, accept=("file: docs/research/m365-signin.md exists",), code=("docs/research/m365-signin.md",)),
          v=docs, r={**APPROVE, "probes": 0})
    assert (r["tier"], r["action"]) == ("T1", "digest")
    assert any("documents only" in x for x in r["reasons"])


def test_docs_only_exception_is_narrow(clean):
    n0 = pick_node(False)
    no_probe = {**APPROVE, "probes": 0}
    mixed = {**GREEN, "scope": {"ok": True, "outside": [], "owned_changed": ["docs/a.md", "src/a.py"]}}
    assert d(node(n0, 0), v=mixed, r=no_probe)["tier"] == "T2"            # any code file: probe still required
    unknown = {**GREEN, "scope": {"ok": True, "outside": []}}
    assert d(node(n0, 0), v=unknown, r=no_probe)["tier"] == "T2"          # can't tell what changed
    stray = {**GREEN, "scope": {"ok": False, "outside": ["README.md"], "owned_changed": ["docs/a.md"]}}
    assert d(node(n0, 0), v=stray, r=no_probe)["tier"] == "T3"            # scope violation still stops
    docs = {**GREEN, "scope": {"ok": True, "outside": [], "owned_changed": ["docs/a.md"]}}
    assert d(node(n0, 0, accept=("file: docs/a.md exists", "you: read it")), v=docs, r=no_probe)["tier"] == "T2"  # you: line holds it
    assert d(node(n0, 0), v=docs, r={**APPROVE, "verdict": "changes"})["action"] == "rework"
