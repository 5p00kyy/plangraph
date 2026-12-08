"""A service without ~/.local/bin on PATH still finds graphify (it read as 'not installed' from
the web and dispatch while working in a shell)."""
import os

from plangraph import overlays


def test_env_override_wins(monkeypatch, tmp_path):
    monkeypatch.setenv("PLANGRAPH_GRAPHIFY", str(tmp_path / "g"))
    assert overlays.graphify_bin() == str(tmp_path / "g")


def test_local_bin_found_without_path(monkeypatch, tmp_path):
    monkeypatch.delenv("PLANGRAPH_GRAPHIFY", raising=False)
    monkeypatch.setenv("PATH", "/nonexistent")
    monkeypatch.setenv("HOME", str(tmp_path))
    b = tmp_path / ".local" / "bin" / "graphify"
    b.parent.mkdir(parents=True)
    b.write_text("#!/bin/sh\n")
    b.chmod(0o755)
    assert overlays.graphify_bin() == str(b)


def test_missing_everywhere_falls_back_to_bare_name(monkeypatch, tmp_path):
    monkeypatch.delenv("PLANGRAPH_GRAPHIFY", raising=False)
    monkeypatch.setenv("PATH", "/nonexistent")
    monkeypatch.setenv("HOME", str(tmp_path))
    assert overlays.graphify_bin() == "graphify"
    # and refresh reports it honestly rather than raising
    repo = tmp_path / "r"
    repo.mkdir()
    monkeypatch.setattr(overlays, "GRAPHIFY_CACHE", tmp_path / "cache")
    res = overlays.refresh_graph(str(repo))
    assert res["ok"] is False and "not installed" in res["error"]
