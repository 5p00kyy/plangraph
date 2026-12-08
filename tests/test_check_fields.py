"""df-checks: why:: / prepared:: / you_do:: reach the web sheet, and a multi-line `set` stays inside its own field."""
from plangraph import ops
from plangraph.model import load_plan

P = "Projects/Chk/Plan.md"
PLAN = """---
type: plan
---
# Chk plan

## Check it
id:: check-it
kind:: gate
owner:: you
accept:: you: look at it

Own note line.
"""


def _vault(tmp_path):
    f = tmp_path / P
    f.parent.mkdir(parents=True)
    f.write_text(PLAN)
    return tmp_path


def test_multiline_set_becomes_one_line_each_and_reads_back(tmp_path):
    v = _vault(tmp_path)
    ops.apply_ops(v, P, [
        {"op": "set", "node": "check-it", "field": "why", "value": "So the plan is honest."},
        {"op": "set", "node": "check-it", "field": "prepared", "value": "Ran the tests, 12 pass, no commas, here\nSecond line, with a comma"},
        {"op": "set", "node": "check-it", "field": "you_do", "value": ["1. Open it (2 min)", "2. Say yes or no"]},
    ], dry_run=False)
    text = (v / P).read_text()
    assert "prepared:: Ran the tests, 12 pass, no commas, here\nprepared:: Second line, with a comma" in text
    assert text.index("Own note line.") > text.index("you_do:: 2. Say yes or no")   # nothing leaked into the note
    n = load_plan(v, P).nodes["check-it"]
    assert n.fields["why"] == ["So the plan is honest."]
    assert n.fields["prepared"] == ["Ran the tests, 12 pass, no commas, here", "Second line, with a comma"]
    assert n.fields["you_do"] == ["1. Open it (2 min)", "2. Say yes or no"]
    assert n.desc == "Own note line."


def test_service_passes_the_fields_to_the_sheet(tmp_path, monkeypatch):
    v = _vault(tmp_path)
    ops.apply_ops(v, P, [{"op": "set", "node": "check-it", "field": "prepared", "value": "a\nb"},
                         {"op": "set", "node": "check-it", "field": "why", "value": "w"}], dry_run=False)
    monkeypatch.setenv("PLANGRAPH_JOURNAL_DIR", str(tmp_path / "journal"))
    from plangraph import service
    monkeypatch.setattr(service, "VAULT", v)
    view = service.view(P, overlays=False)
    node = next(x for x in view["nodes"] if x["id"] == "check-it")
    assert node["fields"]["prepared"] == ["a", "b"] and node["fields"]["why"] == ["w"]
