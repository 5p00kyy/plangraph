"""The look-check page is reachable from the README and its accept line is named."""
from pathlib import Path

ROOT = Path(__file__).parent.parent


def _t(rel):
    return (ROOT / rel).read_text(encoding="utf-8")


def _section(text, start, end):
    return text.split(start, 1)[1].split(end, 1)[0]


def test_documentation_list_links_the_look_check_page():
    docs = _section(_t("README.md"), "## Documentation", "## Contributing")
    assert docs.count("(docs/look-check.md)") == 1
    assert (ROOT / "docs" / "look-check.md").is_file()


def test_checks_step_names_look_and_points_at_the_page():
    step = _section(_t("README.md"), "**4. Checks.**", "**5. Landed.**")
    assert "`look:`" in step
    assert "screenshots" in step and "rubric" in step
    assert "(docs/look-check.md)" in step
    for kind in ("`screen:`", "`you:`"):
        assert kind in step


def test_look_check_page_keeps_its_rubric_and_pass_mark():
    page = _t("docs/look-check.md")
    assert "## The rubric" in page and "## The pass mark" in page
    assert "The default is **7 out of 10**" in page
    assert "accept:: look: <glob> [min N]" in page
