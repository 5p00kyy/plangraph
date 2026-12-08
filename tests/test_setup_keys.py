"""setup copies the provider key line (never printed) so a created profile can reach its model; doctor flags a missing one."""
import os
import stat

import pytest
import yaml

SECRET = "test-key-FAKE-do-not-print-123"
OTHER = "test-key-OTHER-unrelated-456"
CFG = """\
model: {default: big-sub, provider: sub-cli}
providers:
  local:
    name: local
    base_url: http://10.0.0.20:8000/v1
    model: my-model
    key_env: HERMES_CUSTOM_LAB_API_KEY
kanban: {review_dispatch: true, auto_decompose: false}
"""


@pytest.fixture()
def env(tmp_path, monkeypatch):
    from plangraph import overlays, registry
    home = tmp_path / "hermes"
    home.mkdir()
    (home / "config.yaml").write_text(CFG)
    (home / ".env").write_text(f"UNRELATED={OTHER}\nHERMES_CUSTOM_LAB_API_KEY={SECRET}\n")
    monkeypatch.setattr(registry, "HERMES", home)
    monkeypatch.setattr(overlays, "HERMES", home)
    assert str(registry.HERMES).startswith(str(tmp_path))
    return home, registry


def _render(registry, acts, apply):
    return registry.render_setup(acts, "local", apply) + repr(acts)


def test_dry_run_names_the_key_and_never_shows_it(env):
    home, registry = env
    acts = registry.setup("local")
    out = _render(registry, acts, False)
    assert "copy key HERMES_CUSTOM_LAB_API_KEY into planner/.env" in out
    assert SECRET not in out and OTHER not in out
    assert not (home / "profiles").exists()


def test_apply_copies_only_that_line_with_mode_600(env):
    home, registry = env
    acts = registry.setup("local", apply=True)
    out = _render(registry, acts, True)
    assert "copied key HERMES_CUSTOM_LAB_API_KEY into planner/.env" in out
    assert SECRET not in out and OTHER not in out
    for n in ("builder", "reviewer", "planner"):
        f = home / "profiles" / n / ".env"
        assert f.read_text() == f"HERMES_CUSTOM_LAB_API_KEY={SECRET}\n"
        assert stat.S_IMODE(f.stat().st_mode) == 0o600
    assert (home / ".env").read_text().count(SECRET) == 1  # source untouched


def test_existing_env_gets_the_line_appended_and_keeps_its_content(env):
    home, registry = env
    pe = home / "profiles" / "planner" / ".env"
    pe.parent.mkdir(parents=True)
    pe.write_text("MINE=1")  # no trailing newline
    registry.setup("local", apply=True)
    assert pe.read_text() == f"MINE=1\nHERMES_CUSTOM_LAB_API_KEY={SECRET}\n"


def test_key_already_there_is_left_alone_and_second_run_is_a_noop(env):
    home, registry = env
    pe = home / "profiles" / "planner" / ".env"
    pe.parent.mkdir(parents=True)
    pe.write_text("HERMES_CUSTOM_LAB_API_KEY=mine\n")
    registry.setup("local", apply=True)
    assert pe.read_text() == "HERMES_CUSTOM_LAB_API_KEY=mine\n"
    again = registry.setup("local", apply=True)
    assert not [a for a in again if a["state"] == "do"]


def test_no_source_key_is_a_todo_by_name(env):
    home, registry = env
    (home / ".env").unlink()
    acts = registry.setup("local", apply=True)
    todo = [a for a in acts if a["id"] == "key-planner"][0]
    assert todo["state"] == "todo" and "HERMES_CUSTOM_LAB_API_KEY" in todo["say"]
    assert not (home / "profiles" / "planner" / ".env").exists()


def test_profile_made_earlier_without_a_key_gets_it_on_rerun(env):
    home, registry = env
    registry.setup("local", apply=True)
    (home / "profiles" / "planner" / ".env").unlink()
    acts = registry.setup("local", apply=True)
    assert any(a["id"] == "key-planner" and a["state"] == "do" for a in acts)
    assert SECRET in (home / "profiles" / "planner" / ".env").read_text()


def test_doctor_flags_a_missing_key_by_name_only(env):
    home, registry = env
    registry.setup("local", apply=True)
    (home / "profiles" / "planner" / ".env").unlink()
    items = {i["id"]: i for i in registry.doctor(None, None)}
    it = items["profile-key-planner"]
    assert it["state"] == "warn" and "HERMES_CUSTOM_LAB_API_KEY" in it["say"]
    assert SECRET not in repr(items) and OTHER not in repr(items)
    assert "profile-key-builder" not in items
    assert SECRET not in registry.render_doctor(list(items.values()))
