"""dispatch.dispatch_review: one review card, parent = builder card, registry preflight, journal. _hermes is faked."""
import json
import shutil
from pathlib import Path

import pytest

FIX = Path(__file__).parent / "fixtures" / "vault"
P = "Projects/Demo/Plan.md"


def _cfg(path: Path, text: str):
    path.mkdir(parents=True, exist_ok=True)
    (path / "config.yaml").write_text(text)


@pytest.fixture()
def env(tmp_path, monkeypatch):
    home = tmp_path / "hermes"
    _cfg(home, "model: {default: big-model, provider: cloud}\n")
    _cfg(home / "profiles" / "reviewer", "model: {default: big-model, provider: cloud}\nfallback_providers: []\n")
    _cfg(home / "profiles" / "builder", "model: {default: m, provider: lan}\n")
    (home / "kanban" / "boards" / "plans").mkdir(parents=True)
    v = tmp_path / "vault"
    shutil.copytree(FIX, v)
    from plangraph import dispatch, overlays, registry, service
    monkeypatch.setattr(registry, "HERMES", home)
    monkeypatch.setattr(overlays, "HERMES", home)
    monkeypatch.setattr(service, "VAULT", v)
    monkeypatch.setenv("PLANGRAPH_JOURNAL_DIR", str(tmp_path / "j"))
    calls = []

    def fake(*args, timeout=60, input=None):
        calls.append({"args": list(args), "input": input})
        return type("R", (), {"returncode": 0, "stdout": json.dumps({"id": f"t_{len(calls):08x}"}), "stderr": ""})()

    monkeypatch.setattr(dispatch, "_hermes", fake)
    return type("E", (), {"calls": calls, "dispatch": dispatch, "vault": v})


def review(env, nid="api", **kw):
    kw.setdefault("dry_run", False)
    return env.dispatch.dispatch_review(P, nid, "plans", **kw)


def test_dry_run_creates_nothing_and_shows_brief(env):
    r = env.dispatch.dispatch_review(P, "api", "plans", builder_card="t_build01")
    assert r["dry_run"] and env.calls == [] and not r["errors"]
    assert r["card"]["parents"] == ["t_build01"] and r["role"] == "review"


def test_brief_has_goal_accept_files_diff_and_required_format(env):
    r = review(env, builder_card="t_build01")
    body = env.calls[0]["input"]
    assert r["created"]["card"] == "t_00000001" and r["created"]["parents"] == ["t_build01"]
    assert body.startswith("# Review: API")
    assert "endpoints return 200" in body                      # accept line
    assert "`src/api.py`" in body                              # owned file
    assert "VERDICT: approve" in body and "VERDICT: changes" in body and "VERDICT: block" in body
    assert "one line per acceptance criterion" in body.lower() or "Then one line per acceptance criterion" in body
    assert "at least one probe" in body
    assert "read-only" in body
    # no repo in the demo plan: no fabricated diff command
    assert "git -C" not in body


def test_diff_command_when_plan_has_repo(env, tmp_path):
    p = env.vault / P
    p.write_text(p.read_text().replace("project: Demo", f"project: Demo\nrepo: {tmp_path}"))
    r = review(env, builder_card="t_b")
    body = env.calls[0]["input"]
    assert f"git -C {tmp_path} diff HEAD -- src/api.py" in body and not r["errors"]


def test_verify_summary_included(env):
    review(env, verify={"ok": True, "summary": "2 checks green · 1 files changed"})
    assert "GREEN: 2 checks green" in env.calls[0]["input"]
    review(env, nid="shared-model", verify={"ok": False, "summary": "1 check red"})
    assert "RED: 1 check red" in env.calls[1]["input"]
    review(env, nid="ui")
    assert "None recorded" in env.calls[2]["input"]


def test_cli_args_assignee_parent_and_idempotency(env):
    review(env, builder_card="t_build01", hold=True)
    a = env.calls[0]["args"]
    assert a[:2] == ["--board", "plans"] and a[a.index("--assignee") + 1] == "reviewer"
    assert a[a.index("--parent") + 1] == "t_build01"
    assert "--initial-status" in a
    assert a[a.index("--idempotency-key") + 1] == f"plangraph:{P}:api:review:1"
    assert "--body-file" in a and "-" in a


def test_parent_defaults_to_journaled_builder_card_then_plan_card(env):
    from plangraph import journal
    journal.card_dispatched(P, "api", "t_builder9", profile="builder")
    journal.card_dispatched(P, "api", "t_review9", profile="reviewer", role="review")   # a review card is not the builder
    review(env)
    assert env.calls[0]["args"][env.calls[0]["args"].index("--parent") + 1] == "t_builder9"
    review(env, nid="ui")
    assert "--parent" not in env.calls[1]["args"]                                         # no builder known


def test_journals_card_dispatched_with_role_review(env):
    from plangraph import journal
    r = review(env, builder_card="t_build01")
    ev = [e for e in journal.read_entries(P, kinds=["card.dispatched"]) if e.get("role") == "review"]
    assert len(ev) == 1 and ev[0]["node"] == "api" and ev[0]["card"] == r["created"]["card"]
    assert ev[0]["profile"] == "reviewer" and ev[0]["reviews_card"] == "t_build01" and ev[0]["pack_hash"]


def test_does_not_write_the_plan(env):
    before = (env.vault / P).read_text()
    review(env, builder_card="t_build01")
    assert (env.vault / P).read_text() == before


def test_rework_round_gets_fresh_idempotency_key(env):
    from plangraph import journal
    review(env)
    journal.review_verdict(P, "api", "changes", card="t_00000001")
    review(env)
    keys = [c["args"][c["args"].index("--idempotency-key") + 1] for c in env.calls]
    assert keys == [f"plangraph:{P}:api:review:1", f"plangraph:{P}:api:review:2"]


