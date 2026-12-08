"""The shipped worker and reviewer skills say what the lane flow needs them to say."""
import re
from pathlib import Path

SK = Path(__file__).resolve().parent.parent / "hermes" / "skills"


def _read(name: str) -> str:
    return (SK / name / "SKILL.md").read_text()


def _front(text: str) -> dict:
    m = re.match(r"---\n(.*?)\n---\n", text, re.S)
    assert m, "no frontmatter"
    return dict(re.findall(r'^(\w+):\s*"?(.*?)"?\s*$', m.group(1), re.M))


def test_every_shipped_skill_has_matching_name_and_a_use_when_description():
    for d in sorted(p for p in SK.iterdir() if (p / "SKILL.md").is_file()):
        f = _front((d / "SKILL.md").read_text())
        assert f["name"] == d.name
        assert f["description"].startswith("Use when") and len(f["description"]) <= 200


def test_review_skill_is_known_to_the_registry_and_installable(tmp_path, monkeypatch):
    from plangraph import registry
    assert {"plangraph-worker", "plangraph-review", "plangraph-look"} <= registry.repo_skills()
    monkeypatch.setattr(registry, "HERMES", tmp_path / "hermes")
    lines = registry.install_skills(["reviewer"])
    assert any("plangraph-review" in l and l.startswith("would link") for l in lines)


def test_worker_names_the_reviewer_and_never_hands_off_red():
    t = _read("plangraph-worker")
    assert "kanban_request_review" in t and "reviewer=" in t
    assert "plangraph verify" in t and "Never hand off without green checks" in t
    # the run-1 failure: a hand-off with no reviewer comes back to the builder
    assert "review your own work" in t


def test_worker_leaves_findings_as_comments_not_cards():
    t = _read("plangraph-worker")
    assert "`finding:`" in t and "kanban_comment" in t
    assert re.search(r"Never create cards", t)


def test_reviewer_runs_verify_first_and_red_means_request_changes():
    t = _read("plangraph-review")
    assert "sdlc-review" in t
    assert t.index("plangraph verify") < t.index("kanban_complete")  # checks come before any verdict
    red = t[t.index("**Red:**"):t.index("**Green:**")]
    assert "kanban_request_changes" in red and "do not approve" in red.lower()


def test_reviewer_leaves_findings_and_judges_lessons():
    t = _read("plangraph-review")
    assert "`finding:`" in t and "Never create cards" in t
    assert "KEEP: <lesson>" in t


def test_skills_keep_the_existing_worker_contract():
    t = _read("plangraph-worker")
    for kept in ("**Starting point**", "**Owns**", "**Done when**", "LESSON: <one line>", "Looked:"):
        assert kept in t


def test_look_skill_is_forced_first_and_the_cap_is_three():
    from plangraph import service
    assert service.MAX_SKILLS == 3 and service.LOOK_SKILL == "plangraph-look"

    class P:
        meta = {"preview": "index.html", "skills": "plangraph-worker, a, b"}
        nodes = {}
    assert service.skills_for(P(), "x", ["plangraph-review"]) == ["plangraph-look", "plangraph-review", "plangraph-worker"]
