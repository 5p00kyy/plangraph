"""Critique: one bounded adversarial pass over a plan by its critic profile (Phase 4).

`plangraph critique <plan>` runs the plan's `critic:` profile (default: the reviewer role) one-shot
with a hard `--max-turns` bound (its `critic_turns:`, default 8), over the plan, its survey
pack and the check output. Findings come back as a proposal (source `critic`), never applied:
the plan file is untouched. Adversarial: a reply with no parseable findings stores nothing
and says so; an empty list is a legitimate "nothing to change"; ops that don't apply are an
error; a missing critic profile is a clear error before any model call. Journals
`plan.critiqued` with the run's cost from the critic's session row.
"""
import json
import re
import sqlite3
import subprocess
import sys

import pytest


def _purge_foreign_site_packages() -> None:
    # The accept line can run under a PYTHONPATH that leaks another Python
    # version's site-packages; critique's lazy mcp_server import would then die
    # with an ABI ImportError. Purge entries of a different interpreter
    # (same pattern as test_intake.py).
    own = f"python{sys.version_info[0]}.{sys.version_info[1]}"
    for entry in list(sys.path):
        if "site-packages" not in entry:
            continue
        m = re.search(r"python\d+\.\d+", entry)
        if m and m.group(0) != own:
            sys.path.remove(entry)


_purge_foreign_site_packages()

from plangraph import cli, critique, journal, model, overlays, proposals, registry, service  # noqa: E402

PLAN = "Critiqued/Replay.md"
PROFILES = ("reviewer", "critic-bot")   # the fake hermes home carries these

PLAN_TEXT = """---
type: plan
critic: critic-bot
critic_turns: 3
---
# Replay
Play back the last 30 s of a run from the HUD.

## Design
status:: done
accept:: design agreed

## Build
needs:: design

### Record frames
size:: M
code:: game/state.js
accept:: frames recorded
"""

# the critic's findings: a new task the plan was missing, and a description it should have
FINDINGS = [
    {"op": "add", "parent": "build", "title": "Store sampled frames in a ring buffer",
     "fields": {"id": "store-frames", "kind": "task", "size": "S", "needs": ["record-frames"],
                "code": ["game/state.js"], "accept": ["run: node --test tests/replay.test.js"]}},
    {"op": "desc", "node": "record-frames", "text": "record_frame(state) appends to the last 30 s of frames."},
]
# the critic points at a node that is not in the plan: the ops do not apply
BROKEN_FINDINGS = [
    {"op": "set", "node": "no-such-node", "field": "size", "value": "S"},
]


@pytest.fixture()
def env(tmp_path, monkeypatch):
    vault = tmp_path / "vault"
    (vault / "Critiqued").mkdir(parents=True)
    (vault / PLAN).write_text(PLAN_TEXT)
    monkeypatch.setattr(service, "VAULT", vault)
    monkeypatch.setenv("PLANGRAPH_JOURNAL_DIR", str(tmp_path / "journal"))
    journal.last_error = None
    # a fake HERMES home with the critic profiles: the missing-profile check must pass in tests
    home = tmp_path / "hermes"
    for name in PROFILES:
        (home / "profiles" / name).mkdir(parents=True)
        (home / "profiles" / name / "config.yaml").write_text("model:\n  default: test-model\n")
    monkeypatch.setattr(registry, "HERMES", home)
    monkeypatch.setattr(overlays, "HERMES", home)
    return vault


def runner(reply):
    """A runner returning `reply` on every call, recording each (profile, prompt)."""
    calls = []

    def run(profile, qfile, timeout):
        calls.append({"profile": profile, "text": qfile.read_text(encoding="utf-8")})
        return reply

    return run, calls


def test_critic_profile_and_turns_come_from_the_frontmatter(env):
    plan = model.load_plan(service.VAULT, PLAN)
    assert critique.critic_profile(plan) == "critic-bot"
    assert critique.critic_turns(plan) == 3
    plan.meta = {**plan.meta, "critic": "  ", "critic_turns": "junk"}
    assert critique.critic_profile(plan) == "reviewer"      # the default when the frontmatter is empty
    assert critique.critic_turns(plan) == 8                   # the default when the bound is not a number
    plan.meta = {**plan.meta, "critic": "", "critic_turns": "0"}
    assert critique.critic_profile(plan) == "reviewer"
    assert critique.critic_turns(plan) == 8                   # ...or not a positive whole number


