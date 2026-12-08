"""Per-node preview queries: a `screen:` line can open its own screen.

The plan's `preview_query:` is one for the whole plan, so sibling screen cards can't each
open their own screen. A node may carry its own query on a `screen:` line —
`screen: no-page-errors ?screen=voice` (`&screen=voice` and bare `screen=voice` are read the
same) — and that query is merged over the plan's (`see.merge_query`: same key, the node's
wins). One node opens one screen, so its lines must agree with each other: a second distinct
query refuses the run (`see.check_lines`) — every line fails with the disagreement, the
browser never starts.

Covered (per brief): the three spellings and what is *not* a query (CSS attribute
selectors, `@phone` suffixes), the plan-over-node merge, query stripping from selectors and
judging, the one-node-one-screen refusal without a browser, and — with a browser — the merged
URL really reaching the page (both added keys and a same-key override).
"""
import json

import pytest

from plangraph import see

NO_BROWSER = see.unavailable()
needs_browser = pytest.mark.skipif(bool(NO_BROWSER), reason=f"no headless Chromium here: {NO_BROWSER}")

PAGE = ("<!doctype html><html><head><link rel=stylesheet href=/app.css></head><body>"
        "<div id=app></div><script src=/app.js></script></body></html>")
CSS = "html,body{margin:0}#app{display:block;width:100vw;height:100vh;background:#357}"
JS = "document.getElementById('app').dataset.q = location.search"


@pytest.fixture()
def repo(tmp_path):
    (tmp_path / "web").mkdir()
    (tmp_path / "web" / "index.html").write_text(PAGE)
    (tmp_path / "web" / "app.css").write_text(CSS)
    (tmp_path / "web" / "app.js").write_text(JS)
    return tmp_path


# ---------------------------------------------------------------- the line's query

def test_query_of_line_spellings():
    assert see.query_of_line("no-page-errors ?screen=voice") == "?screen=voice"
    assert see.query_of_line("no-bars &screen=text") == "?screen=text"
    assert see.query_of_line("element-visible #score screen=voice") == "?screen=voice"
    assert see.query_of_line("no-page-errors ?a=1&b=2") == "?a=1&b=2"
    assert see.query_of_line("no-page-errors ?screen=voice @phone") == "?screen=voice"


def test_query_of_line_none():
    assert see.query_of_line("no-page-errors") == ""
    assert see.query_of_line("no-bars @phone") == ""
    assert see.query_of_line("element-visible #score") == ""
    # a CSS attribute selector is not a query
    assert see.query_of_line("element-visible [data-x=1]") == ""


def test_query_stays_in_the_check_target():
    # parse_check keeps the query in the target: that is how it flows through
    # parse_accept -> verify's screen run -> check_lines untouched
    assert see.parse_check("no-page-errors ?screen=voice") == (
        "no-page-errors", "?screen=voice", ("desktop", "phone"))
    assert see.parse_check("element-visible #score ?screen=voice @phone") == (
        "element-visible", "#score ?screen=voice", ("phone",))


def test_line_queries_distinct():
    assert see.line_queries(["no-page-errors ?screen=voice", "no-bars ?screen=voice"]) == ["?screen=voice"]
    assert see.line_queries(["no-page-errors ?screen=voice", "no-bars screen=text"]) == ["?screen=voice", "?screen=text"]
    assert see.line_queries(["no-page-errors", "no-bars"]) == []
    assert see.line_queries([]) == []


# ---------------------------------------------------------------- the merge

def test_merge_query_node_wins():
    assert see.merge_query("fixtures=1", "?screen=voice") == "?fixtures=1&screen=voice"
    assert see.merge_query("?fixtures=1", "&screen=voice") == "?fixtures=1&screen=voice"
    assert see.merge_query("?screen=home", "?screen=voice") == "?screen=voice"
    assert see.merge_query("", "?screen=voice") == "?screen=voice"
    assert see.merge_query("fixtures=1", "") == "?fixtures=1"
    assert see.merge_query("", "") == ""


def test_merge_query_keeps_the_base_params():
    assert see.merge_query("?fixtures=1&agent=worker", "?screen=voice") == "?fixtures=1&agent=worker&screen=voice"


