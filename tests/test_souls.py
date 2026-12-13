"""Shipped role personas: the files, the manifest, and how a profile's SOUL.md is classified and written."""
import hashlib
import json
from pathlib import Path

import pytest

from plangraph import souls

FORBIDDEN = ("pa" + "cey", "spo" + "oky", "home" + "lab", "qw" + "en", "bas" + "alt", "lla" + "ma", "192" + ".168", "/ro" + "ot/", "priv" + "ate", "5p00" + "kyy"[:0] + "ky", "pcon" + "ning")
DEFAULT = souls.HERMES_DEFAULTS[0]
ROLES = souls.ROLES
SHIPPED_VERSION = {"planner": 2,    # planner: one-shot drafting is told not to explore (survey applies to cards)
                   "builder": 2, "reviewer": 2, "reviewer_light": 2}   # 2: the published commit message and TESTING:


@pytest.mark.parametrize("role", ROLES)
def test_shipped_file_is_small_clean_and_listed(role):
    text = (souls.SOULS_DIR / f"{role}.md").read_text(encoding="utf-8")
    assert 200 < len(text.encode()) <= 2500
    assert "\u2014" not in text and "\u2013" not in text
    low = text.lower()
    assert not [w for w in FORBIDDEN if w in low]
    m = souls.manifest()[role]
    assert m["file"] == f"{role}.md" and m["version"] == SHIPPED_VERSION.get(role, 1)
    assert m["sha256"] == hashlib.sha256((souls.SOULS_DIR / m["file"]).read_bytes()).hexdigest(), \
        "a shipped persona changed: bump its version in manifest.json and update the sha256"
    assert souls.shipped(role) == text


def test_manifest_covers_exactly_the_roles():
    assert set(souls.manifest()) == set(ROLES)
    assert set(p.stem for p in souls.SOULS_DIR.glob("*.md")) == set(ROLES)


def test_package_data_ships_the_souls():
    py = (Path(__file__).parent.parent / "pyproject.toml").read_text(encoding="utf-8")
    assert "hermes_assets/**/*" in py


def _home(tmp_path, text=None, raw=None):
    h = tmp_path / "profile"
    h.mkdir()
    if raw is not None:
        (h / "SOUL.md").write_bytes(raw)
    elif text is not None:
        (h / "SOUL.md").write_text(text, encoding="utf-8", newline="")
    return h


def test_classify_missing(tmp_path):
    assert souls.classify(_home(tmp_path), "builder") == "missing"
    assert souls.classify(_empty(tmp_path), "builder") == "missing"


def _empty(tmp_path):
    h = tmp_path / "blank"
    h.mkdir()
    (h / "SOUL.md").write_text("  \n")
    return h


@pytest.mark.parametrize("variant", [
    DEFAULT,
    "\ufeff" + DEFAULT,
    DEFAULT + "\r\n",
    souls.HERMES_DEFAULTS[3].replace("\n", "\r\n"),
    DEFAULT + "\n\n   \n",
    "  " + DEFAULT + "  ",
    DEFAULT.replace("\u2014", "--"),
    DEFAULT.replace("\u2014", "--") + "   \r\n\r\n",
    souls.HERMES_DEFAULTS[2],
    souls.HERMES_DEFAULTS[3],
    souls.HERMES_DEFAULTS[4],
])
def test_classify_hermes_default_variants(tmp_path, variant):
    assert souls.classify(_home(tmp_path, variant), "builder") == "hermes-default"


@pytest.mark.live
def test_the_embedded_default_matches_this_hermes_if_installed():
    try:
        from hermes_cli.default_soul import DEFAULT_SOUL_MD
    except ImportError:
        pytest.skip("hermes_cli is not importable in this Python; put a Hermes Agent checkout on PYTHONPATH to run this")
    assert DEFAULT_SOUL_MD in souls.HERMES_DEFAULTS


def test_classify_shipped_and_formatting_noise(tmp_path):
    t = souls.shipped("builder")
    assert souls.classify(_home(tmp_path, t), "builder") == "shipped"
    assert souls.classify(_mk(tmp_path, "b", "\ufeff" + t.replace("\n", "\r\n")), "builder") == "shipped"
    assert souls.classify(_mk(tmp_path, "c", t), "reviewer") == "edited"   # another role's text is not this role's