def test_findings_come_back_as_a_proposal_never_applied(env):
    run, calls = runner(json.dumps(FINDINGS))
    before = (env / PLAN).read_text()
    d = critique.run(PLAN, run)
    assert d["ok"] and d["error"] == "" and d["note"] == ""
    assert d["profile"] == "critic-bot" and d["turns"] == 3 and d["findings"] == len(FINDINGS)
    p = d["proposal"]
    assert p["status"] == "open" and p["source"] == "critic" and p["actor"] == "critic"
    assert p["plan"] == PLAN and p["ops"] == FINDINGS and p["profile"] == "critic-bot"
    assert p["request"] == "critique pass" and p["problems"] == []
    assert p["base"] == model.load_plan(env, PLAN).file_hashes()
    # never applied: the plan file is untouched, and the proposal is the only thing stored
    assert (env / PLAN).read_text() == before
    assert [i["id"] for i in proposals.list_proposals(PLAN)] == [p["id"]]
    # one model call, with the plan's critic
    assert len(calls) == 1 and calls[0]["profile"] == "critic-bot"
    # plan.critiqued journals the pass; an injected runner leaves no session row behind
    entries = journal.read_entries(PLAN, ["plan.critiqued"])
    assert len(entries) == 1
    e = entries[0]
    assert e["profile"] == "critic-bot" and e["turns"] == 3 and e["findings"] == len(FINDINGS)
    assert e["proposal"] == p["id"] and e["problems"] == [] and e["note"] == "" and e["error"] == ""
    assert e["seconds"] >= 0
    assert e["cost_usd"] == 0.0 and e["model"] == "" and e["tokens_in"] == 0 and e["cache_reads"] == 0


def test_a_reply_with_no_parseable_findings_stores_nothing_and_says_so(env):
    run, calls = runner("The plan looks solid to me; I would only tighten the wording of the Design accept line.")
    d = critique.run(PLAN, run)
    assert not d["ok"] and d["proposal"] is None and d["findings"] == 0
    assert d["note"] and "no parseable findings" in d["note"]
    assert proposals.list_proposals(PLAN) == []
    assert len(calls) == 1
    e = journal.read_entries(PLAN, ["plan.critiqued"])[0]
    assert e["findings"] == 0 and e["proposal"] == "" and "no parseable findings" in e["note"]


def test_an_empty_list_is_nothing_to_change(env):
    run, _ = runner("[]")
    d = critique.run(PLAN, run)
    assert not d["ok"] and d["proposal"] is None and d["findings"] == 0
    assert d["note"] == "the critic found nothing to change"
    assert proposals.list_proposals(PLAN) == []
    assert journal.read_entries(PLAN, ["plan.critiqued"])[0]["note"] == "the critic found nothing to change"


def test_ops_that_do_not_apply_are_an_error(env):
    run, _ = runner(json.dumps(BROKEN_FINDINGS))
    d = critique.run(PLAN, run)
    assert not d["ok"] and d["proposal"] is None and d["findings"] == 1
    assert "do not apply" in d["error"]
    assert d["problems"]
    assert proposals.list_proposals(PLAN) == []
    e = journal.read_entries(PLAN, ["plan.critiqued"])[0]
    assert e["findings"] == 1 and e["proposal"] == "" and e["problems"] and e["error"]


def test_a_missing_critic_profile_is_a_clear_error_not_a_hang(env, monkeypatch):
    def no_model(*a, **k):
        raise AssertionError("the model must not be asked when the profile is missing")
    monkeypatch.setattr(critique, "_run_hermes", no_model)
    (env / "Critiqued" / "Orphan.md").write_text("---\ntype: plan\ncritic: nosuch\n---\n# Orphan\n")
    d = critique.run("Critiqued/Orphan.md")
    assert not d["ok"] and d["proposal"] is None
    assert "no Hermes profile 'nosuch'" in d["error"]
    assert "critic: <profile>" in d["error"]     # the remedy, in words
    assert journal.read_entries("Critiqued/Orphan.md", ["plan.critiqued"]) == []


def test_the_turn_bound_and_the_prompt_go_to_the_runner(env, monkeypatch):
    seen = []

    def fake_hermes(profile, qfile, timeout, max_turns):
        seen.append((profile, timeout, max_turns, qfile.read_text(encoding="utf-8")))
        return json.dumps(FINDINGS)
    monkeypatch.setattr(critique, "_run_hermes", fake_hermes)
    d = critique.run(PLAN)     # no injected runner: the hermes CLI call is made
    assert d["ok"]
    assert len(seen) == 1
    profile, timeout, max_turns, text = seen[0]
    assert profile == "critic-bot" and timeout == critique.RUNNER_TIMEOUT
    assert max_turns == 3           # the plan's critic_turns: is the hard bound
    assert f"PLAN ({PLAN})" in text and "## Record frames" in text      # the plan's own text
    assert "SURVEY PACK" in text and "CHECK OUTPUT" in text
    assert "Use only these ops: add, split, set, desc, link, unlink, move" in text


def test_the_journal_carrying_cost_from_the_session_row(env, monkeypatch):
    home = overlays.HERMES     # the env fixture's fake hermes home
    db = home / "profiles" / "critic-bot" / "state.db"
    con = sqlite3.connect(db)
    con.execute("create table sessions (id text primary key, model text, input_tokens int, "
                "output_tokens int, cache_read_tokens int, actual_cost_usd real, estimated_cost_usd real)")
    con.execute("insert into sessions values (?,?,?,?,?,?,?)",
                ("local-crit-1", "my-model", 1200, 300, 450, 0.0215, 0.0))
    con.commit()
    con.close()

    def run(profile, qfile, timeout):
        return json.dumps(FINDINGS) + "\n\nsession_id: local-crit-1"
    d = critique.run(PLAN, run)
    assert d["ok"]
    assert d["model"] == "my-model" and d["cost_usd"] == 0.0215
    assert d["tokens_in"] == 1200 and d["tokens_out"] == 300 and d["cache_reads"] == 450
    e = journal.read_entries(PLAN, ["plan.critiqued"])[0]
    assert e["model"] == "my-model" and e["cost_usd"] == 0.0215
    assert e["tokens_in"] == 1200 and e["tokens_out"] == 300 and e["cache_reads"] == 450


