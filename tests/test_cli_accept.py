"""plangraph accept <plan> <node>: the owner accepts finished work from the command line, on the
same service path as the web's Accept button (POST /api/accept, same journal owner.action)."""
import json
import re
import sys

import pytest


def _purge_foreign_site_packages() -> None:
    # The gate's accept line can run under a PYTHONPATH that leaks another
    # Python version's site-packages (shared terminal env between agent and
    # worker). Foreign-version packages (e.g. a 3.14-native pydantic_core)
    # then shadow the venv's on sys.path and `from plangraph import cli` dies
    # with an ABI ImportError — a false regression on every such gate run.
    # Purge entries whose site-packages belong to a different interpreter.
    own = f"python{sys.version_info[0]}.{sys.version_info[1]}"
    for entry in list(sys.path):
        if "site-packages" not in entry:
            continue
        m = re.search(r"python\d+\.\d+", entry)
        if m and m.group(0) != own:
            sys.path.remove(entry)


_purge_foreign_site_packages()

from plangraph import cli, journal, ops, service  # noqa: E402

PLAN = "p.md"


@pytest.fixture()
def env(tmp_path, monkeypatch):
    monkeypatch.setattr(service, "VAULT", tmp_path)
    monkeypatch.setenv("PLANGRAPH_JOURNAL_DIR", str(tmp_path / "journal"))
    journal.last_error = None
    (tmp_path / PLAN).write_text("---\ntype: plan\n---\n# P\n\n## One\nid:: one\n")
    return tmp_path


def run(capsys, *argv):
    code = cli.main(list(argv))
    cap = capsys.readouterr()
    assert "Traceback" not in cap.out + cap.err
    return code, cap.out.strip()


def test_accept_marks_the_node_done_and_journals_the_owner_action(env, capsys):
    code, out = run(capsys, "accept", PLAN, "one")
    assert code == 0
    assert out.startswith("accepted one: status done (revision ")
    assert "status:: done" in (env / PLAN).read_text()
    own = journal.read_entries(PLAN, kinds=["owner.action"])
    assert len(own) == 1
    assert (own[0]["action"], own[0]["actor"], own[0]["node"]) == ("accept", "cli", "one")


def test_accept_json_is_the_same_service_result_as_the_web_endpoint(env, capsys):
    code, out = run(capsys, "accept", PLAN, "one", "--json")
    assert code == 0
    d = json.loads(out)
    assert d["written"] == [PLAN]
    assert d["commit"] is None
    assert d["revision"]


def test_accepting_a_group_is_refused_and_writes_nothing(env, capsys):
    (env / PLAN).write_text("---\ntype: plan\n---\n# P\n\n## One\nid:: one\n\n### Two\nid:: two\n")
    code, out = run(capsys, "accept", PLAN, "one")
    assert code == 1 and out == "ERROR: Accept works on a single task, not a group"
    assert "status:: done" not in (env / PLAN).read_text()
    assert journal.read_entries(PLAN, kinds=["owner.action"]) == []


def test_accepting_an_unknown_node_prints_one_error_line(env, capsys):
    code, out = run(capsys, "accept", PLAN, "nope")
    assert code == 1 and out == "ERROR: nope"
    assert "status:: done" not in (env / PLAN).read_text()


def test_accept_with_a_changed_file_prints_conflict_and_exits_1(env, capsys, monkeypatch):
    def boom(*a, **k):
        raise ops.Conflict("p.md changed on disk")
    monkeypatch.setattr(service, "apply", boom)
    code, out = run(capsys, "accept", PLAN, "one")
    assert code == 1 and out == "CONFLICT: p.md changed on disk"


def test_accept_through_a_sub_plan_file_uses_the_parent_plan(env, monkeypatch):
    # a sub-plan file has no frontmatter of its own: accepting through it must load the parent plan, whose
    # repo:/commit_on_accept: decide the landing
    (env / "parent.md").write_text("---\ntype: plan\ncommit_on_accept: true\n---\n# Parent\n\n"
                                   "## Office\nid:: office\nplan:: [[sub]]\n")
    (env / "sub.md").write_text("# Office: sub-plan\n\n## Two\nid:: two\n")
    seen = []
    monkeypatch.setattr(service, "commit_owned", lambda rel, nid: seen.append(rel) or None)
    monkeypatch.setattr(service, "unmerged_branch", lambda rel, nid: None)
    service.accept("sub.md", "two", actor="test")
    assert seen == ["parent.md"]


def test_owning_plan_keeps_a_real_plan(env):
    assert service._owning_plan(PLAN, "one") == PLAN
