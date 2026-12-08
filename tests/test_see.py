"""plangraph see: serving a preview, measuring facts and judging screen: checks (browser tests skip without Chromium)."""
import json
import os
import shutil
import socket
import urllib.error
import urllib.request
from pathlib import Path

import pytest

from plangraph import see

FIX = Path(__file__).parent / "fixtures" / "see"
NO_BROWSER = see.unavailable()
needs_browser = pytest.mark.skipif(bool(NO_BROWSER), reason=f"no headless Chromium here: {NO_BROWSER}")
ALL = ["fills-viewport", "no-stretch", "no-bars", "no-page-errors", "long-press-prevented"]


@pytest.fixture(scope="module")
def facts(tmp_path_factory):
    """One browser run per fixture page, shared by the tests below."""
    out = {}
    for name in ("good", "letterboxed", "stretched", "broken"):
        out[name] = see.see(str(FIX), name + ".html", str(tmp_path_factory.mktemp(name)), selectors=["#score", "#hidden", "#nope"])
    return out


def verdicts(f, checks=ALL):
    return {c: see.judge(c, f) for c in checks}


# ---- pure: parsing, server, messages (no browser) ----
def test_parse_check_suffix_and_selector():
    assert see.parse_check("fills-viewport") == ("fills-viewport", "", ("desktop", "phone"))
    assert see.parse_check("No-Bars @phone") == ("no-bars", "", ("phone",))
    assert see.parse_check("element-visible #hud .a > b @desktop") == ("element-visible", "#hud .a > b", ("desktop",))
    assert see.selectors_of(["no-bars", "element-visible #a", "element-visible #a @phone", "element-visible .b"]) == ["#a", ".b"]


def test_unknown_check_fails_clearly_without_a_browser():
    ok, msg = see.judge("sparkles @phone", {})
    assert ok is False and "unknown screen check 'sparkles'" in msg and "fills-viewport" in msg
    res, facts = see.check_lines(None, "", ["sparkles"])
    assert facts is None and res[0][0] is False and "unknown screen check" in res[0][1]


def test_preview_target_rules(tmp_path):
    (tmp_path / "web").mkdir()
    (tmp_path / "web" / "index.html").write_text("x")
    (tmp_path / ".secret.html").write_text("x")
    assert see.preview_target(str(tmp_path), "web") == "web/index.html"
    assert see.preview_target(str(tmp_path), "web/index.html") == "web/index.html"
    for bad, word in (("", "no preview"), ("nope.html", "does not exist"), ("../x.html", "outside"), (".secret.html", "hidden")):
        with pytest.raises(ValueError, match=word):
            see.preview_target(str(tmp_path), bad)


def test_serve_dir_serves_files_hides_dotfiles_and_stops(tmp_path):
    (tmp_path / "a.html").write_text("hello")
    (tmp_path / ".env").write_text("secret")
    with see.serve_dir(str(tmp_path)) as base:
        assert urllib.request.urlopen(base + "a.html").read() == b"hello"
        with pytest.raises(urllib.error.HTTPError) as e:
            urllib.request.urlopen(base + ".env")
        assert e.value.code == 404
        port = int(base.rsplit(":", 1)[1].strip("/"))
    with pytest.raises(OSError):
        socket.create_connection(("127.0.0.1", port), timeout=1).close()


def test_missing_browser_is_could_not_run_not_a_pass(tmp_path, monkeypatch):
    monkeypatch.setattr(see, "unavailable", lambda: "Chromium could not start: not installed")
    res, f = see.check_lines(str(FIX), "good.html", ["no-bars", "no-page-errors @phone"])
    assert f is None and [r[0] for r in res] == [False, False]
    assert all(r[1].startswith("could not run: Chromium could not start") for r in res)
    with pytest.raises(see.CouldNotRun):
        see.see(str(FIX), "good.html", str(tmp_path / "o"))


def test_no_preview_fails_clearly(monkeypatch):
    monkeypatch.setattr(see, "unavailable", lambda: None)
    res, f = see.check_lines(str(FIX), "", ["fills-viewport"])
    assert f is None and res[0][0] is False and "no preview: line" in res[0][1]


# ---- browser ----
@needs_browser
def test_outputs_and_facts_shape(facts):
    f = facts["good"]
    out = Path(f["out"])
    assert (out / "desktop.png").stat().st_size > 500 and (out / "phone.png").stat().st_size > 500
    assert json.loads((out / "facts.json").read_text())["preview"] == "good.html"
    d, p = f["viewports"]["desktop"], f["viewports"]["phone"]
    assert (d["viewport"]["w"], d["viewport"]["h"], d["viewport"]["dpr"]) == (1440, 900, 1)
    assert (p["viewport"]["w"], p["viewport"]["h"], p["viewport"]["dpr"]) == (412, 915, 3)
    assert p["main"]["tag"] == "canvas" and p["main"]["id"] == "game"
    assert p["main"]["intrinsic"] == {"w": 1236, "h": 2745}          # css size x scale 3
    assert d["main"]["box"]["w"] == 1440 and d["scroll"] == {"w": 1440, "h": 900}
    assert p["main"]["css"]["touchAction"] == "none" and p["main"]["css"]["userSelect"] == "none"
    assert p["main"]["css"]["touchCallout"] == "none"
    assert p["main"]["contextmenuPrevented"] is True
    assert f["seconds"] < 60
    assert (Path(f["out"]) / "phone.png").read_bytes()[:8] == b"\x89PNG\r\n\x1a\n"


@needs_browser
def test_good_page_passes_every_check(facts):
    for c, (ok, msg) in verdicts(facts["good"]).items():
        assert ok, f"{c}: {msg}"
    assert see.judge("element-visible #score", facts["good"])[0] is True


