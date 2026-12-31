"""A `set` (or `add`) field value is one line: a newline or carriage return in a
key, a scalar value or a list item would write stray `key::` lines that
`load_plan` then reads back as fields nobody set."""
import pytest

from plangraph import ops
from plangraph.model import load_plan

P = "P/a.md"
PLAN = """---
type: plan
---

# A

## Task a
id:: a
status:: idea

Note.
"""


def _vault(tmp_path):
    f = tmp_path / P
    f.parent.mkdir(parents=True)
    f.write_text(PLAN)
    return tmp_path


def _refused(tmp_path, op_list):
    v = _vault(tmp_path)
    with pytest.raises(ops.OpError, match="newlines or carriage returns"):
        ops.apply_ops(v, P, op_list, dry_run=False)
    assert (v / P).read_text() == PLAN          # nothing was written
    return v


def test_scalar_value_with_newline_is_refused(tmp_path):
    _refused(tmp_path, [{"op": "set", "node": "a", "field": "status",
                         "value": "next\nneeds:: b\nstatus:: done"}])


def test_scalar_value_with_carriage_return_is_refused(tmp_path):
    _refused(tmp_path, [{"op": "set", "node": "a", "field": "status",
                         "value": "next\rneeds:: b"}])


def test_field_key_with_newline_is_refused(tmp_path):
    _refused(tmp_path, [{"op": "set", "node": "a", "field": "status\nneeds",
                         "value": "x"}])


def test_field_key_with_carriage_return_is_refused(tmp_path):
    _refused(tmp_path, [{"op": "set", "node": "a", "field": "status\rneeds",
                         "value": "x"}])


def test_list_item_with_newline_is_refused(tmp_path):
    # `accept` is a repeatable line field: one item is one line
    _refused(tmp_path, [{"op": "set", "node": "a", "field": "accept",
                         "value": ["ok", "evil\nneeds:: b"]}])


def test_joined_list_item_with_newline_is_refused(tmp_path):
    # `needs` joins its list on one line, so an item break still splits it
    _refused(tmp_path, [{"op": "set", "node": "a", "field": "needs",
                         "value": ["b\nstatus:: done"]}])


def test_add_fields_with_newline_value_is_refused(tmp_path):
    _refused(tmp_path, [{"op": "add", "parent": "a", "title": "Child",
                         "fields": {"status": "next\nneeds:: b"}}])


def test_prepared_and_you_do_still_split_on_line_breaks(tmp_path):
    v = _vault(tmp_path)
    ops.apply_ops(v, P, [
        {"op": "set", "node": "a", "field": "prepared", "value": "one\ntwo"},
        {"op": "set", "node": "a", "field": "you_do", "value": "1. first\r\n2. second"},
    ], dry_run=False)
    fields = load_plan(v, P).nodes["a"].fields
    assert fields["prepared"] == ["one", "two"]
    assert fields["you_do"] == ["1. first", "2. second"]


def test_normal_values_still_write(tmp_path):
    v = _vault(tmp_path)
    ops.apply_ops(v, P, [
        {"op": "set", "node": "a", "field": "status", "value": "next"},
        {"op": "set", "node": "a", "field": "needs", "value": ["b", "c"]},
        {"op": "set", "node": "a", "field": "accept", "value": ["run: true", "looks right"]},
    ], dry_run=False)
    fields = load_plan(v, P).nodes["a"].fields
    assert fields["status"] == ["next"]
    assert fields["needs"] == ["b", "c"]
    assert fields["accept"] == ["run: true", "looks right"]