# ---------------------------------------------------------------- stripping

def _facts():
    v = {"viewport": {"w": 100, "h": 100}, "main": None,
         "errors": {"page": [], "console": []},
         "selectors": {"#score": {"visible": True, "found": 1}}}
    return {"viewports": {"desktop": dict(v), "phone": dict(v)}, "notFound": []}


def test_selector_and_judge_strip_the_query():
    assert see.selectors_of(["element-visible #score ?screen=voice"]) == ["#score"]
    assert see.selectors_of(["element-visible [data-x=1]"]) == ["[data-x=1]"]
    ok, msg = see.judge("element-visible #score ?screen=voice", _facts())
    assert ok and "#score is visible" in msg
    ok, msg = see.judge("no-page-errors ?screen=voice", _facts())
    assert ok and "no page or console errors" in msg


def test_only_element_visible_args_become_selectors():
    # selectors_of must not hand the browser the arguments of any other check —
    # including their queries — so a plain `screen:` line measures nothing.
    assert see.selectors_of(["no-page-errors ?screen=voice", "no-bars &screen=voice",
                             "fills-viewport"]) == []
    assert see.selectors_of(["no-page-errors ?screen=voice", "fills-viewport",
                             "element-visible #a", "no-bars &screen=voice"]) == ["#a"]


# ---------------------------------------------------------------- one node, one screen

def test_mixed_queries_refuse_the_run_without_a_browser():
    res, facts = see.check_lines(None, "index.html",
                                 ["no-page-errors ?screen=voice", "no-bars ?screen=text"],
                                 preview_query="fixtures=1")
    assert facts is None                        # the browser never starts
    assert all(not ok for ok, _ in res) and len(res) == 2
    assert "?screen=voice" in res[0][1] and "?screen=text" in res[0][1]
    assert res[0][1] == res[1][1]
    assert "one task opens one screen" in res[0][1]


def test_single_query_proceeds_to_the_run():
    # same node, one query: no refusal — the run goes on and dies on the missing
    # workspace (root None), which proves the gate let it through
    res, facts = see.check_lines(None, "index.html", ["no-page-errors ?screen=voice"])
    assert facts is None
    assert "disagree" not in res[0][1]
    assert "usable workspace" in res[0][1]


def test_no_queries_is_the_plan_business_as_before():
    res, facts = see.check_lines(None, "index.html", ["no-page-errors", "no-bars"])
    assert facts is None
    assert all("disagree" not in msg for _, msg in res)


# ---------------------------------------------------------------- with a browser

@needs_browser
def test_node_query_is_merged_over_the_plan_query(repo, tmp_path):
    res, facts = see.check_lines(str(repo), "index.html", ["fills-viewport ?screen=voice"],
                                 str(tmp_path / "ok"), preview_root="web", preview_query="fixtures=1")
    assert res[0][0] is True
    assert facts is not None                   # the run happened; facts is a dict here
    assert facts["previewQuery"] == "?fixtures=1&screen=voice"
    assert facts["url"].endswith("/index.html?fixtures=1&screen=voice")
    assert json.loads((tmp_path / "ok" / "facts.json").read_text())["previewQuery"] == "?fixtures=1&screen=voice"


@needs_browser
def test_node_query_overrides_a_same_key_plan_query(repo, tmp_path):
    res, facts = see.check_lines(str(repo), "index.html", ["fills-viewport ?screen=voice"],
                                 str(tmp_path / "ok2"), preview_root="web", preview_query="?screen=home")
    assert res[0][0] is True
    assert facts is not None                   # the run happened; facts is a dict here
    assert facts["previewQuery"] == "?screen=voice"
    assert facts["url"].endswith("/index.html?screen=voice")


@needs_browser
def test_plan_query_without_node_query_is_unchanged(repo, tmp_path):
    res, facts = see.check_lines(str(repo), "index.html", ["fills-viewport"],
                                 str(tmp_path / "ok3"), preview_root="web", preview_query="?fixtures=1")
    assert res[0][0] is True
    assert facts is not None                   # the run happened; facts is a dict here
    assert facts["previewQuery"] == "?fixtures=1"
    assert facts["url"].endswith("/index.html?fixtures=1")