@needs_browser
def test_letterboxed_fails_fills_and_bars_but_not_stretch(facts):
    v = verdicts(facts["letterboxed"])
    assert v["no-stretch"][0] is True and v["no-page-errors"][0] is True
    ok, msg = v["fills-viewport"]
    assert not ok and "412x232" in msg and "25.3%" in msg and "at least 98%" in msg
    ok, msg = v["no-bars"]
    assert not ok and "top 37.3% of the height" in msg and "at most 2%" in msg
    assert see.judge("fills-viewport @desktop", facts["letterboxed"])[0] is False    # 90% on desktop too
    assert see.judge("no-bars @phone", facts["letterboxed"])[0] is False
    assert see.judge("no-bars @desktop", facts["letterboxed"])[1].startswith("desktop:")


@needs_browser
def test_stretched_fails_no_stretch_only(facts):
    v = verdicts(facts["stretched"])
    assert v["fills-viewport"][0] and v["no-bars"][0] and v["no-page-errors"][0]
    ok, msg = v["no-stretch"]
    assert not ok and "412x915" in msg and "640x480" in msg and "66.2% stretched" in msg and "within 2%" in msg
    assert "desktop: " in msg and "phone: " in msg                    # both viewports are reported


@needs_browser
def test_page_error_is_reported(facts):
    ok, msg = see.judge("no-page-errors", facts["broken"])
    assert not ok and "2 page or console errors, expected none" in msg and "ship is not defined" in msg
    phone = facts["broken"]["viewports"]["phone"]["errors"]
    assert any("ship is not defined" in e for e in phone["page"]) and any("ship.png" in e for e in phone["console"])


@needs_browser
def test_long_press_prevented_fails_when_contextmenu_open(facts):
    ok, msg = see.judge("long-press-prevented @phone", facts["stretched"])
    assert not ok and "contextmenu" in msg and "user-select is auto, expected none" in msg
    assert see.judge("long-press-prevented @phone", facts["good"])[0] is True


@needs_browser
def test_element_visible(facts):
    g = facts["good"]
    assert see.judge("element-visible #score @phone", g)[0] is True
    ok, msg = see.judge("element-visible #hidden", g)
    assert not ok and "on the page (1 match) but not visible" in msg
    ok, msg = see.judge("element-visible #nope @desktop", g)
    assert not ok and "0 matches" in msg
    assert see.judge("element-visible", g)[0] is False                # selector required


@needs_browser
def test_summary_names_paths_and_numbers(facts):
    text = see.summary(facts["good"])
    assert "phone.png" in text and "desktop.png" in text and "facts.json" in text and "412x915 @3x" in text


@needs_browser
def test_one_browser_run_serves_many_lines(tmp_path):
    res, f = see.check_lines(str(FIX), "good.html", ["fills-viewport", "no-bars @phone", "bogus", "element-visible #score"], str(tmp_path / "o"))
    assert [r[0] for r in res] == [True, True, False, True] and f["out"] == str(tmp_path / "o")


# ---- a plain DOM website: nothing to stretch, and things below the fold ----
@pytest.fixture(scope="module")
def dom(tmp_path_factory):
    return see.see(str(FIX), "dom.html", str(tmp_path_factory.mktemp("dom")),
                   selectors=["#order-form", "#under", "#ghost", "#hidden", "#empty", "#top", "#nope"])


@needs_browser
def test_no_stretch_is_not_applicable_on_a_page_with_no_canvas_or_image(dom):
    ok, msg = see.judge("no-stretch", dom)
    assert ok, msg
    assert "not applicable" in msg and "canvas" in msg
    assert see.judge("no-stretch @phone", dom)[0] is True


@needs_browser
def test_no_stretch_still_fails_a_stretched_canvas(facts):
    assert see.judge("no-stretch", facts["stretched"])[0] is False
    assert "not applicable" not in see.judge("no-stretch", facts["good"])[1]


def test_no_stretch_is_not_applicable_judged_from_facts():
    """No browser: a page whose biggest thing is a <div> has nothing to compare, and does not block the builder."""
    box = {"x": 0, "y": 0, "w": 412, "h": 915}
    v = {"viewport": {"w": 412, "h": 915, "dpr": 3}, "errors": {"page": [], "console": []}, "selectors": {},
         "main": {"tag": "div", "id": None, "box": box, "shown": box, "intrinsic": None, "css": {}},
         "media": None}
    ok, msg = see.judge("no-stretch", {"viewports": {"desktop": v, "phone": v}})
    assert ok and "not applicable" in msg


@needs_browser
def test_element_visible_scrolls_to_something_below_the_fold(dom):
    assert dom["viewports"]["phone"]["scroll"]["h"] > 2000          # the form really is far below the first screen
    ok, msg = see.judge("element-visible #order-form", dom)
    assert ok, msg
    assert see.judge("element-visible #top", dom)[0] is True


@needs_browser
def test_element_visible_still_fails_hidden_empty_missing_and_covered(dom):
    ok, msg = see.judge("element-visible #hidden", dom)
    assert not ok and "not visible" in msg
    assert see.judge("element-visible #empty", dom)[0] is False
    ok, msg = see.judge("element-visible #nope", dom)
    assert not ok and "0 matches" in msg
    ok, msg = see.judge("element-visible #under", dom)
    assert not ok and "covered" in msg
    assert see.judge("element-visible #ghost", dom)[0] is True      # pointer-events:none is not "covered"


@needs_browser
def test_scrolling_for_a_selector_does_not_move_the_screenshot_or_the_other_facts(dom):
    d = dom["viewports"]["desktop"]
    assert d["main"]["box"]["y"] == 80         # the page's biggest block is measured at the top, before any scrolling for a selector
