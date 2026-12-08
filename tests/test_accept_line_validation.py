"""Accept-line validation: bad accept:: lines fail at plan-write time (plangraph check),
not on a builder. A `screen:` line may only name a check `see` knows, a `run:` line that
uses `-m unittest` must name a dotted module (not a path or a .py), and a `you:` line must
have words after the prefix. Each problem is a warning naming the node and the bad line.

Covered (per brief): good screen line passes, prose after screen: flagged, unittest path
flagged, unittest module passes, empty you: flagged, pytest path lines NOT flagged.
"""
from plangraph.analysis import analyse
from plangraph.checks import validate_accept
from plangraph.model import load_plan


def plan(tmp_path, accept_lines):
    body = "".join(f"accept:: {a}\n" for a in accept_lines)
    text = f"# P\nGoal.\n\n## Ship\n{body}"
    v = tmp_path / "vault"
    v.mkdir(exist_ok=True)
    (v / "Plan.md").write_text(text)
    return analyse(load_plan(v, "Plan.md"))


def hits(an, code):
    return [c for c in an.checks if c["code"] == code]


# ---- screen: known check names only --------------------------------------------

def test_good_screen_line_passes(tmp_path):
    assert not hits(plan(tmp_path, ["screen: no-bars @phone"]), "screen-unknown-check")


def test_good_element_visible_screen_line_passes(tmp_path):
    assert not hits(plan(tmp_path, ["screen: element-visible #hud @phone"]), "screen-unknown-check")


def test_prose_after_screen_flagged(tmp_path):
    got = hits(plan(tmp_path, ["screen: the owner looks right"]), "screen-unknown-check")
    assert len(got) == 1
    assert got[0]["node"] == "ship" and got[0]["severity"] == "warn"
    assert "the owner looks right" in got[0]["msg"]       # names the bad line
    assert "'the'" in got[0]["msg"]                       # names the word read as a check
    assert "see" in got[0]["msg"]


# ---- run: -m unittest must name a module, not a path ---------------------------

def test_unittest_path_flagged(tmp_path):
    got = hits(plan(tmp_path, ["run: .venv/bin/python -m unittest tests/test_library_cache"]),
               "unittest-path")
    assert len(got) == 1
    assert got[0]["node"] == "ship" and got[0]["severity"] == "warn"
    assert "tests/test_library_cache" in got[0]["msg"]
    assert "tests.test_library_cache" in got[0]["msg"]    # the suggested module


def test_unittest_file_path_with_py_passes(tmp_path):
    # unittest converts a real file path ending in .py itself (checked on python 3.13)
    assert not hits(plan(tmp_path, ["run: .venv/bin/python -m unittest tests/test_library_cache.py"]),
                    "unittest-path")


def test_unittest_dotted_with_py_flagged(tmp_path):
    got = hits(plan(tmp_path, ["run: .venv/bin/python -m unittest tests.test_library_cache.py"]),
               "unittest-path")
    assert len(got) == 1
    assert "tests.test_library_cache" in got[0]["msg"]


def test_unittest_module_passes(tmp_path):
    assert not hits(plan(tmp_path, ["run: .venv/bin/python -m unittest tests.test_library_cache"]),
                    "unittest-path")


def test_pytest_path_not_flagged(tmp_path):
    # A pytest path is fine; only `-m unittest` must be a module.
    assert not hits(plan(tmp_path, ["run: .venv/bin/python -m pytest tests/test_library_cache.py"]),
                    "unittest-path")


# ---- you: needs words after the prefix -----------------------------------------

def test_empty_you_flagged(tmp_path):
    got = hits(plan(tmp_path, ["you:"]), "you-empty")
    assert len(got) == 1
    assert got[0]["node"] == "ship" and got[0]["severity"] == "warn"


def test_nonempty_you_not_flagged(tmp_path):
    assert not hits(plan(tmp_path, ["you: pick the shade"]), "you-empty")


# ---- pure validator -------------------------------------------------------------

def test_validate_accept_reports_each_bad_line_in_order():
    probs = validate_accept([
        "screen: owner the looks right",
        "run: python -m unittest tests/test_x",
        "you:",
    ])
    assert [p["code"] for p in probs] == ["screen-unknown-check", "unittest-path", "you-empty"]
    assert all(p["kind"] for p in probs)
    # the line as written is preserved so the owner can find it
    assert "tests/test_x" in probs[1]["msg"]


def test_validate_accept_clean_lines_are_quiet():
    assert validate_accept(["screen: no-stretch", "run: python -m unittest tests.test_x",
                            "you: feels right", "file: out.html exists"]) == []
