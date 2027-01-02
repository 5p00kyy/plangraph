"""A bad `type::` is not flagged by `plangraph check`.

No check in analysis.py reads `type::`; only dispatch's `branch_type` does, and
a typo there falls back to the guess silently. The docs and the docstring
said `check` was where a wrong one belongs. They now say `check` does not
flag it, and the branch name is where a mistake shows. The fallback itself
is unchanged: a typo plan still passes `check` and gets the guessed branch.
"""
from pathlib import Path

from plangraph import cli, dispatch, journal, service
from plangraph.model import load_plan

ROOT = Path(__file__).parent.parent

TYPO = ("---\ntype: plan\n---\n# Typo\n\n## Landing lock\nid:: landing-lock\n"
        "type:: featue\ncode:: src/app.py\naccept:: run: true\n")


def _t(rel):
    return (ROOT / rel).read_text(encoding="utf-8")


def test_plan_format_says_check_does_not_flag_a_bad_type():
    t = _t("docs/plan-format.md")
    assert "`plangraph check` does not flag a bad `type::`" in t
    assert "branch name is where a mistake shows" in t
    assert "plangraph check` is where a wrong one belongs" not in t


def test_branch_type_docstring_says_check_does_not_flag_a_bad_type():
    t = " ".join(_t("plangraph/dispatch.py").split())  # docstring wraps lines
    assert "`plangraph check` does not flag a bad `type::`" in t
    assert "branch name is where a mistake shows" in t
    assert "is where it belongs" not in t


def test_a_typo_type_still_passes_check_and_uses_the_guess(tmp_path, monkeypatch, capsys):
    vault = tmp_path / "vault"
    vault.mkdir()
    (vault / "Typo.md").write_text(TYPO)
    monkeypatch.setattr(service, "VAULT", vault)
    monkeypatch.setenv("PLANGRAPH_JOURNAL_DIR", str(tmp_path / "journal"))
    journal.last_error = None
    assert cli.main(["check", "Typo.md"]) == 0
    assert capsys.readouterr().out.strip() == "Clean."
    node = load_plan(vault, "Typo.md").nodes["landing-lock"]
    assert dispatch.branch_type(node) == "feat"
    assert dispatch.branch_for(node) == "feat/landing-lock"
