"""The docs name the keys a first build needs and the way out of the dead ends the run7 report hit."""
from pathlib import Path

ROOT = Path(__file__).parent.parent


def _t(rel):
    return (ROOT / rel).read_text(encoding="utf-8")


def test_plan_format_documents_test_and_changes_tests():
    t = _t("docs/plan-format.md")
    assert "## Tests and the gate" in t and "`test: <command>`" in t and "`changes_tests::" in t
    assert "tamper_undeclared_edit" in t and "no-test-line" in t


def test_readme_first_build_lists_the_keys():
    t = _t("README.md")
    assert "### Your first build" in t and "test: python3 -m unittest" in t and "changes_tests::" in t


def test_readme_no_hermes_first_build_names_the_plans_folder_copy():
    t = _t("README.md").split("### Your first build")[1].split("### ")[0]
    assert "without Hermes, copy `first-plan.md` from your plans folder (`~/plangraph/first-plan.md` by default) and edit it" in t
    assert "examples/first-plan.md" not in t


def test_hermes_doc_has_triage_updating_removing_customising():
    t = _t("docs/hermes.md")
    for h in ("## A card is stuck", "## Updating", "## Removing", "## Customising a skill"):
        assert h in t
    stuck = t.split("## A card is stuck")[1].split("## Updating")[0]
    assert stuck.index("archive") < stuck.index("specify")          # the workaround comes first
    assert "-p builder kanban" in stuck and "rewrite" in stuck
    assert "plangraph hermes setup --preset <same preset> --apply" in t


def test_the_example_plan_carries_test():
    assert "\ntest:" in _t("examples/first-plan.md").split("---")[1]


def test_shipped_skills_do_not_teach_developing_plangraph():
    skills = ROOT / "plangraph" / "hermes_assets" / "skills"
    text = "\n".join(p.read_text(encoding="utf-8") for p in skills.rglob("*.md"))
    for gone in ("factory.py", "web/fxdist", "owner" + " seat", "see.CHECKS", "web/e2e", "plangraph/see.py",
                 "Copy it\n     to a scratch folder"):
        assert gone not in text, gone
