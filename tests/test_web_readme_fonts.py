"""web/README names the bundled fonts, not system fonts only."""
from pathlib import Path

import json

ROOT = Path(__file__).parent.parent


def _t(rel):
    return (ROOT / rel).read_text(encoding="utf-8")


def test_web_readme_does_not_claim_system_fonts_only():
    assert "system fonts only" not in _t("web/README.md")


def test_web_readme_names_the_two_bundled_families():
    t = _t("web/README.md")
    assert "IBM Plex Sans" in t and "JetBrains Mono" in t


def test_web_readme_says_the_fonts_are_bundled_not_fetched():
    t = _t("web/README.md")
    assert "@fontsource" in t and "bundled" in t
    assert "No UI kit" in t and "no CDN" in t


def test_the_bundled_fonts_match_what_the_page_uses():
    package = json.loads(_t("web/package.json"))
    deps = package["dependencies"]
    assert "@fontsource/ibm-plex-sans" in deps and "@fontsource/jetbrains-mono" in deps
    css = _t("web/src/styles.css")
    assert "@fontsource/ibm-plex-sans" in css and "@fontsource/jetbrains-mono" in css
