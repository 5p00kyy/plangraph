"""Brief budget: contract sections first, optional parts last and trimmed in a fixed order."""
import subprocess

import pytest

PLAN = """---
type: plan
repo: {repo}
workspace: dir:{repo}
commit_on_accept: true
{extra}---
# Game
{context}

## Base
id:: base
status:: done
code:: src/base.py
accept:: base tests pass

## Ticks
id:: ticks
kind:: decision
status:: done

Use integer ticks, never floats.

## Ship
id:: ship
needs:: base
code:: src/ship.py
accept:: ship tests pass

Ship the ship.

## Other
id:: other
code:: src/other.py
accept:: other tests pass
"""

CONTRACT = ["## Goal", "## Done when", "## Owns (edit freely)", "## Do not touch", "## Decisions already made",
            "## Rules", "## Stop and report if", "## Report"]
OPTIONAL = ["## Starting point", "### Repo rules (AGENTS.md", "### Interfaces you build on", "## Project context"]


def git(repo, *a):
    return subprocess.run(["git", "-C", str(repo), *a], capture_output=True, text=True, check=True).stdout.strip()


def make_env(tmp_path, monkeypatch, extra="", agents=True, files=150):
    repo = tmp_path / "game"
    (repo / "src").mkdir(parents=True)
    (repo / "src" / "base.py").write_text("".join(f"def api_function_number_{i}(a, b):\n    return a\n" for i in range(12)))
    for i in range(files):
        (repo / "src" / f"module_with_a_long_name_{i:03d}.py").write_text("x = 1\n")
    if agents:
        text = "# Repo rules\n" + "".join(f"- Rule number {i}: keep things tidy and run the tests.\n" for i in range(60))
        (repo / "AGENTS.md").write_text(text[:3900])
    git(repo, "init", "-q", "-b", "main")
    git(repo, "-c", "user.email=t@t", "-c", "user.name=t", "add", "-A")
    git(repo, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "init")
    vault = tmp_path / "vault"
    (vault / "P").mkdir(parents=True)
    ctx = "Project context. " + "The game is a small arcade shooter with many moving parts. " * 12 + "END-OF-CONTEXT"
    (vault / "P" / "Game.md").write_text(PLAN.format(repo=repo, extra=extra, context=ctx))
    from plangraph import overlays, service
    monkeypatch.setattr(service, "VAULT", vault)
    monkeypatch.setattr(overlays, "kanban_lookup", lambda ids: {})
    return service


@pytest.fixture()
def svc(tmp_path, monkeypatch):
    return make_env(tmp_path, monkeypatch, extra="brief_budget: 100000\n")  # untrimmed reference


def pos(b, marker):
    assert marker in b, marker
    return b.index(marker)


def test_contract_sections_come_before_optional_ones(svc):
    b = svc.brief("P/Game.md", "ship")
    order = [pos(b, m) for m in CONTRACT]
    assert order == sorted(order)
    for m in OPTIONAL:
        assert pos(b, m) > pos(b, "## Report"), m
    assert pos(b, "## Starting point") < pos(b, "## Project context")
    assert b.startswith("# Brief: Ship")
    assert "Trimmed" not in b


def test_default_budget_enforced_and_contract_survives(tmp_path, monkeypatch):
    svc = make_env(tmp_path, monkeypatch)
    assert svc.DEFAULT_BRIEF_BUDGET == 7000
    b = svc.brief("P/Game.md", "ship")
    assert len(b) <= 7000
    for m in CONTRACT:
        assert m in b, m
    assert "Use integer ticks, never floats." in b
    assert "Trimmed to fit" in b


def test_full_brief_is_over_default_so_the_test_means_something(svc):
    assert len(svc.brief("P/Game.md", "ship")) > 7000


def budgeted(tmp_path, monkeypatch, n):
    return make_env(tmp_path, monkeypatch, extra=f"brief_budget: {n}\n").brief("P/Game.md", "ship")


def test_frontmatter_overrides_budget(tmp_path, monkeypatch):
    b = budgeted(tmp_path, monkeypatch, 5000)
    assert len(b) <= 5000
    assert "5000-character" in b


def test_bad_budget_falls_back_to_default(tmp_path, monkeypatch):
    svc = make_env(tmp_path, monkeypatch, extra="brief_budget: lots\n")
    assert len(svc.brief("P/Game.md", "ship")) <= 7000


