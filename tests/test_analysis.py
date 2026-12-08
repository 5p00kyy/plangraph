"""Plan checks that read accept lines: prose no machine runs is flagged, `you:` and typed lines are not."""
from plangraph.analysis import analyse
from plangraph.model import load_plan


def plan_with(tmp_path, accept, meta=""):
    (tmp_path / "P").mkdir(exist_ok=True)
    lines = "".join(f"accept:: {a}\n" for a in accept)
    (tmp_path / "P" / "a.md").write_text(f"---\ntype: plan\n{meta}---\n# A\n\n## Ship\nid:: ship\n{lines}")
    return load_plan(tmp_path, "P/a.md")


def unrun(plan):
    return [c for c in analyse(plan).checks if c["code"] == "prose-accept"]


def test_prose_accept_line_is_flagged_in_plain_words(tmp_path):
    got = unrun(plan_with(tmp_path, ["run: true", "the ship feels right", "you: steer it", "screen: no-bars", "file: a exists"]))
    assert len(got) == 1 and got[0]["node"] == "ship" and got[0]["severity"] == "warn"
    assert got[0]["msg"] == ("'the ship feels right' is only a note: no test or script can check it. "
                             "Turn it into a run: or screen: line, or start it with you: if you will check it yourself.")


def test_lifted_legacy_command_lines_are_not_flagged(tmp_path):
    assert unrun(plan_with(tmp_path, ["`npm test` passes"])) == []


def test_legacy_manual_plans_are_not_flagged(tmp_path):
    assert unrun(plan_with(tmp_path, ["the ship feels right"], meta="legacy_manual: true\n")) == []


def test_several_prose_lines_make_one_finding_per_task_without_jargon(tmp_path):
    got = unrun(plan_with(tmp_path, ["feels right", "feels right", "runs fast", "looks good", "is calm", "reads well"]))
    assert len(got) == 1
    assert got[0]["msg"].startswith("5 of its done-when lines are only notes") and "and 2 more" in got[0]["msg"]
    assert "run:/screen:" not in got[0]["msg"] and "machine" not in got[0]["msg"]
