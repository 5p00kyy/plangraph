"""HTTP surface of the owner loop: /api/shot only serves recorded PNGs, /api/needs lists open owner items."""
import struct
import zlib

import pytest
from fastapi.testclient import TestClient

from plangraph import api, factory, journal, service
from test_factory import APPROVE, Env


def png(path, w=2, h=2):
    def chunk(t, d):
        return struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d))
    raw = b"".join(b"\x00" + b"\xff\x00\x00" * w for _ in range(h))
    path.write_bytes(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
                     + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b""))
    return str(path)


@pytest.fixture()
def env(tmp_path, monkeypatch):
    return Env(tmp_path, monkeypatch)


@pytest.fixture()
def local():
    return TestClient(api.app, client=("127.0.0.1", 50000))


# ------------------------------------------------------------------ /api/shot --
def test_shot_serves_only_pngs_the_journal_recorded_for_that_plan(env, local, tmp_path):
    env.write_plan()
    seen = png(tmp_path / "seen.png")
    other = png(tmp_path / "other.png")
    secret = tmp_path / "secret.txt"
    secret.write_text("not for you")
    fake = tmp_path / "fake.png"
    fake.write_text("this is not a png")
    journal.emit("verify.result", env.plan, "factory", "ship", ok=True, card="t_build1", shots=[seen, str(secret), str(fake)])
    r = local.get("/api/shot", params={"path": env.plan, "file": seen})
    assert r.status_code == 200 and r.headers["content-type"] == "image/png" and r.content.startswith(b"\x89PNG")
    for f in (other, str(secret), str(fake), "/etc/passwd", "../../etc/passwd", "", seen + "x"):
        assert local.get("/api/shot", params={"path": env.plan, "file": f}).status_code == 404, f
    # recorded for a different plan: not served for this one
    journal.emit("verify.result", "P/else.md", "factory", "x", ok=True, shots=[other])
    assert local.get("/api/shot", params={"path": env.plan, "file": other}).status_code == 404


def test_shot_follows_no_symlink_out_of_the_recorded_name(env, local, tmp_path):
    env.write_plan()
    target = tmp_path / "private.txt"
    target.write_text("secret")
    link = tmp_path / "link.png"
    link.symlink_to(target)
    journal.emit("verify.result", env.plan, "factory", "ship", ok=True, card="t_build1", shots=[str(link)])
    assert local.get("/api/shot", params={"path": env.plan, "file": str(link)}).status_code == 404   # not a PNG inside


def test_shot_from_a_screen_check_run_is_recorded(env, local, tmp_path):
    env.write_plan()
    out = tmp_path / "see"
    out.mkdir()
    desk = png(out / "desktop.png")
    journal.emit("verify.result", env.plan, "factory", "ship", ok=True, card="t_build1", report={"ok": True, "screen": {"out": str(out)}})
    assert local.get("/api/shot", params={"path": env.plan, "file": desk}).status_code == 200


def test_shot_rejects_a_path_outside_the_vault(env, local, tmp_path):
    assert local.get("/api/shot", params={"path": "../x.md", "file": "a.png"}).status_code == 400


def test_pipeline_lists_the_shots_the_build_and_lead_reported(env, tmp_path):
    env.write_plan(autonomy="shadow")
    shot = png(tmp_path / "game.png")
    env.cards["t_build1"]["result"] = f"Built it. Looked: opened the page, screenshot {shot} shows the ship."
    env.build_done()
    factory.tick(env.plan)
    env.reviewer_says(APPROVE)
    factory.tick(env.plan)
    p = env.node()["pipeline"]
    assert p["shots"] == [shot]
    assert journal.read_entries(env.plan, kinds=["verify.result"])[-1]["shots"] == [shot]


# ------------------------------------------------------------------ /api/needs --
def two_plans(env):
    """One stopped task in the factory plan, one open decision in a second plan, one check the owner holds."""
    env.write_plan(autonomy="auto")
    env.build_done()
    factory.tick(env.plan)
    env.reviewer_says(APPROVE.replace("approve", "block"))
    factory.tick(env.plan)
    other = "P/other.md"
    (env.vault / other).write_text("---\ntype: plan\ntitle: Other\n---\n# Other\n\n## Pick a name\nid:: name\nkind:: decision\n"
                                   "owner:: you\nstatus:: next\n\n## Try the thing\nid:: try\nkind:: gate\nstatus:: next\n"
                                   "accept:: you: it feels right\n\n## Someone else's call\nid:: theirs\nkind:: decision\nowner:: sam\n")
    return other


def test_needs_lists_every_plans_open_owner_items_oldest_first(env, local):
    other = two_plans(env)
    r = local.get("/api/needs")
    assert r.status_code == 200
    items = r.json()
    by = {(i["plan"], i["node"]): i for i in items}
    assert set(by) == {(env.plan, "ship"), (other, "name"), (other, "try")}        # sam's decision is not the owner's
    stop = by[(env.plan, "ship")]
    assert stop["kind"] == "stopped" and stop["title"] == "Ship" and stop["plan_title"] == "Game"
    assert stop["reason"].startswith("Stopped: ") and "blocked" in stop["reason"]
    assert by[(other, "name")]["kind"] == "decision" and by[(other, "name")]["plan_title"] == "Other"
    assert by[(other, "try")]["kind"] == "check"
    assert stop["url"] == f"#/plan/{env.plan}/ship"
    assert all(set(i) == {"kind", "plan", "plan_title", "node", "title", "reason", "since", "url"} for i in items)
    assert [i["since"] for i in items] == sorted(i["since"] for i in items)         # oldest first
    assert all(isinstance(i["since"], float) and i["since"] > 0 for i in items)


def test_needs_makes_no_kanban_calls_beyond_the_plan_views(env, local, monkeypatch):
    two_plans(env)
    calls = []
    real = factory.ov.kanban_lookup
    monkeypatch.setattr(factory.ov, "kanban_lookup", lambda ids: calls.append(list(ids)) or real(ids))
    local.get("/api/needs")
    from plangraph.model import find_plans
    assert len(calls) <= 2 * len(find_plans(service.VAULT))      # at most what service.view itself does per plan


def test_needs_is_empty_when_nothing_waits(env, local):
    env.write_plan(autonomy="auto")
    assert local.get("/api/needs").json() == []


def test_needs_shows_the_you_line_not_the_prose(env, local):
    env.write_plan(autonomy="auto", accept=["run: true", "you: the ship steers well", "a note nobody runs"])
    env.build_done()
    factory.tick(env.plan)
    env.reviewer_says(APPROVE)
    factory.tick(env.plan)
    items = local.get("/api/needs").json()
    assert [i["kind"] for i in items] == ["check"] and "the ship steers well" in items[0]["reason"]
    assert "nobody runs" not in items[0]["reason"] and "you:" not in items[0]["reason"]


def test_needs_and_shot_answer_the_same_addresses_as_the_agent_chat(env, tmp_path):
    env.write_plan()
    far = TestClient(api.app, client=("8.8.8.8", 50000))
    assert far.get("/api/needs").status_code == 403
    assert TestClient(api.app, client=("127.0.0.2", 1)).get("/api/needs").status_code == 200
