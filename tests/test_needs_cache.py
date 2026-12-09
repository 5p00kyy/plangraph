"""needs(): the per-plan mtime cache. /api/needs reads every plan on every call; in the served process
each plan's items are kept under the views' key (plan files, journal, autopilot.json, Kanban boards,
git refs - mtime and size), and every hit is revalidated against that key however old the entry is, so a
repeat call answers without re-reading the vault and any watched change rebuilds that plan. The one
clock-driven line (the quiet-factory item) is recomputed from cached facts on every call, so it still
appears on time. Off for library callers (CACHE_VIEWS), as the view cache is."""
import json
import os
import time

import pytest

from plangraph import journal, needs, overlays, service

DECISION = "## Pick a name\nid:: name\nkind:: decision\nowner:: you\nstatus:: next\n"
OTHER = "## Pick a colour\nid:: colour\nkind:: decision\nowner:: you\nstatus:: next\n"
DONE = "## Pick a name\nid:: name\nkind:: decision\nowner:: you\nstatus:: done\n"


@pytest.fixture()
def vault(tmp_path, monkeypatch):
    monkeypatch.setattr(service, "VAULT", tmp_path)
    monkeypatch.setenv("PLANGRAPH_JOURNAL_DIR", str(tmp_path / "journal"))
    # no real board churn between two calls in one test: the boards are part of the key, and this vault
    # has no cards on any of them
    monkeypatch.setattr(overlays, "kanban_dbs", lambda: [])
    monkeypatch.setattr(service, "_VIEW_CACHE", {})
    monkeypatch.setattr(needs, "_NEEDS_CACHE", {})
    (tmp_path / "a.md").write_text(f"---\ntype: plan\ntitle: Plan A\n---\n# Plan A\n\n{DECISION}")
    return tmp_path


def _reads(monkeypatch) -> list:
    """Count every plan read the cache is meant to avoid: the view build and the plan parses."""
    calls: list = []
    real_view, real_load = service.view, service.load_plan
    monkeypatch.setattr(service, "view", lambda path, **kw: (calls.append(path), real_view(path, **kw))[1])
    monkeypatch.setattr(service, "load_plan", lambda *a, **kw: (calls.append("load"), real_load(*a, **kw))[1])
    return calls


def test_a_second_call_answers_without_re_reading(vault, monkeypatch):
    monkeypatch.setattr(service, "CACHE_VIEWS", True)
    calls = _reads(monkeypatch)
    assert [i["node"] for i in needs.needs()] == ["name"]
    first = len(calls)
    assert first > 0
    assert [i["node"] for i in needs.needs()] == ["name"]
    assert len(calls) == first                     # the cache answered: nothing was read again


def test_touching_the_plan_file_drops_its_cache(vault, monkeypatch):
    monkeypatch.setattr(service, "CACHE_VIEWS", True)
    calls = _reads(monkeypatch)
    needs.needs()
    warm = len(calls)
    f = vault / "a.md"
    st = f.stat()
    os.utime(f, ns=(st.st_atime_ns, st.st_mtime_ns + 10 ** 9))   # a second newer, the same content
    needs.needs()
    assert len(calls) > warm                       # the mtime alone: the plan was read again


def test_editing_the_plan_serves_the_new_items(vault, monkeypatch):
    monkeypatch.setattr(service, "CACHE_VIEWS", True)
    assert {i["node"] for i in needs.needs()} == {"name"}
    (vault / "a.md").write_text(f"---\ntype: plan\ntitle: Plan A\n---\n# Plan A\n\n{DECISION}\n{OTHER}")
    assert {i["node"] for i in needs.needs()} == {"name", "colour"}


def test_an_edit_during_the_build_is_not_cached_as_fresh(vault, monkeypatch):
    # the review's round-2 blocker: the key is read BEFORE the build. A decision answered while the
    # items are being built must not be stored under a key that still matches the new file - with no
    # clock ceiling it would be served for good, and the answered decision would stay on Home
    monkeypatch.setattr(service, "CACHE_VIEWS", True)
    real = needs.open_items
    fired = []

    def racing(rel):
        out = real(rel)                          # the items are built from the old plan
        if not fired:
            fired.append(1)
            (vault / "a.md").write_text(         # the owner answers mid-build
                f"---\ntype: plan\ntitle: Plan A\n---\n# Plan A\n\n{DONE}")
        return out

    monkeypatch.setattr(needs, "open_items", racing)
    assert [i["node"] for i in needs.needs()] == ["name"]   # the in-flight answer: fine
    monkeypatch.setattr(needs, "open_items", real)
    assert [i["node"] for i in needs.needs()] == [], "answered decision still served from cache"


