"""Typed acceptance parsing: plangraph.verify.parse_accept / lift_suggestions."""
from pathlib import Path

from plangraph.model import load_plan
from plangraph.verify import CRITERION_KINDS, Criterion, lift_suggestions, parse_accept

FIX = Path(__file__).parent / "fixtures" / "vault"


def _one(line: str) -> Criterion:
    got = parse_accept([line])
    assert len(got) == 1
    return got[0]


def test_run_criterion():
    c = _one("run: node --test tests/ship.test.js")
    assert c.kind == "run" and c.cmd == "node --test tests/ship.test.js"
    assert c.target is None and c.lifted is False
    assert c.source_line == "run: node --test tests/ship.test.js"


def test_test_criterion():
    c = _one("test: tests/test_retro.py::test_calibration")
    assert c.kind == "test" and c.target == "tests/test_retro.py::test_calibration"
    assert c.cmd == "python -m pytest tests/test_retro.py::test_calibration"


def test_test_criterion_strips_redundant_pytest_prefix():
    c = _one("test: pytest tests/test_x.py")
    assert c.kind == "test" and c.target == "tests/test_x.py"
    assert c.cmd == "python -m pytest tests/test_x.py"


def test_file_criterion_with_and_without_exists():
    c = _one("file: web/dist/index.html exists")
    assert c.kind == "file" and c.target == "web/dist/index.html" and c.cmd is None
    c2 = _one("file: README.md")
    assert c2.kind == "file" and c2.target == "README.md"


def test_prose_is_manual():
    c = _one("ship moves at 240 units/s and never leaves the play area")
    assert c.kind == "manual" and c.cmd is None and c.target is None
    assert c.source_line == "ship moves at 240 units/s and never leaves the play area"


def test_you_line_is_its_own_kind():
    c = _one("you: restart works after a game over")
    assert (c.kind, c.cmd, c.target) == ("you", None, "restart works after a game over")
    assert _one("YOU:  try it on a phone").kind == "you" and _one("you:").kind == "manual"


def test_whitespace_and_case():
    c = _one("  RUN:   make test  ")
    assert c.kind == "run" and c.cmd == "make test"
    c = _one("Test: tests/test_a.py")
    assert c.kind == "test" and c.target == "tests/test_a.py"
    c = _one("FILE: src/app.py Exists")
    assert c.kind == "file" and c.target == "src/app.py"


def test_tolerates_full_accept_prefix():
    c = _one("accept:: run: npm test")
    assert c.kind == "run" and c.cmd == "npm test"


def test_empty_lines_skipped():
    assert parse_accept(["", "   "]) == []
    assert parse_accept([]) == []


def test_legacy_obvious_command_lifted_to_run():
    c = _one("node --test tests/ship.test.js passes")
    assert c.kind == "run" and c.cmd == "node --test tests/ship.test.js" and c.lifted is True
    c = _one("cargo test passes.")
    assert c.kind == "run" and c.cmd == "cargo test" and c.lifted is True
    c = _one("./scripts/check.sh pass")
    assert c.kind == "run" and c.cmd == "./scripts/check.sh" and c.lifted is True


def test_legacy_backticked_command_lifted_to_run():
    c = _one("`npm test` passes")
    assert c.kind == "run" and c.cmd == "npm test" and c.lifted is True
    c = _one("the `pytest -q tests/test_api.py` suite passes")
    assert c.kind == "run" and c.cmd == "pytest -q tests/test_api.py" and c.lifted is True


def test_vague_pass_lines_stay_manual():
    for line in ("23 tests pass", "model tests pass", "ship tests pass",
                 "all tests pass", "the design passes review"):
        assert _one(line).kind == "manual", line


def test_typed_keyword_with_empty_value_falls_back_manual():
    assert _one("run:").kind == "manual"
    assert _one("file:").kind == "manual"


def test_every_kind_value_is_valid():
    cs = parse_accept(["run: x", "test: a::b", "file: f exists", "plain prose"])
    assert [c.kind for c in cs] == ["run", "test", "file", "manual"]
    assert all(c.kind in CRITERION_KINDS for c in cs)


def test_source_line_preserved_verbatim_for_legacy():
    line = "node --test tests/ship.test.js passes"
    c = _one(line)
    assert c.source_line == line and c.cmd != line


def test_lift_suggestions_only_for_liftable_prose():
    lines = ["node --test tests/ship.test.js passes", "`npm test` passes",
             "run: make lint", "23 tests pass", "design agreed"]
    got = lift_suggestions(lines)
    assert got == [
        {"line": "node --test tests/ship.test.js passes",
         "suggested": "run: node --test tests/ship.test.js", "kind": "run"},
        {"line": "`npm test` passes", "suggested": "run: npm test", "kind": "run"},
    ]


def test_lift_suggestion_round_trips():
    original = "node --test tests/ship.test.js passes"
    sug = lift_suggestions([original])[0]["suggested"]
    before, after = _one(original), _one(sug)
    assert before.kind == after.kind == "run" and before.cmd == after.cmd == "node --test tests/ship.test.js"
    assert after.lifted is False  # the rewrite is already typed


def test_real_fixture_plan_lines_parse():
    """Every accept:: line in the demo plan must parse without breaking."""
    plan = load_plan(FIX, "Projects/Demo/Plan.md")
    seen = []
    for n in plan.walk():
        crits = parse_accept(n.fl("accept"))
        assert len(crits) == len([a for a in n.fl("accept") if a.strip()])
        seen.extend(crits)
    assert [c.source_line for c in seen] == ["design agreed", "endpoints return 200",
                                             "model tests pass", "live"]
    assert all(c.kind == "manual" for c in seen)  # demo plan is pure prose
