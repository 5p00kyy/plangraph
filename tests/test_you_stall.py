"""A your-check never stalls the factory silently: an auto plan with nothing runnable and an owner check in the
way raises one needs-you item that names it ("Nothing can start until you check Sign-in screens")."""
import pytest

from plangraph import factory, needs, service
from test_factory import Env


@pytest.fixture()
def env(tmp_path, monkeypatch):
    return Env(tmp_path, monkeypatch)


def plan(env, body, autonomy="auto"):
    (env.vault / env.plan).write_text(
        f"---\ntype: plan\ntitle: Game\nrepo: {env.repo}\nworkspace: dir:{env.repo}\nboard: game\nassignee: builder\n"
        f"autonomy: {autonomy}\n---\n# Game\n\n{body}")


SIGNIN_REVIEW = ("## Sign-in screens\nid:: signin\nstatus:: review\naccept:: you: the sign-in screens look right\n\n")
DASH = "## Dashboard\nid:: dash\nneeds:: signin\nstatus:: next\naccept:: run: true\n\n"


def stalls(env=None):
    return [i for i in needs.needs() if i["kind"] == "stalled"]


def test_review_waiting_on_a_you_line_stalls_loudly(env):
    plan(env, SIGNIN_REVIEW + DASH)
    s = stalls()
    assert len(s) == 1
    assert s[0]["reason"] == "Nothing can start until you check Sign-in screens"
    assert s[0]["plan"] == env.plan and s[0]["node"] == "signin" and s[0]["title"] == "Sign-in screens"
    assert s[0]["url"] == f"#/plan/{env.plan}/signin"
    assert set(s[0]) == {"kind", "plan", "plan_title", "node", "title", "reason", "since", "url"}
    assert isinstance(s[0]["since"], float) and s[0]["since"] > 0


def test_a_gate_you_own_stalls(env):
    plan(env, "## Try the build\nid:: try\nkind:: gate\nstatus:: next\naccept:: you: it feels right\n\n"
              "## Dashboard\nid:: dash\nneeds:: try\nstatus:: next\naccept:: run: true\n\n")
    s = stalls()
    assert [i["reason"] for i in s] == ["Nothing can start until you check Try the build"]


def test_a_decision_you_own_stalls_in_answer_words(env):
    plan(env, "## Pick a name\nid:: name\nkind:: decision\nowner:: you\nstatus:: next\n\n"
              "## Dashboard\nid:: dash\nneeds:: name\nstatus:: next\naccept:: run: true\n\n")
    assert [i["reason"] for i in stalls()] == ["Nothing can start until you answer Pick a name"]


def test_names_are_listed_up_to_three_then_and_n_more(env):
    gates = "".join(f"## Gate {c}\nid:: g{c}\nkind:: gate\nstatus:: next\naccept:: you: ok\n\n" for c in "ABCDE")
    plan(env, gates + "## Dashboard\nid:: dash\nneeds:: gA, gB, gC, gD, gE\nstatus:: next\naccept:: run: true\n\n")
    s = stalls()
    assert len(s) == 1                              # one item for the plan, however many checks block it
    assert s[0]["reason"] == "Nothing can start until you check Gate A, Gate B, Gate C and 2 more"
    two = "".join(f"## Gate {c}\nid:: g{c}\nkind:: gate\nstatus:: next\naccept:: you: ok\n\n" for c in "AB")
    plan(env, two + "## Dashboard\nid:: dash\nneeds:: gA, gB\nstatus:: next\naccept:: run: true\n\n")
    assert stalls()[0]["reason"] == "Nothing can start until you check Gate A and Gate B"


def test_not_raised_while_something_is_ready(env):
    plan(env, SIGNIN_REVIEW + DASH + "## Docs\nid:: docs\nstatus:: next\naccept:: run: true\n\n")
    assert stalls() == []


def test_not_raised_while_something_is_running(env):
    plan(env, SIGNIN_REVIEW + DASH + "## Docs\nid:: docs\nstatus:: active\naccept:: run: true\n")
    assert stalls() == []


def test_not_raised_while_a_card_is_running(env):
    plan(env, SIGNIN_REVIEW + DASH + "## Docs\nid:: docs\nstatus:: next\ncard:: t_run1\naccept:: run: true\n")
    env.cards["t_run1"] = {"status": "running"}
    assert stalls() == []


def test_not_raised_while_the_factory_holds_a_review(env):
    # a task in review that the factory is still checking is the factory's, not the owner's
    plan(env, "## Docs\nid:: docs\nstatus:: review\ncard:: t_rev1\naccept:: run: true\n\n"
              "## Sign-in screens\nid:: signin\nkind:: gate\nstatus:: next\naccept:: you: ok\n\n" + DASH)
    env.cards["t_rev1"] = {"status": "running"}
    assert stalls() == []


def test_not_raised_when_paused_or_not_auto(env):
    plan(env, SIGNIN_REVIEW + DASH)
    assert len(stalls()) == 1
    factory.set_paused(env.plan, True)
    assert stalls() == []
    factory.set_paused(env.plan, False)
    assert len(stalls()) == 1
    for mode in ("off", "shadow"):
        plan(env, SIGNIN_REVIEW + DASH, autonomy=mode)
        assert stalls() == []


def test_not_raised_when_there_is_nothing_waiting_behind_the_check(env):
    plan(env, SIGNIN_REVIEW)                        # the check is all that is left: no work is held up by it
    assert stalls() == []


def test_not_raised_when_the_check_is_someone_elses(env):
    plan(env, "## Sign-in screens\nid:: signin\nkind:: gate\nowner:: sam\nstatus:: next\naccept:: you: ok\n\n" + DASH)
    assert stalls() == []


def test_not_raised_when_the_wait_is_not_an_owner_check(env):
    # Dashboard waits on a plain task that is itself stuck behind an unrelated, unfinished task: nobody for you to check
    plan(env, "## Base\nid:: base\nstatus:: blocked\naccept:: run: true\n\n"
              "## Dashboard\nid:: dash\nneeds:: base\nstatus:: next\naccept:: run: true\n\n"
              "## Other gate\nid:: og\nkind:: gate\nstatus:: next\naccept:: you: ok\n")
    assert stalls() == []


def test_finished_check_clears_the_item(env):
    plan(env, SIGNIN_REVIEW + DASH)
    assert len(stalls()) == 1
    plan(env, SIGNIN_REVIEW.replace("status:: review", "status:: done") + DASH)
    assert stalls() == []


def test_the_stall_item_comes_through_the_needs_api(env):
    from fastapi.testclient import TestClient
    from plangraph import api
    plan(env, SIGNIN_REVIEW + DASH)
    items = TestClient(api.app, client=("127.0.0.1", 50000)).get("/api/needs").json()
    assert [i["reason"] for i in items if i["kind"] == "stalled"] == ["Nothing can start until you check Sign-in screens"]
