"""Screen checks need Node, Playwright and Chromium, which plangraph does not install. The doctor and `plangraph check`
say so up front instead of letting a `screen:` line fail later."""
from plangraph import analysis, model, registry, see, settings

PLAN = """---
type: plan
---
# P
Goal.

## Task
id:: t
code:: index.html
accept:: {line}
"""


def _plan(tmp_path, line):
    (tmp_path / "P.md").write_text(PLAN.format(line=line))
    return model.load_plan(tmp_path, "P.md")


def _codes(plan):
    return [c for c in analysis.analyse(plan).checks if c["code"] == "screen-tool-missing"]


def test_doctor_screen_item_ok_when_the_tools_are_there(monkeypatch):
    monkeypatch.setattr(see, "unavailable", lambda: None)
    items = {i["id"]: i for i in registry.doctor(None, None)}
    assert items["screen-checks"]["state"] == "ok" and "can run" in items["screen-checks"]["say"]


def test_doctor_screen_item_is_a_warn_with_the_reason_and_the_fix(monkeypatch):
    monkeypatch.setattr(see, "unavailable", lambda: "Node.js is not installed")
    i = {i["id"]: i for i in registry.doctor(None, None)}["screen-checks"]
    assert i["state"] == "warn" and "Node.js is not installed" in i["say"], i
    assert "npm i playwright && npx playwright install chromium" in i["fix"] and "PLANGRAPH_PW_ROOT" in i["fix"], i


def test_quick_doctor_does_not_start_node(monkeypatch):
    def boom():
        raise AssertionError("quick mode must not probe")
    monkeypatch.setattr(see, "_probe_cache", {})
    monkeypatch.setattr(see, "_probe", boom)
    i = {i["id"]: i for i in registry.doctor(None, None, quick=True)}["screen-checks"]
    assert i["state"] == "ok" and "not checked in quick mode" in i["say"], i


def test_quick_doctor_reuses_a_known_answer(monkeypatch):
    monkeypatch.setattr(see, "_probe_cache", {"": "Playwright is not installed"})
    monkeypatch.delenv("PLANGRAPH_PW_ROOT", raising=False)
    i = {i["id"]: i for i in registry.doctor(None, None, quick=True)}["screen-checks"]
    assert i["state"] == "warn" and "Playwright is not installed" in i["say"], i


def test_check_warns_once_when_a_plan_has_screen_lines_and_no_browser(tmp_path, monkeypatch):
    monkeypatch.setattr(see, "unavailable", lambda: "Playwright is not installed")
    plan = _plan(tmp_path, "screen: fills-viewport")
    got = _codes(plan)
    assert len(got) == 1 and got[0]["severity"] == "warn", got
    assert "Playwright is not installed" in got[0]["msg"] and "plangraph hermes doctor" in got[0]["msg"]


def test_check_is_quiet_when_the_browser_is_there_or_the_plan_has_no_screen_lines(tmp_path, monkeypatch):
    monkeypatch.setattr(see, "unavailable", lambda: None)
    assert _codes(_plan(tmp_path, "screen: fills-viewport")) == []
    monkeypatch.setattr(see, "unavailable", lambda: "Node.js is not installed")
    assert _codes(_plan(tmp_path, "run: echo hi")) == []


def test_flow_help_describes_both_flows_without_ranking():
    s = next(x for x in settings.Schema().public()["settings"] if x["key"] == "plans.flow") if isinstance(settings.Schema().public(), dict) and "settings" in settings.Schema().public() else None
    text = s["help"] if s else str(settings.Schema().public())
    assert "recommended" not in text.lower()
    assert "lane:" in text and "old:" in text
