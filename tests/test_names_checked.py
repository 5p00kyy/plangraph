"""unknown-name: a `who::` or `owner::` name that means nothing here is a warning, once per name.

`who::` must be one of model.WHOS. `owner::` must be you/me/owner, a Hermes profile this install
has, or a role from Settings > Roles. Anything else parses but changes nothing: the task is still
ready and sent to this machine's builder. The check is a warning, not a refusal, and the same
name on many open tasks gives one warning with a count.
"""
import pytest

from plangraph import registry, settings
from plangraph.analysis import analyse, send_problems
from plangraph.model import load_plan


@pytest.fixture(autouse=True)
def hermes_home(tmp_path, monkeypatch):
    """An empty Hermes home, so only the profiles and roles a test creates are known."""
    root = tmp_path / "hermes"
    (root / "profiles").mkdir(parents=True)
    monkeypatch.setattr(registry, "HERMES", root)
    return root


def make_plan(tmp_path, body, meta=""):
    v = tmp_path / "vault"
    v.mkdir(exist_ok=True)
    (v / "Plan.md").write_text(f"---\ntype: plan\n{meta}---\n# Plan\n\n{body}")
    return load_plan(v, "Plan.md")


def task(nid, **fields):
    lines = [f"## {nid.title()}", f"id:: {nid}"]
    lines += [f"{k}:: {v}" for k, v in fields.items()]
    lines += ["", "Do it.", ""]
    return "\n".join(lines)


def hits(plan):
    return [c for c in analyse(plan).checks if c["code"] == "unknown-name"]


def row(name, profile="builder"):
    return {"name": name, "purpose": f"Does the {name} work.",
            "carrier": {"kind": "hermes", "profile": profile}}


OWNER_MSG = ("`owner:: bo` doesn't keep plangraph from sending this. Use `who:: you` to hold it, "
             "or share the plan and let bo take it.")


def test_unknown_owner_name_warns_with_the_advice(tmp_path):
    got = hits(make_plan(tmp_path, task("t", owner="bo", accept="run: true")))
    assert len(got) == 1
    assert got[0]["node"] == "t" and got[0]["severity"] == "warn"
    assert got[0]["msg"] == OWNER_MSG


def test_unknown_who_name_warns_with_the_advice(tmp_path):
    got = hits(make_plan(tmp_path, task("t", who="bo", accept="run: true")))
    assert len(got) == 1
    assert got[0]["node"] == "t" and got[0]["severity"] == "warn"
    assert "`who:: bo`" in got[0]["msg"]
    assert "isn't one of you, agent, researcher or builder" in got[0]["msg"]
    assert "Use `who:: you` to hold it, or share the plan and let bo take it." in got[0]["msg"]


@pytest.mark.parametrize("value", ["you", "agent", "researcher", "builder", "Builder"])
def test_known_who_words_are_quiet(tmp_path, value):
    assert hits(make_plan(tmp_path, task("t", who=value))) == []


@pytest.mark.parametrize("value", ["you", "me", "owner", "YOU"])
def test_owner_self_values_are_quiet(tmp_path, value):
    assert hits(make_plan(tmp_path, task("t", owner=value))) == []


def test_owner_named_a_hermes_profile_is_quiet(tmp_path, hermes_home):
    p = hermes_home / "profiles" / "bo"
    p.mkdir()
    (p / "config.yaml").write_text("model: {}\n")
    assert hits(make_plan(tmp_path, task("t", owner="bo"))) == []
    assert hits(make_plan(tmp_path, task("t", owner="ghost"))) != []


def test_owner_named_a_role_is_quiet(tmp_path):
    settings.save_roles([row("builder"), row("designer", profile="plangraph-designer")])
    assert hits(make_plan(tmp_path, task("t", owner="designer"))) == []
    got = hits(make_plan(tmp_path, task("t", owner="ghost")))
    assert len(got) == 1 and "`owner:: ghost`" in got[0]["msg"]


def test_two_names_get_one_warning_each(tmp_path):
    body = task("a", owner="bo") + task("b", owner="ada") + task("c", owner="bo")
    got = hits(make_plan(tmp_path, body))
    assert [c["node"] for c in got] == ["a", "b"]
    assert "`owner:: bo`" in got[0]["msg"] and "on 2 tasks" not in got[0]["msg"]
    assert "`owner:: ada`" in got[1]["msg"]


def test_who_and_owner_with_the_same_name_are_two_warnings(tmp_path):
    got = hits(make_plan(tmp_path, task("t", who="bo", owner="bo")))
    assert len(got) == 2
    assert {c["node"] for c in got} == {"t"}


@pytest.mark.parametrize("field", ["owner", "who"])
def test_same_name_on_200_tasks_gives_one_warning_with_a_count(tmp_path, field):
    body = "\n".join(task(f"t{i}", **{field: "bo"}) for i in range(200))
    got = hits(make_plan(tmp_path, body))
    assert len(got) == 1
    assert got[0]["node"] == "t0"
    assert "200 tasks" in got[0]["msg"]
    assert ("`owner:: bo`" if field == "owner" else "`who:: bo`") in got[0]["msg"]


def test_finished_tasks_are_not_judged(tmp_path):
    body = (task("done", owner="bo", status="done")
            + task("dropped", who="bo", status="dropped")
            + "## Closed\nstatus:: done\n\n### Inside\nid:: inside\nowner:: bo\n\nDo it.\n")
    assert hits(make_plan(tmp_path, body)) == []


def test_it_is_a_warning_not_a_refusal(tmp_path):
    plan = make_plan(tmp_path, task("t", owner="bo", accept="run: true"))
    an = analyse(plan)
    got = [c for c in an.checks if c["code"] == "unknown-name"]
    assert got and got[0]["severity"] == "warn"
    assert "t" in an.ready
    assert send_problems(plan, "t") == []


def test_a_broken_settings_or_hermes_home_does_not_take_the_check_down(tmp_path, monkeypatch):
    def boom(*a, **k):
        raise ValueError("row 2: bad")
    monkeypatch.setattr(settings, "all_roles", boom)
    monkeypatch.setattr(registry, "profile_names", boom)
    got = hits(make_plan(tmp_path, task("t", owner="bo")))
    assert len(got) == 1 and "`owner:: bo`" in got[0]["msg"]