def _mk(tmp_path, name, text=None):
    h = tmp_path / name
    h.mkdir()
    if text is not None:
        (h / "SOUL.md").write_text(text, encoding="utf-8", newline="")
    return h


def test_one_character_edit_is_edited(tmp_path):
    t = souls.shipped("builder")
    assert souls.classify(_mk(tmp_path, "a", t + "x"), "builder") == "edited"
    assert souls.classify(_mk(tmp_path, "b", t.replace("Be direct", "Be Direct")), "builder") == "edited"
    assert souls.classify(_mk(tmp_path, "c", DEFAULT + " Also: be kind."), "builder") == "edited"
    assert souls.classify(_mk(tmp_path, "d", "You are my assistant."), "builder") == "edited"


def test_undecodable_soul_is_edited(tmp_path):
    assert souls.classify(_home(tmp_path, raw=b"\xff\xfe\x00bad"), "builder") == "edited"


def test_shipped_old_is_what_an_older_plangraph_wrote(tmp_path):
    h = _mk(tmp_path, "old", "You are the builder, old text v0.")
    (h / souls.MARKER).write_text(json.dumps({"role": "builder", "version": 0, "sha256": souls.sha256("You are the builder, old text v0.")}))
    assert souls.classify(h, "builder") == "shipped-old"
    (h / "SOUL.md").write_text("You are the builder, old text v0. And my edit.")
    assert souls.classify(h, "builder") == "edited"


def test_install_writes_text_and_marker_once(tmp_path):
    h = _mk(tmp_path, "p")
    souls.install(h, "reviewer")
    assert (h / "SOUL.md").read_text(encoding="utf-8") == souls.shipped("reviewer")
    mk = json.loads((h / souls.MARKER).read_text())
    assert mk == {"schema": 1, "role": "reviewer", "version": 2, "sha256": souls.sha256(souls.shipped("reviewer"))}
    assert souls.classify(h, "reviewer") == "shipped"
    before = ((h / "SOUL.md").read_bytes(), (h / souls.MARKER).read_bytes())
    souls.install(h, "reviewer")
    assert ((h / "SOUL.md").read_bytes(), (h / souls.MARKER).read_bytes()) == before


def test_install_replaces_a_hermes_default_but_never_an_edit(tmp_path):
    h = _mk(tmp_path, "d", "\ufeff" + DEFAULT.replace("\u2014", "--"))
    souls.install(h, "planner")
    assert souls.classify(h, "planner") == "shipped"
    e = _mk(tmp_path, "e", "My own persona.\n")
    souls.install(e, "planner")
    assert (e / "SOUL.md").read_bytes() == b"My own persona.\n" and not (e / souls.MARKER).exists()


def test_plan_acts(tmp_path):
    a, w = souls.plan("builder", "builder", _mk(tmp_path, "m"))
    assert (a["id"], a["state"]) == ("soul-builder", "do") and w
    a, w = souls.plan("builder", "builder", _mk(tmp_path, "h", DEFAULT))
    assert a["state"] == "do" and w and "generic persona" in a["say"]
    e = _mk(tmp_path, "e", "mine")
    a, w = souls.plan("builder", "builder", e)
    assert a["state"] == "ok" and w is None and (e / "SOUL.md").read_text() == "mine"
    s = _mk(tmp_path, "s")
    souls.install(s, "builder")
    a, w = souls.plan("builder", "builder", s)
    assert a["state"] == "ok" and w is None
    # a newer shipped version: report, change nothing
    (s / "SOUL.md").write_text("old shipped text")
    (s / souls.MARKER).write_text(json.dumps({"role": "builder", "version": 0, "sha256": souls.sha256("old shipped text")}))
    a, w = souls.plan("builder", "builder", s)
    assert a["state"] == "ok" and w is None and "update available" in a["say"]
    assert (s / "SOUL.md").read_text() == "old shipped text"


def test_planner_soul_scopes_surveying_to_cards_not_one_shot_drafts():
    text = souls.shipped("planner")
    assert "Survey before you write. Read the real repository" not in text
    assert "On a card, survey before you write" in text
    assert "do not call tools" in text