def test_preflight_refusals(env):
    r = env.dispatch.dispatch_review(P, "api", "plans", assignee="ghost", dry_run=False)
    assert env.calls == [] and r["refused"] and "unknown assignee" in r["errors"][0]["error"]
    r = env.dispatch.dispatch_review(P, "api", "nope", dry_run=False)
    assert env.calls == [] and "unknown board" in r["errors"][0]["error"]
    r = env.dispatch.dispatch_review(P, "api", "plans", model="not-a-model", dry_run=False)
    assert env.calls == [] and "can't run" in r["errors"][0]["error"]
    r = env.dispatch.dispatch_review(P, "ship-decision", "plans", dry_run=False)
    assert env.calls == [] and "human-owned" in r["errors"][0]["error"]
    r = env.dispatch.dispatch_review(P, "build", "plans", dry_run=False)
    assert env.calls == [] and "single task" in r["errors"][0]["error"]
    with pytest.raises(KeyError):
        env.dispatch.dispatch_review(P, "nope", "plans")


def test_hermes_failure_is_reported_not_journaled(env, monkeypatch):
    from plangraph import journal
    monkeypatch.setattr(env.dispatch, "_hermes",
                        lambda *a, **k: type("R", (), {"returncode": 1, "stdout": "", "stderr": "boom"})())
    r = review(env)
    assert r["created"] is None and "boom" in r["errors"][0]["error"]
    assert journal.read_entries(P, kinds=["card.dispatched"]) == []


def test_round_trip_reviewer_result_to_policy(env):
    """The brief's own sample format parses back through policy.parse_verdict."""
    from plangraph import policy
    reply = "VERDICT: approve\n1. endpoints return 200 | `curl -s -o /dev/null -w %{http_code} localhost` | exit 0, 200\n"
    r = policy.parse_verdict(reply, card="t_00000001")
    assert r["verdict"] == "approve" and r["probes"] == 1


def test_owner_send_back_rework_gets_its_own_review(env):
    review(env, builder_card="t_build01")
    # owner sent it back (no reviewer "changes" verdict); the rework card needs a new review, not the old one
    review(env, builder_card="t_build02")
    keys = [c["args"][c["args"].index("--idempotency-key") + 1] for c in env.calls]
    assert keys == [f"plangraph:{P}:api:review:1", f"plangraph:{P}:api:review:2"]


# ------------------------------------------------------------------ lead --
def test_brief_carries_report_screens_looked_fixes_and_owner_notes(env, monkeypatch):
    from plangraph import factory, journal
    report = ("Built the endpoint. Tests pass.\nScreens: /tmp/shots/after.png and /tmp/shots/before.png\n"
              "Looked: the health page, /tmp/shots/after.png shows a green badge\nLESSON: use the fixture")
    monkeypatch.setattr(factory, "card_text", lambda c: report if c == "t_build01" else "")
    journal.emit("factory.rework", P, "factory", "api", old_card="t_a", card="t_b", reason_by="reviewer", round=2,
                 fixes=["1. src/api.py: return 200 (proves it: run: pytest -q)"])
    journal.emit("factory.rework", P, "factory", "api", old_card="t_b", card="t_c", reason_by="checks", round=3, fixes=["FAILED: x"])
    journal.owner_action(P, "api", "changes", actor="web", reason="the badge should be blue")
    journal.owner_action(P, "ui", "changes", actor="web", reason="a note for another node")
    review(env, builder_card="t_build01")
    body = env.calls[0]["input"]
    assert "## The builder's report" in body and "Built the endpoint" in body and "LESSON: use the fixture" in body
    assert "screenshot: `/tmp/shots/before.png`" in body and "screenshot: `/tmp/shots/after.png`" not in body   # after.png is in Looked:
    assert "Looked: the health page, /tmp/shots/after.png" in body
    assert "1. src/api.py: return 200 (proves it: run: pytest -q)" in body and "sent back 1 time(s) for failing checks" in body
    assert "the badge should be blue" in body and "another node" not in body
    assert "ADD-CHECK: run:" in body and "1. <file>: <change> (proves it: <check>)" in body


def test_long_report_is_trimmed_to_keep_the_brief_small(env, monkeypatch):
    from plangraph import factory
    long = "START of report\n" + "noise line of chatter\n" * 2000 + "Looked: the end of the report matters /tmp/x/final.png"
    monkeypatch.setattr(factory, "card_text", lambda c: long)
    review(env, builder_card="t_build01")
    body = env.calls[0]["input"]
    assert len(body) <= 9300 and "START of report" in body and "[... trimmed ...]" in body
    assert body.count("Looked: the end of the report matters") >= 1 and "VERDICT: block" in body   # the format is never cut


def test_no_builder_report_is_fine(env, monkeypatch):
    from plangraph import factory
    monkeypatch.setattr(factory, "card_text", lambda c: "")
    review(env, builder_card="t_build01")
    assert "The builder's report" not in env.calls[0]["input"] and "Diagnose request" not in env.calls[0]["input"]


def test_diagnose_brief_has_both_failures_and_is_flagged(env):
    from plangraph import journal
    r = review(env, builder_card="t_build01", diagnose=["Latest attempt:", "FAILED: run: pytest (exit 1)", "    assert 1 == 2",
                                                        "", "Attempt before it (the same checks failed):", "FAILED: run: pytest (exit 1)"])
    body = env.calls[0]["input"]
    assert "## Diagnose request" in body and body.count("FAILED: run: pytest (exit 1)") == 2 and "numbered fixes" in body
    ev = [e for e in journal.read_entries(P, kinds=["card.dispatched"]) if e.get("role") == "review"]
    assert ev[0]["diagnose"] is True and r["created"]["round"] == 1
