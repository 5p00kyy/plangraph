"""The README dispatch cheatsheet must match cli.py: both flags are required.

`--board` has no dispatch default. New plans copy the `plans.board`
setting (default `default` unless changed) into their board line;
dispatch does not read the setting, only `--board`.
"""
from pathlib import Path

ROOT = Path(__file__).parent.parent


def _dispatch_row():
    for line in (ROOT / "README.md").read_text(encoding="utf-8").splitlines():
        if line.startswith("| `plangraph dispatch "):
            return line
    raise AssertionError("no dispatch row in the README cheatsheet")


def test_dispatch_row_says_both_flags_are_required():
    row = _dispatch_row()
    assert "The default board is" not in row
    assert "Both `--board` and `--assignee` are required" in row


def test_dispatch_row_attributes_the_default_to_plans_board_not_dispatch():
    row = _dispatch_row()
    assert "`plans.board`" in row
    assert "dispatch does not read" in row
    assert "New plans copy" in row
    assert "The factory uses" not in row
    assert "into their board line" in row


def test_cli_still_makes_board_and_assignee_required():
    cli = (ROOT / "plangraph" / "cli.py").read_text(encoding="utf-8")
    dispatch = cli.split('sub.add_parser("dispatch")')[1].split('sub.add_parser("see"')[0]
    assert 's.add_argument("--board", required=True' in dispatch
    assert 's.add_argument("--assignee", required=True' in dispatch
    assert "dispatch has no default board" in dispatch
    assert "does not read the plans.board setting" in dispatch