def test_the_session_line_on_stderr_reaches_the_journal(env, monkeypatch):
    # the one-shot CLI prints `session_id:` on stderr, not in the reply: the real _run_hermes must read it
    # there, and the cost from the session row must reach the journal. The stderr line must not leak into the
    # reply text the findings are parsed from.
    home = overlays.HERMES     # the env fixture's fake hermes home
    db = home / "profiles" / "critic-bot" / "state.db"
    con = sqlite3.connect(db)
    con.execute("create table sessions (id text primary key, model text, input_tokens int, "
                "output_tokens int, cache_read_tokens int, actual_cost_usd real, estimated_cost_usd real)")
    con.execute("insert into sessions values (?,?,?,?,?,?,?)",
                ("local-crit-1", "my-model", 1200, 300, 450, 0.0215, 0.0))
    con.commit()
    con.close()

    def fake_run(cmd, **kw):
        return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps(FINDINGS),
                                            stderr="\nsession_id: local-crit-1\n")
    monkeypatch.setattr(critique.subprocess, "run", fake_run)
    monkeypatch.setattr(registry, "require_hermes", lambda: None)
    d = critique.run(PLAN)     # no injected runner: the real _run_hermes drives subprocess.run
    assert d["ok"] and d["proposal"] is not None
    assert d["model"] == "my-model" and d["cost_usd"] == 0.0215
    assert d["tokens_in"] == 1200 and d["tokens_out"] == 300 and d["cache_reads"] == 450
    assert "session_id" not in d["raw"]     # the stderr line stays out of the reply text
    e = journal.read_entries(PLAN, ["plan.critiqued"])[0]
    assert e["model"] == "my-model" and e["cost_usd"] == 0.0215
    assert e["tokens_in"] == 1200 and e["tokens_out"] == 300 and e["cache_reads"] == 450


def test_the_cli_prints_the_proposal_line(env, monkeypatch, capsys):
    def fake_hermes(profile, qfile, timeout, max_turns):
        return json.dumps(FINDINGS)
    monkeypatch.setattr(critique, "_run_hermes", fake_hermes)
    rc = cli.main(["critique", PLAN])
    out = capsys.readouterr().out
    assert rc == 0
    assert f"critiqued {PLAN}: proposal p1" in out
    assert "2 finding(s) by critic 'critic-bot'" in out
    assert f"Review it: plangraph proposal {PLAN} p1" in out


def test_the_cli_says_so_and_exits_nonzero_on_the_bad_outcomes(env, monkeypatch, capsys):
    def fake_hermes(profile, qfile, timeout, max_turns):
        return "The plan looks solid to me."
    monkeypatch.setattr(critique, "_run_hermes", fake_hermes)
    assert cli.main(["critique", PLAN]) == 0
    out = capsys.readouterr().out
    assert out.startswith(f"critiqued {PLAN}: no parseable findings")
    # a missing profile: the clear error, a nonzero exit
    (env / "Critiqued" / "Orphan.md").write_text("---\ntype: plan\ncritic: nosuch\n---\n# Orphan\n")
    assert cli.main(["critique", "Critiqued/Orphan.md"]) == 1
    out = capsys.readouterr().out
    assert "ERROR: no Hermes profile 'nosuch'" in out


def test_build_prompt_carries_the_plan_the_survey_pack_and_the_checks(env):
    plan = model.load_plan(env, PLAN)
    prompt = critique.build_prompt(plan, PLAN)
    assert f"PLAN ({PLAN})" in prompt
    assert "## Record frames" in prompt and "Play back the last 30 s" in prompt
    assert "SURVEY PACK" in prompt and "CHECK OUTPUT" in prompt
    assert "Use only these ops: add, split, set, desc, link, unlink, move" in prompt
    assert 'kind: "task"' in prompt


def test_a_fresh_install_critic_is_the_reviewer_role_from_settings(env, monkeypatch, tmp_path):
    """No `critic:` in the plan and no owner-specific profile on the machine: the critic is the reviewer role the
    setup command creates (or the one Settings names), never a hard-coded profile that does not exist."""
    from plangraph import settings
    monkeypatch.setenv("PLANGRAPH_CONFIG", str(tmp_path / "config.yaml"))
    plan = model.load_plan(service.VAULT, PLAN)
    plan.meta = {k: v for k, v in plan.meta.items() if k != "critic"}
    assert critique.critic_profile(plan) == "reviewer"
    settings.save({"roles.reviewer": "my-reviewer"})
    assert critique.critic_profile(plan) == "my-reviewer"
    assert critique.DEFAULT_PROFILE == "reviewer"
