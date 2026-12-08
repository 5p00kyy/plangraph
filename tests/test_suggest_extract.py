"""extract_ops tolerates what real planner models wrap around the JSON list."""
import json

from plangraph.suggest import extract_ops

OPS = [{"op": "add_node", "id": "a", "title": "A"}, {"op": "set", "id": "a", "field": "status", "value": "ready"}]
J = json.dumps(OPS)


def test_bare_list():
    assert extract_ops(J) == (OPS, "")


def test_think_tags_even_with_brackets_inside():
    t = '<think>maybe [{"op": "wrong"}] is it? let me see [1,2]</think>\n' + J
    assert extract_ops(t) == (OPS, "")


def test_unpaired_closing_think_tag():
    assert extract_ops('reasoning [{"op":"x"}] ...\n</think>\n' + J) == (OPS, "")


def test_last_fenced_json_block_wins():
    t = 'First try:\n```json\n[{"op":"old"}]\n```\nBetter:\n```json\n' + J + '\n```\nDone.'
    assert extract_ops(t) == (OPS, "")


def test_plain_fence_and_prose_around():
    assert extract_ops("Here you go:\n```\n" + J + "\n```\nHope that helps [really].") == (OPS, "")


def test_prose_before_and_after_no_fence():
    assert extract_ops("Sure! The ops are " + J + " — let me know.") == (OPS, "")


def test_last_top_level_list_wins_over_earlier_draft():
    t = 'Earlier: [{"op":"old"}]\nFinal: ' + J
    assert extract_ops(t) == (OPS, "")


def test_nested_arrays_do_not_split_the_list():
    ops = [{"op": "add_node", "id": "a", "needs": ["x", ["y"]], "tags": [[1], [2]]}, {"op": "set", "id": "a", "v": [{"k": 1}]}]
    assert extract_ops("note [1]\n" + json.dumps(ops) + "\nbye [2]") == (ops, "")


def test_ops_wrapped_in_an_object():
    assert extract_ops(json.dumps({"ops": OPS})) == (OPS, "")


def test_empty_list_is_an_empty_draft_even_after_think_and_fence():
    assert extract_ops("<think>nothing to do</think>\n[]") == ([], "")
    assert extract_ops("```json\n[]\n```") == ([], "")


def test_failure_quotes_the_start_of_the_answer():
    ops, err = extract_ops("I think you should add a node called A and then link it. " * 20)
    assert ops is None and "begins: 'I think you should add a node" in err
    assert len(err) < 400
    ops, err = extract_ops('[{"title": "no op field"}]')
    assert ops is None and "begins:" in err and "no op field" in err