def test_an_unchanged_plan_stays_warm_however_old_its_entry_is(vault, monkeypatch):
    # the review's blocker: Home opens long after the last call. The entry is ancient, but nothing it
    # reads changed, so it is served from the cache instead of re-reading an unchanged vault
    monkeypatch.setattr(service, "CACHE_VIEWS", True)
    needs.needs()
    needs._NEEDS_CACHE["a.md"]["at"] = time.monotonic() - 100_000
    calls = _reads(monkeypatch)
    assert [i["node"] for i in needs.needs()] == ["name"]
    assert calls == []                               # served from the cache: nothing was read again


def test_an_ancient_entry_whose_key_changed_still_rebuilds(vault, monkeypatch):
    # age never disables invalidation: the plan changed, so the ancient entry is dropped and rebuilt
    monkeypatch.setattr(service, "CACHE_VIEWS", True)
    needs.needs()
    needs._NEEDS_CACHE["a.md"]["at"] = time.monotonic() - 100_000
    (vault / "a.md").write_text(f"---\ntype: plan\ntitle: Plan A\n---\n# Plan A\n\n{DECISION}\n{OTHER}")
    assert {i["node"] for i in needs.needs()} == {"name", "colour"}


def test_the_quiet_item_follows_the_clock_alone(vault, monkeypatch):
    # the quiet-factory item is the one line the clock moves, not the files: it must appear on time even
    # when the vault never changes and the entry has been warm since before the beat aged past its limit
    import types
    (vault / "a.md").write_text(f"---\ntype: plan\ntitle: Plan A\nautonomy: auto\n---\n# Plan A\n\n{DECISION}")
    jf = journal.plan_file("a.md")
    jf.parent.mkdir(parents=True, exist_ok=True)
    jf.write_text(json.dumps({"v": 2, "kind": "factory.heartbeat", "ts": time.time() - 10, "every": 20}) + "\n")
    monkeypatch.setattr(service, "CACHE_VIEWS", True)
    clock = {"now": time.time()}
    monkeypatch.setattr(needs, "time", types.SimpleNamespace(time=lambda: clock["now"], monotonic=time.monotonic))
    assert not [i for i in needs.needs() if i["kind"] == "factory"]   # beat 10s old, limit 60s: quiet
    calls = _reads(monkeypatch)
    clock["now"] += 10_000                                            # the clock alone moves
    assert "factory" in [i["kind"] for i in needs.needs()]            # it says so on time
    assert calls == []                                                # from cached facts: nothing re-read


def test_library_callers_get_fresh_items(vault, monkeypatch):
    # CACHE_VIEWS stays off (the default): a fake the key cannot see would be served stale
    calls = _reads(monkeypatch)
    needs.needs()
    warm = len(calls)
    assert warm > 0
    needs.needs()
    assert len(calls) > warm                       # every call re-reads: there is no cache to go stale


def test_cached_items_are_copies(vault, monkeypatch):
    monkeypatch.setattr(service, "CACHE_VIEWS", True)
    first = needs.needs()
    first[0]["kind"] = "tampered"
    assert needs.needs()[0]["kind"] == "decision"  # what is kept was not disturbed


def test_a_journal_entry_drops_the_cache(vault, monkeypatch):
    # the plan file itself never changes: the heartbeat the quiet item is raised from lands in the journal
    (vault / "a.md").write_text(f"---\ntype: plan\ntitle: Plan A\nautonomy: auto\n---\n# Plan A\n\n{DECISION}")
    monkeypatch.setattr(service, "CACHE_VIEWS", True)
    assert not [i for i in needs.needs() if i["kind"] == "factory"]
    jf = journal.plan_file("a.md")
    jf.parent.mkdir(parents=True, exist_ok=True)
    beat = {"v": 2, "kind": "factory.heartbeat", "ts": time.time() - 10_000, "every": 20}
    jf.write_text(json.dumps(beat) + "\n")
    assert "factory" in [i["kind"] for i in needs.needs()]   # the journal stamp dropped the cached items


def test_a_broken_plan_says_nothing_and_is_not_cached(vault, monkeypatch):
    (vault / "b.md").write_text(f"---\ntype: plan\ntitle: Plan B\n---\n# Plan B\n\n{OTHER}")
    monkeypatch.setattr(service, "CACHE_VIEWS", True)
    real = needs.open_items

    def flaky(rel):
        if rel == "a.md":
            raise ValueError("boom")
        return real(rel)

    monkeypatch.setattr(needs, "open_items", flaky)
    assert {i["plan"] for i in needs.needs()} == {"b.md"}   # the broken plan hides nothing
    monkeypatch.setattr(needs, "open_items", real)          # and starts speaking again once it reads
    assert {i["node"] for i in needs.needs()} == {"name", "colour"}