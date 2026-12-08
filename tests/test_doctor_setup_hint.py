"""The doctor's fix for a missing profile points at `plangraph hermes setup` first, with the old manual
clone as the fallback in parentheses. Runs against a fake Hermes home under tmp_path; nothing real is read."""
from pathlib import Path

from plangraph import overlays, registry


def _w(path: Path, text: str):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


def test_missing_planner_fix_points_at_setup(tmp_path, monkeypatch):
    home = tmp_path / "hermes"
    _w(home / "config.yaml", "model: {default: m1, provider: cloud}\n")
    # builder and reviewer exist; the planner does not
    for name in ("builder", "reviewer"):
        _w(home / "profiles" / name / "config.yaml", "model: {default: m1, provider: cloud}\n")
    monkeypatch.setattr(registry, "HERMES", home)
    monkeypatch.setattr(overlays, "HERMES", home)

    items = {i["id"]: i for i in registry.doctor(None, tmp_path / "vault")}
    i = items["profile-planner"]
    assert i["state"] == "warn" and "planner" in i["say"]
    assert i["fix"] == "plangraph hermes setup --preset local --apply (or hermes profile create planner --clone)"


def test_missing_builder_fix_keeps_the_manual_clone_as_fallback(tmp_path, monkeypatch):
    home = tmp_path / "hermes"
    _w(home / "config.yaml", "model: {default: m1, provider: cloud}\n")
    for name in ("reviewer", "planner"):
        _w(home / "profiles" / name / "config.yaml", "model: {default: m1, provider: cloud}\n")
    monkeypatch.setattr(registry, "HERMES", home)
    monkeypatch.setattr(overlays, "HERMES", home)

    i = {j["id"]: j for j in registry.doctor(None, tmp_path / "vault")}["profile-builder"]
    assert i["state"] == "fix"
    assert i["fix"] == "plangraph hermes setup --preset local --apply (or hermes profile create builder --clone)"
    assert i["fix"].startswith("plangraph hermes setup")  # setup is the primary hint, clone is the fallback
