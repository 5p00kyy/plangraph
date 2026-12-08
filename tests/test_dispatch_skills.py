"""Skills on dispatched cards: node+plan merge with cap, plangraph-look forced with preview,
reworks carry them, MCP/CLI expose them, repo-bundled skills are known, install links them."""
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
    _cfg(home / "profiles" / "builder", "model: {default: m, provider: lan}\n")
    _cfg(home / "profiles" / "reviewer", "model: {default: big-model, provider: cloud}\nfallback_providers: []\n")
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
    return type("E", (), {"calls": calls, "dispatch": dispatch, "vault": v, "home": home})


def have_skill(home: Path, profile: str, name: str):
    d = home / "profiles" / profile / "skills" / name
    d.mkdir(parents=True, exist_ok=True)
    (d / "SKILL.md").write_text(f"---\nname: {name}\ndescription: test\n---\nbody\n")


def edit_plan(env, replace_from, replace_to):
    p = env.vault / P
    p.write_text(p.read_text().replace(replace_from, replace_to))


def skills_of(args):
    return [args[i + 1] for i, a in enumerate(args) if a == "--skill"]


def test_node_skills_reach_the_card(env):
    have_skill(env.home, "builder", "review")
    edit_plan(env, "### API\ncode:: src/api.py", "### API\nskills:: review\ncode:: src/api.py")
    r = env.dispatch.dispatch(P, "plans", "builder", nodes=["api"], dry_run=False)
    assert not r["errors"]
    assert skills_of(env.calls[0]["args"]) == ["review"]


def test_node_and_plan_skills_merge_dedupe_and_cap(env):
    for s in ("alpha", "beta", "gamma", "delta"):
        have_skill(env.home, "builder", s)
    edit_plan(env, "project: Demo", "project: Demo\nskills: alpha, beta")
    edit_plan(env, "### API\ncode:: src/api.py", "### API\nskills:: gamma, alpha, delta\ncode:: src/api.py")
    r = env.dispatch.dispatch(P, "plans", "builder", nodes=["api"], dry_run=False)
    assert not r["errors"]
    # node skills first, then plan skills; deduped; hard cap of 3
    assert skills_of(env.calls[0]["args"]) == ["gamma", "alpha", "delta"]


def test_plan_skills_alone_apply_to_every_card(env):
    have_skill(env.home, "builder", "tdd")
    edit_plan(env, "project: Demo", "project: Demo\nskills: [tdd]")
    r = env.dispatch.dispatch(P, "plans", "builder", nodes=["api"], dry_run=False)
    assert not r["errors"] and skills_of(env.calls[0]["args"]) == ["tdd"]


def test_unknown_skill_is_refused_before_anything_is_created(env):
    r = env.dispatch.dispatch(P, "plans", "builder", nodes=["api"], dry_run=False, skills=["ghost-skill"])
    assert env.calls == [] and r["refused"] and "ghost-skill" in r["errors"][0]["error"]
    assert not r["plan_written"]


def test_preview_plan_always_loads_plangraph_look_first_and_counts_to_cap(env):
    for s in ("alpha", "beta", "gamma"):
        have_skill(env.home, "builder", s)
    edit_plan(env, "project: Demo", "project: Demo\npreview: index.html")
    edit_plan(env, "### API\ncode:: src/api.py", "### API\nskills:: alpha, beta, gamma\ncode:: src/api.py")
    r = env.dispatch.dispatch(P, "plans", "builder", nodes=["api"], dry_run=False)
    assert not r["errors"]
    assert skills_of(env.calls[0]["args"]) == ["plangraph-look", "alpha", "beta"]  # look wins its slot


def test_skills_are_journaled_on_the_dispatch_entry(env):
    from plangraph import journal
    have_skill(env.home, "builder", "review")
    edit_plan(env, "### API\ncode:: src/api.py", "### API\nskills:: review\ncode:: src/api.py")
    env.dispatch.dispatch(P, "plans", "builder", nodes=["api"], dry_run=False)
    ev = journal.read_entries(P, kinds=["card.dispatched"])
    assert len(ev) == 1 and ev[0]["skills"] == ["review"] and ev[0]["node"] == "api"


def test_brief_asks_for_lesson_lines(env):
    r = env.dispatch.dispatch(P, "plans", "builder", nodes=["api"], dry_run=True)
    body = next(c["brief"] for c in r["cards"] if c["node"] == "api")
    assert "LESSON: <one line>" in body and "up to 3" in body


def test_review_brief_judges_lessons_with_keep_lines(env):
    env.dispatch.dispatch_review(P, "api", "plans", builder_card="t_build01", dry_run=False)
    body = env.calls[0]["input"]
    assert "KEEP: <lesson>" in body and "LESSON" in body