def test_trim_order(tmp_path, monkeypatch):
    full = len(make_env(tmp_path, monkeypatch, extra="brief_budget: 100000\n").brief("P/Game.md", "ship"))
    # walk the budget down; each stage must only add trimming, never undo an earlier one
    seen = []
    for n in range(full, 2500, -100):
        d = tmp_path / f"b{n}"
        d.mkdir()
        b = make_env(d, monkeypatch, extra=f"brief_budget: {n}\n").brief("P/Game.md", "ship")
        stage = (
            "files" if "Tracked files" in b and "`src/module_with_a_long_name_039.py`" in b else
            "files-short" if "`src/module_with_a_long_name_000.py`" in b else
            "files-gone",
            "sigs-full" if "api_function_number_11" in b else "sigs-short" if "api_function_number_0" in b else "sigs-gone",
            "agents-full" if "Rule number 40" in b else "agents-pointer",
            "ctx-full" if "END-OF-CONTEXT" in b else "ctx-short" if "## Project context" in b else "ctx-gone",
        )
        seen.append((n, stage, b))
        for m in CONTRACT:
            assert m in b
        assert "Use integer ticks, never floats." in b
    first = {}
    for n, st, _ in seen:
        for i, s in enumerate(st):
            first.setdefault((i, s), n)
    # budgets fall, so a larger first-seen budget means the trim happened earlier
    f = lambda i, s: first.get((i, s), 0)  # noqa: E731
    assert f(0, "files-short") > f(0, "files-gone") >= f(1, "sigs-short") >= f(1, "sigs-gone") >= f(2, "agents-pointer") \
        >= f(3, "ctx-short") >= f(3, "ctx-gone")
    # at every budget the optional parts that stay are never later in the list than one already dropped
    for n, st, b in seen:
        if st[3] != "ctx-full":
            assert st[2] == "agents-pointer" and st[1] == "sigs-gone" and st[0] == "files-gone"
        if st[2] == "agents-pointer":
            assert st[1] == "sigs-gone" and st[0] == "files-gone"
        if st[1] != "sigs-full":
            assert st[0] == "files-gone"
        if len(b) > n:
            pytest.fail(f"{n}: {len(b)}")


def test_agents_replaced_by_pointer(tmp_path, monkeypatch):
    # find a budget at which files and sigs are already gone but the AGENTS.md text is the next thing to go
    for n in range(6500, 3000, -50):
        d = tmp_path / f"a{n}"
        d.mkdir()
        b = make_env(d, monkeypatch, extra=f"brief_budget: {n}\n").brief("P/Game.md", "ship")
        if "Read AGENTS.md in the repo" in b:
            assert "Rule number 40" not in b
            assert "list left out" in b
            assert "### Repo rules (AGENTS.md, in full)" not in b
            assert "AGENTS.md text replaced by a pointer" in b
            return
    pytest.fail("AGENTS.md was never replaced by a pointer")


def test_tiny_budget_never_cuts_contract(tmp_path, monkeypatch):
    b = budgeted(tmp_path, monkeypatch, 500)
    for m in CONTRACT:
        assert m in b
    assert "Use integer ticks, never floats." in b
    assert "## Starting point" in b  # the short repo facts stay; only the long lists went
    assert "project context dropped" in b
    assert "Contract sections alone" in b


def test_no_agents_file_no_repo_works(tmp_path, monkeypatch):
    svc = make_env(tmp_path, monkeypatch, agents=False, files=3)
    b = svc.brief("P/Game.md", "ship")
    assert "Trimmed" not in b and "## Report" in b
    assert "Repo rules" not in b


def test_probe_signature_unchanged(svc):
    assert "## Report" in svc.brief("P/Game.md", "ship", probe=True)


def test_brief_stays_under_seven_thousand_chars(tmp_path, monkeypatch):
    # the default budget is 7000; even a previewed plan with long context fits, and the look step survives
    svc = make_env(tmp_path, monkeypatch, extra="preview: index.html\n")
    plan = svc.VAULT / "P" / "Game.md"
    plan.write_text(plan.read_text().replace(
        "Make the game launch.",
        "Make the game launch.\n\n" + (
            "The launch checklist has to cover the store page, the trailer, the press kit and the "
            "localisation pass, each of which has its own approval chain and its own dependencies. ") * 80))
    b = svc.brief("P/Game.md", "ship")
    assert len(b) <= 7000 and "## Look at it" in b and "Looked:" in b


def test_look_step_only_when_plan_has_preview(svc):
    assert "## Look at it" not in svc.brief("P/Game.md", "ship")


def test_preview_plan_brief_ends_with_look_step(tmp_path, monkeypatch):
    svc = make_env(tmp_path, monkeypatch, extra="preview: index.html\nbrief_budget: 100000\n")
    b = svc.brief("P/Game.md", "ship")
    assert "## Look at it" in b and "plangraph see P/Game.md --node ship" in b
    assert "Looked:" in b and b.index("## Look at it") > b.index("## Report")
    for png_hint in ("phone", "desktop", "vision"):
        assert png_hint in b[b.index("## Look at it"):]


def test_brief_invites_lesson_lines_in_the_report(svc):
    b = svc.brief("P/Game.md", "ship")
    assert "LESSON: <one line>" in b and "up to 3" in b
    assert b.index("LESSON:") > b.index("## Report")
