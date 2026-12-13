"""Running a `look:` check: one contact sheet, one vision call, one journal entry (plangraph/look.py).

Covered (per brief):
- a glob matching 3 files makes EXACTLY ONE call, and the one image attached is a contact sheet
  holding 3 tiles, each labelled with its file name;
- a symlink in the glob pointing outside the worktree is ignored;
- zero matching files scores 0 with the defect "no screenshots matched <glob>";
- an unparseable model reply is one entry "look reply unreadable", passed False, and never raises;
- the pass mark decides `passed`, the vision role's profile is the one called, and the outcome is
  journalled (`journal.look_scored`, kind "look.scored").
"""
import os
from pathlib import Path

from plangraph import journal, look, settings
from plangraph.verify import LOOK_SCORE_MAX, LookSpec

REPLY = '{"score": 9, "defects": []}'
TILE_W, TILE_H = 200, 100          # wide enough that a tile's label fits inside its own cell


def _png(path: Path, w: int = TILE_W, h: int = TILE_H, rgb: tuple = (10, 20, 30)) -> Path:
    """A tiny real PNG on disk (no Pillow: look.write_png is the stdlib writer the sheet uses)."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    look.write_png(path, w, h, [bytes(rgb) * w for _ in range(h)])
    return path


def _roles(*, vision: bool = True) -> list[dict]:
    """The builder (no vision) plus a vision role; the vision role is the first with vision=True."""
    return [
        {"name": "builder", "purpose": "Writes the code.", "carrier": {"kind": "hermes", "profile": "builder"}},
        {"name": "looker", "purpose": "Looks at screenshots.",
         "carrier": {"kind": "hermes", "profile": "looker"}, "vision": vision},
    ]


class Recorder:
    """Stands in for the hermes call. Records every call and the query/sheet it was handed."""

    def __init__(self, reply: str = REPLY):
        self.reply = reply
        self.calls: list[dict] = []

    def __call__(self, profile, query_file, timeout, image) -> str:
        qf, img = Path(query_file), Path(image)
        self.calls.append({
            "profile": profile, "timeout": timeout, "image": img,
            "query": qf.read_text(encoding="utf-8"),      # the query lives in a TemporaryDirectory: read it now
            "bytes": img.read_bytes(),
        })
        return self.reply


def _last(plan: str) -> dict:
    entries = journal.read_entries(plan, kinds=["look.scored"])
    assert entries, "no look.scored entry was journalled"
    return entries[-1]


# ---- the adversarial case: 3 files, one call, one sheet, 3 labelled tiles --------------------

def test_three_files_make_one_call_with_one_labelled_sheet(tmp_path):
    wt = tmp_path / "wt"
    for n in ("a.png", "b.png", "c.png"):
        _png(wt / "shots" / n)
    settings.save({"roles.list": _roles()})
    rec = Recorder()

    res = look.run_look(wt, LookSpec("shots/*.png", 7), "a settings board", runner=rec,
                        plan="Look.md", node="look")

    assert len(rec.calls) == 1, "3 images must be one call, not one per image"
    call = rec.calls[0]
    assert call["profile"] == "looker"                       # the first role with vision=True
    assert call["image"].name == "sheet.png"
    assert call["image"].read_bytes().startswith(b"\x89PNG")
    assert isinstance(call["timeout"], int) and call["timeout"] > 0

    # every file name is named in the one prompt that was sent
    for n in ("a.png", "b.png", "c.png"):
        assert n in call["query"]

    # the single attached image is a sheet of 3 tiles: 2 columns, 2 rows (the 3rd cell empty)
    w, h, rows = look.read_png(call["image"])
    cell_w, cell_h = TILE_W, look.LABEL_H + TILE_H
    assert (w, h) == (2 * cell_w, 2 * cell_h)
    for i in range(3):
        cx, cy = (i % 2) * cell_w, (i // 2) * cell_h
        band = rows[cy:cy + look.LABEL_H]
        ink = [px for r in band for px in r[cx * 3:(cx + cell_w) * 3]]
        assert any(px != 255 for px in ink), f"tile {i} carries no label ink"
        assert rows[cy + look.LABEL_H][cx * 3:cx * 3 + 3] == bytes((10, 20, 30)), f"tile {i} is not drawn"

    assert res.score == 9 and res.passed is True
    assert res.images == ["shots/a.png", "shots/b.png", "shots/c.png"]
    assert res.sheet == str(call["image"])
    assert res.profile == "looker"


def test_contact_sheet_labels_each_tile_in_order(tmp_path):
    shots = [_png(tmp_path / n) for n in ("a.png", "b.png", "c.png")]
    out = tmp_path / "sheet.png"
    boxes = look.contact_sheet(shots, out)
    assert [b["label"] for b in boxes] == ["1. a.png", "2. b.png", "3. c.png"]
    assert [b["name"] for b in boxes] == ["a.png", "b.png", "c.png"]
    assert out.read_bytes().startswith(b"\x89PNG")


def test_the_first_vision_role_wins(tmp_path):
    _png(tmp_path / "wt" / "shots" / "a.png")
    rows = _roles()
    rows.append({"name": "second-looker", "purpose": "Also sees.",
                 "carrier": {"kind": "hermes", "profile": "second-looker"}, "vision": True})
    settings.save({"roles.list": rows})
    rec = Recorder()
    look.run_look(tmp_path / "wt", LookSpec("shots/*.png"), "d", runner=rec, plan="Look.md", node="look")
    assert [c["profile"] for c in rec.calls] == ["looker"]


# ---- the adversarial case: a symlink out of the worktree -------------------------------------

def test_a_symlink_out_of_the_worktree_is_ignored(tmp_path):
    wt = tmp_path / "wt"
    _png(wt / "shots" / "a.png")
    outside = _png(tmp_path / "outside" / "b.png")           # a real PNG, but not inside the worktree
    os.symlink(outside, wt / "shots" / "b.png")
    settings.save({"roles.list": _roles()})
    rec = Recorder()

    res = look.run_look(wt, LookSpec("shots/*.png", 7), "d", runner=rec, plan="Look.md", node="look")

    assert res.images == ["shots/a.png"]
    assert len(rec.calls) == 1
    assert "b.png" not in rec.calls[0]["query"]
    w, _h, _rows = look.read_png(rec.calls[0]["image"])
    assert w == TILE_W                                        # one tile, not two


def test_a_broken_symlink_and_a_non_png_are_ignored(tmp_path):
    wt = tmp_path / "wt"
    _png(wt / "shots" / "a.png")
    os.symlink(tmp_path / "gone.png", wt / "shots" / "broken.png")   # dangling
    (wt / "shots" / "notes.png").write_text("not a png")             # right name, wrong bytes
    (wt / "shots" / "sub.png").mkdir()                               # a directory that matches the glob
    settings.save({"roles.list": _roles()})
    rec = Recorder()
    res = look.run_look(wt, LookSpec("shots/*.png"), "d", runner=rec, plan="Look.md", node="look")
    assert res.images == ["shots/a.png"]


# ---- errors are results, never exceptions ----------------------------------------------------

def test_no_matches_scores_zero_and_journals_the_glob(tmp_path):
    wt = tmp_path / "wt"
    wt.mkdir()
    settings.save({"roles.list": _roles()})
    rec = Recorder()

    res = look.run_look(wt, LookSpec("shots/*.png", 7), "d", runner=rec, plan="Look.md", node="look")

    assert res.score == 0 and res.passed is False
    assert res.defects == ["no screenshots matched shots/*.png"]
    assert rec.calls == []                                   # nothing to score: no call at all
    entry = _last("Look.md")
    assert entry["score"] == 0 and entry["passed"] is False
    assert entry["defects"] == ["no screenshots matched shots/*.png"]
    assert entry["glob"] == "shots/*.png" and entry["min_score"] == 7


def test_an_unreadable_reply_is_one_defect_and_never_raises(tmp_path):
    wt = tmp_path / "wt"
    _png(wt / "shots" / "a.png")
    settings.save({"roles.list": _roles()})
    rec = Recorder("I had a look and honestly it seems quite nice to me.")

    res = look.run_look(wt, LookSpec("shots/*.png", 7), "d", runner=rec, plan="Look.md", node="look")

    assert res.score == 0 and res.passed is False
    assert res.defects == ["look reply unreadable"]
    assert res.raw == rec.reply
    assert _last("Look.md")["defects"] == ["look reply unreadable"]


def test_no_vision_role_scores_zero(tmp_path):
    wt = tmp_path / "wt"
    _png(wt / "shots" / "a.png")
    settings.save({"roles.list": _roles(vision=False)})
    rec = Recorder()
    res = look.run_look(wt, LookSpec("shots/*.png"), "d", runner=rec, plan="Look.md", node="look")
    assert res.score == 0 and res.passed is False
    assert rec.calls == []
    assert "vision" in res.defects[0]


def test_a_vision_role_whose_carrier_is_not_hermes_scores_zero(tmp_path):
    """roles.validate accepts a non-hermes carrier; carrier_profile refuses it. That is a result, not a raise."""
    wt = tmp_path / "wt"
    _png(wt / "shots" / "a.png")
    rows = _roles()
    rows[1]["carrier"] = {"kind": "codex", "profile": "looker"}    # validate only wants a dict, so this saves
    settings.save({"roles.list": rows})
    assert [r.name for r in settings.all_roles()] == ["builder", "looker"]   # a valid, saved vision role
    rec = Recorder()

    res = look.run_look(wt, LookSpec("shots/*.png", 7), "d", runner=rec, plan="Look.md", node="look")

    assert res.score == 0 and res.passed is False
    assert rec.calls == []                                          # no profile to call, so no call at all
    assert "looker" in res.defects[0] and "codex" in res.defects[0]
    entry = _last("Look.md")
    assert entry["score"] == 0 and entry["passed"] is False
    assert entry["defects"] == res.defects


def test_an_unreadable_roles_list_scores_zero(tmp_path, monkeypatch):
    """A roles list that cannot be read is the same shape of result: score 0, journalled, never a raise."""
    wt = tmp_path / "wt"
    _png(wt / "shots" / "a.png")

    def boom():
        raise ValueError("row 1: purpose is required")

    monkeypatch.setattr(settings, "all_roles", boom)
    rec = Recorder()

    res = look.run_look(wt, LookSpec("shots/*.png", 7), "d", runner=rec, plan="Look.md", node="look")

    assert res.score == 0 and res.passed is False
    assert rec.calls == []
    assert "roles list" in res.defects[0]
    assert _last("Look.md")["defects"] == res.defects


def test_a_glob_that_cannot_point_inside_matches_nothing(tmp_path):
    wt = tmp_path / "wt"
    _png(wt / "shots" / "a.png")
    settings.save({"roles.list": _roles()})
    for bad in ("/abs/*.png", "~/shots/*.png", ""):
        rec = Recorder()
        res = look.run_look(wt, LookSpec(bad), "d", runner=rec, plan="Look.md", node="look")
        assert res.score == 0 and rec.calls == [], bad


def test_a_failed_call_is_a_result_not_a_crash(tmp_path):
    wt = tmp_path / "wt"
    _png(wt / "shots" / "a.png")
    settings.save({"roles.list": _roles()})

    def boom(*_a, **_k):
        raise RuntimeError("no profile 'looker'")

    res = look.run_look(wt, LookSpec("shots/*.png", 7), "d", runner=boom, plan="Look.md", node="look")
    assert res.score == 0 and res.passed is False
    assert "the look call failed" in res.defects[0]


# ---- the pass mark, and what reaches the journal ---------------------------------------------

def test_the_pass_mark_decides_passed(tmp_path):
    wt = tmp_path / "wt"
    _png(wt / "shots" / "a.png")
    settings.save({"roles.list": _roles()})
    for score, mark, ok in ((7, 7, True), (6, 7, False), (8, 10, False), (10, 10, True), (0, 0, True)):
        rec = Recorder('{"score": %d, "defects": ["a fault"]}' % score)
        res = look.run_look(wt, LookSpec("shots/*.png", mark), "d", runner=rec, plan="Look.md", node="look")
        assert (res.score, res.passed) == (score, ok), (score, mark)
        entry = _last("Look.md")
        assert (entry["score"], entry["min_score"], entry["passed"]) == (score, mark, ok)
        assert entry["images"] == ["shots/a.png"] and entry["profile"] == "looker"
        assert entry["note"].startswith("look score %d/%d" % (score, LOOK_SCORE_MAX))


def test_defects_are_numbered_in_the_journal_note(tmp_path):
    wt = tmp_path / "wt"
    _png(wt / "shots" / "a.png")
    settings.save({"roles.list": _roles()})
    rec = Recorder('{"score": 3, "defects": ["tile 1: text is clipped", "tile 1: an error banner shows"]}')
    res = look.run_look(wt, LookSpec("shots/*.png", 7), "d", runner=rec, plan="Look.md", node="look")
    assert res.defects == ["tile 1: text is clipped", "tile 1: an error banner shows"]
    assert "1. tile 1: text is clipped" in _last("Look.md")["note"]
    assert "2. tile 1: an error banner shows" in _last("Look.md")["note"]


def test_journal_look_scored_writes_a_typed_entry():
    journal.look_scored("Look.md", "look", score=4, defects=["a", "b"], passed=False, glob="x/*.png",
                        min_score=7, images=["x/a.png"], sheet="/tmp/s.png", profile="looker")
    entry = _last("Look.md")
    assert entry["kind"] == "look.scored" and entry["node"] == "look"
    assert entry["score"] == 4 and entry["defects"] == ["a", "b"] and entry["passed"] is False


# ---- the rubric and the reply parser and the call shape ---------------------------------------

def test_rubric_is_the_five_numbered_criteria():
    assert len(look.RUBRIC) == 5
    assert all(look.RUBRIC[i].startswith(f"{i + 1}.") for i in range(5))
    joined = " ".join(look.RUBRIC).lower()
    for phrase in ("fills the space", "readable", "overlaps", "cut off", "matches the screen",
                   "error text"):
        assert phrase in joined, phrase


def test_parse_reply_tolerates_fences_think_and_prose():
    assert look.parse_reply('{"score": 8, "defects": []}') == (8, [])
    assert look.parse_reply('```json\n{"score": 6, "defects": ["a"]}\n```') == (6, ["a"])
    assert look.parse_reply("<thinking>hmm</thinking>\nSure:\n{\"score\": 5, \"defects\": []}") == (5, [])
    assert look.parse_reply("no json here") == (None, [])
    assert look.parse_reply('{"defects": ["a"]}') == (None, [])          # a score is required
    assert look.parse_reply('{"score": 11, "defects": []}') == (None, [])  # off the scale
    assert look.parse_reply('{"score": "9", "defects": "one fault"}') == (9, ["one fault"])


def test_hermes_argv_attaches_one_sheet():
    argv = look.hermes_argv("looker", Path("/tmp/q.md"), Path("/tmp/s.png"))
    assert argv[:3] == ["hermes", "-p", "looker"]
    assert argv[3:5] == ["chat", "--oneshot"] and "-Q" in argv
    assert argv[argv.index("--query-file") + 1] == "/tmp/q.md"
    assert argv[argv.index("--image") + 1] == "/tmp/s.png"
    assert argv.count("--image") == 1