def test_mcp_plan_dispatch_takes_skills(env):
    from plangraph import mcp_server
    have_skill(env.home, "builder", "review")
    out = mcp_server.plan_dispatch(P, "plans", "builder", nodes=["api"], dry_run=False, skills=["review"])
    assert "created" in out and skills_of(env.calls[0]["args"]) == ["review"]


def test_cli_dispatch_forwards_skill_flags(tmp_path, monkeypatch, capsys):
    from plangraph import cli
    seen = {}

    def fake_dispatch(*args, **kw):
        seen["kw"] = kw
        return "ok"

    import plangraph.mcp_server as m
    monkeypatch.setattr(m, "plan_dispatch", fake_dispatch)
    assert cli.main(["dispatch", "P/X.md", "--board", "plans", "--assignee", "builder",
                     "--skill", "review", "--skill", "tdd"]) == 0
    assert seen["kw"]["skills"] == ["review", "tdd"]


def test_rework_card_carries_the_plan_skills(tmp_path, monkeypatch):
    from test_factory import Env
    from plangraph import factory, journal
    e = Env(tmp_path, monkeypatch)
    e.write_plan()
    p = e.vault / e.plan
    p.write_text(p.read_text().replace("autonomy: auto", "autonomy: auto\nskills: plangraph-look"))
    factory.send_back(e.plan, "ship", "needs error handling")      # a lead reads the note first, then a builder gets the fixes
    e.reviewer_says("VERDICT: changes\nPROBLEM: no error handling.\n1. src/ship.py: handle errors (proves it: run: true)")
    factory.tick(e.plan)
    rework = [c for c in e.created if "(rework" in c["args"][3]]
    assert len(rework) == 1 and skills_of(rework[0]["args"]) == ["plangraph-look"]
    ev = [x for x in journal.read_entries(e.plan, kinds=["card.dispatched"]) if x["node"] == "ship"]
    assert ev and ev[-1]["skills"] == ["plangraph-look"]


def test_reviewer_keep_lines_are_journaled_others_dropped(tmp_path, monkeypatch):
    from test_factory import Env
    from plangraph import factory, journal
    e = Env(tmp_path, monkeypatch)
    e.write_plan()
    e.build_done()
    factory.tick(e.plan)
    rc = e.review_card()
    e.cards[rc].update(status="done", result=(
        "Verdict: approved\nTests pass.\n"
        "LESSON: Hermes cuts a card body at 8 KiB from the END\n"
        "LESSON: the vault path is /somewhere\n"
        "LESSON: overlays are read-only\n"
        "LESSON: a fourth lesson is over the cap\n"
        "KEEP: Hermes cuts a card body at 8 KiB from the END\n"
        "KEEP: overlays are read-only\n"))
    factory.tick(e.plan)
    ev = journal.read_entries(e.plan, kinds=["lesson.proposed"])
    assert [x["lesson"] for x in ev] == ["Hermes cuts a card body at 8 KiB from the END",
                                         "overlays are read-only"]
    assert all(x["node"] == "ship" and x["card"] == rc for x in ev)


def test_repo_bundled_skills_are_known_without_being_installed():
    from plangraph import registry
    assert {"plangraph-look", "plangraph-worker"} <= registry.repo_skills()


def test_hermes_install_links_repo_skills_dry_run_by_default(tmp_path, monkeypatch):
    from plangraph import registry
    home = tmp_path / "hermes"
    monkeypatch.setattr(registry, "HERMES", home)
    lines = registry.install_skills(["builder", "reviewer"])
    assert all(l.startswith("would link") for l in lines)
    assert len(lines) == 2 * len(registry.repo_skills())
    assert not (home / "profiles").exists()
    lines = registry.install_skills(["builder"], write=True)
    link = home / "profiles" / "builder" / "skills" / "plangraph" / "plangraph-look"
    assert any(l.startswith("linked") for l in lines)
    assert link.is_symlink() and (link / "SKILL.md").is_file()
    assert all("already linked" in l for l in registry.install_skills(["builder"], write=True))


def test_cli_hermes_install_is_dry_unless_write(tmp_path, monkeypatch, capsys):
    from plangraph import cli, registry
    home = tmp_path / "hermes"
    monkeypatch.setattr(registry, "HERMES", home)
    assert cli.main(["hermes", "install", "--profile", "builder"]) == 0
    assert "would link" in capsys.readouterr().out and not (home / "profiles").exists()
    assert cli.main(["hermes", "install", "--profile", "builder", "--write"]) == 0
    assert (home / "profiles" / "builder" / "skills" / "plangraph" / "plangraph-worker").is_symlink()
