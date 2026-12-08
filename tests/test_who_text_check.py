"""who-text-mismatch: the task's own words say the owner acts, but who is the owner's agent or a researcher."""
from plangraph.analysis import analyse
from plangraph.model import load_plan

MSG = "The task text says you do this, but it is set for your agent: change who, or reword the task."


def checks(tmp_path, body, meta=""):
    (tmp_path / "P").mkdir(exist_ok=True)
    (tmp_path / "P" / "a.md").write_text(f"---\ntype: plan\n{meta}---\n# A\n\n## Task\nid:: t\n{body}\n")
    return [c for c in analyse(load_plan(tmp_path, "P/a.md")).checks if c["code"] == "who-text-mismatch"]


def test_agent_task_that_says_done_by_you_is_flagged(tmp_path):
    got = checks(tmp_path, "who:: agent\nkind:: research\n\nOne sitting, done by you on Tue 17 or Wed 18. Grep the configs.")
    assert len(got) == 1 and got[0]["node"] == "t" and got[0]["severity"] == "warn" and got[0]["msg"] == MSG


def test_researcher_task_that_says_contact_is_flagged(tmp_path):
    got = checks(tmp_path, "kind:: research\n\nYou on Tue 17. Contact Acme Telecom (support or account page).")
    assert len(got) == 1   # research with no who:: is a researcher


def test_accept_line_that_says_you_call_is_flagged(tmp_path):
    assert len(checks(tmp_path, "who:: researcher\naccept:: you call the bank and get the code")) == 1


def test_who_you_is_never_flagged(tmp_path):
    assert checks(tmp_path, "who:: you\nkind:: research\n\nYou call Acme Telecom on Tuesday.") == []
    assert checks(tmp_path, "kind:: research\nowner:: you\n\nContact Acme Telecom by you.") == []


def test_builder_is_not_flagged_and_neither_is_plain_prose(tmp_path):
    assert checks(tmp_path, "who:: builder\ncode:: a.py\n\nContact Acme Telecom by you.", meta="repo: /tmp\n") == []
    assert checks(tmp_path, "who:: agent\n\nTo call the API, read the notes so you can decide. A function call returns.") == []


def test_typed_check_lines_are_not_instructions(tmp_path):
    assert checks(tmp_path, "who:: agent\naccept:: you: call the bank\naccept:: run: true") == []
