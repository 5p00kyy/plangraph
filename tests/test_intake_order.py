from plangraph.intake import order_shared_files


def add(id, code, needs=""):
    return {"op": "add", "parent": "root", "title": id.title(), "fields": {"id": id, "code": code, "needs": needs}}


def test_tasks_sharing_a_file_are_built_in_document_order():
    ops, added = order_shared_files([add("shell", "index.html, styles.css"), add("form", "index.html, form.js"),
                                     add("hours", "styles.css"), add("copy", "copy.md")])
    n = {o["fields"]["id"]: o["fields"]["needs"] for o in ops}
    assert n["form"] == "shell" and n["hours"] == "shell" and n["copy"] == ""
    assert ("form", "shell") in added


def test_an_existing_order_is_kept_and_no_cycle_is_made():
    ops, added = order_shared_files([add("a", "x.js", needs="b"), add("b", "x.js")])
    assert added == [] and ops[1]["fields"]["needs"] == ""


def test_a_transitive_order_counts():
    ops, added = order_shared_files([add("a", "x.js"), add("b", "y.js", needs="a"), add("c", "x.js", needs="b")])
    assert added == []


def test_a_need_on_its_own_section_is_dropped():
    sec = {"op": "add", "parent": "root", "title": "S", "fields": {"id": "sec"}}
    t = {"op": "add", "parent": "sec", "title": "T", "fields": {"id": "t", "code": "a.js", "needs": ["sec"]}}
    ops, _ = order_shared_files([sec, t])
    assert ops[1]["fields"]["needs"] == ""
