"""scripts/release_notes.py: a CHANGELOG section is the release notes, and is checked before a tag."""
import importlib.util
from pathlib import Path

ROOT = Path(__file__).parent.parent
spec = importlib.util.spec_from_file_location("release_notes", ROOT / "scripts/release_notes.py")
rn = importlib.util.module_from_spec(spec)
spec.loader.exec_module(rn)

GOOD = ("Roles let you choose which agent takes which kind of work, each with its own limits and its own model.\n\n"
        "### Added\n- Roles.\n\n### Upgrading\nPlans from 0.3 open unchanged.")
LOG = f"# Changelog\n\n## [Unreleased]\n\n## [1.0.0] - 2026-12-14\n\n{GOOD}\n\n## [0.9.0] - 2026-12-01\n\nOld.\n\n[1.0.0]: x\n"


def test_section_is_the_body_between_versions():
    assert rn.section("1.0.0", LOG) == GOOD
    assert rn.section("0.9.0", LOG) == "Old."
    assert rn.section("2.0.0", LOG) == ""


def test_ready_notes_pass():
    assert rn.problems(GOOD) == []


def test_each_missing_part_is_named():
    p = rn.problems("### Fixed\n- A fix.")
    assert any("summary" in x for x in p) and any("Upgrading" in x for x in p)
    p = rn.problems(GOOD.replace("### Added\n- Roles.\n\n", ""))
    assert any("Added, Changed, Fixed or Removed" in x for x in p)
    assert any("Plan format" in x for x in rn.problems("Plan format: unchanged\n\n" + GOOD))


def test_house_style_applies_to_release_notes():
    assert any("dash" in x for x in rn.problems(GOOD.replace("each with", "\u2014 each with")))


def test_every_released_section_in_this_repo_is_ready():
    import re
    text = (ROOT / "CHANGELOG.md").read_text()
    for v in re.findall(r"(?m)^## \[(\d+\.\d+\.\d+)\]", text):
        assert rn.problems(rn.section(v, text)) == [], v
