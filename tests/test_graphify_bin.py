"""plangraph depends on graphify. A service without ~/.local/bin on PATH, or a pipx/uv-tool install that keeps
dependency commands off PATH, still finds it in plangraph's own environment; and a graphify that is missing
everywhere is a loud, fixable fault rather than a quiet downgrade."""
import os
import sys

from plangraph import overlays, registry


def _script(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("#!/bin/sh\n")
    path.chmod(0o755)
    return path


def _bare_env(monkeypatch, tmp_path):
    """No override, nothing on PATH, an empty HOME, and a Python whose folder holds no graphify."""
    monkeypatch.delenv("PLANGRAPH_GRAPHIFY", raising=False)
    monkeypatch.setenv("PATH", "/nonexistent")
    monkeypatch.setenv("HOME", str(tmp_path))
    py = tmp_path / "venv" / "bin" / "python"
    py.parent.mkdir(parents=True)
    monkeypatch.setattr(sys, "executable", str(py))
    return py


def test_env_override_wins(monkeypatch, tmp_path):
    py = _bare_env(monkeypatch, tmp_path)
    _script(py.parent / "graphify")
    monkeypatch.setenv("PLANGRAPH_GRAPHIFY", str(tmp_path / "g"))
    assert overlays.graphify_bin() == str(tmp_path / "g")


def test_script_beside_this_python_is_found_without_path(monkeypatch, tmp_path):
    # pipx and uv tool keep a dependency's command in the venv, not on PATH
    py = _bare_env(monkeypatch, tmp_path)
    sib = _script(py.parent / "graphify")
    assert overlays.graphify_bin() == str(sib)
    assert overlays.graphify_installed() is True


def test_script_beside_this_python_beats_path_and_local_bin(monkeypatch, tmp_path):
    py = _bare_env(monkeypatch, tmp_path)
    sib = _script(py.parent / "graphify")
    on_path = _script(tmp_path / "pathbin" / "graphify")
    _script(tmp_path / ".local" / "bin" / "graphify")
    monkeypatch.setenv("PATH", str(on_path.parent))
    assert overlays.graphify_bin() == str(sib)


def test_path_beats_local_bin(monkeypatch, tmp_path):
    _bare_env(monkeypatch, tmp_path)
    on_path = _script(tmp_path / "pathbin" / "graphify")
    _script(tmp_path / ".local" / "bin" / "graphify")
    monkeypatch.setenv("PATH", str(on_path.parent))
    assert overlays.graphify_bin() == str(on_path)


def test_local_bin_found_without_path(monkeypatch, tmp_path):
    _bare_env(monkeypatch, tmp_path)
    b = _script(tmp_path / ".local" / "bin" / "graphify")
    assert overlays.graphify_bin() == str(b)
    assert overlays.graphify_installed() is True


def test_a_python_whose_folder_is_a_symlink_keeps_the_venv_folder(monkeypatch, tmp_path):
    # in a venv sys.executable is a symlink to the base interpreter: the lookup must not follow it
    _bare_env(monkeypatch, tmp_path)
    base = tmp_path / "base" / "python3"
    base.parent.mkdir()
    base.write_text("")
    venv_py = tmp_path / "venv" / "bin" / "python"
    venv_py.symlink_to(base)
    sib = _script(venv_py.parent / "graphify")
    assert overlays.graphify_bin() == str(sib)


def test_missing_everywhere_is_a_loud_fault_with_a_fix(monkeypatch, tmp_path):
    _bare_env(monkeypatch, tmp_path)
    assert overlays.graphify_bin() == "graphify"
    assert overlays.graphify_installed() is False
    # a refresh reports it rather than raising
    repo = tmp_path / "r"
    repo.mkdir()
    monkeypatch.setattr(overlays, "GRAPHIFY_CACHE", tmp_path / "cache")
    res = overlays.refresh_graph(str(repo))
    assert res["ok"] is False and res["error"] == "graphify not installed"
    # and the doctor says what is wrong with plangraph's install and what to do
    items = {i["id"]: i for i in registry.doctor(None, None, quick=True)}
    g = items["graphify"]
    assert g["state"] == "fix", g
    assert "plangraph's environment" in g["say"] and "install is incomplete" in g["say"], g
    assert "reinstall plangraph" in g["fix"], g


def test_doctor_on_python_3_15_says_graphify_does_not_support_it_yet(monkeypatch, tmp_path):
    _bare_env(monkeypatch, tmp_path)
    monkeypatch.setattr(sys, "version_info", (3, 15, 0, "final", 0))
    g = {i["id"]: i for i in registry.doctor(None, None, quick=True)}["graphify"]
    assert g["state"] == "fix" and "does not support Python 3.15 yet" in g["say"], g
    assert "Python 3.14 or older" in g["fix"], g


def test_doctor_names_the_path_and_version_when_graphify_is_found(monkeypatch, tmp_path):
    py = _bare_env(monkeypatch, tmp_path)
    sib = py.parent / "graphify"
    sib.write_text("#!/bin/sh\necho 'graphify 9.9.9'\n")
    sib.chmod(0o755)
    g = {i["id"]: i for i in registry.doctor(None, None, quick=True)}["graphify"]
    assert g["state"] == "ok" and str(sib) in g["say"] and "graphify 9.9.9" in g["say"], g
    assert g["fix"] == ""


def test_real_graphify_resolves_from_the_test_environment():
    # graphify is a dependency of plangraph, so the environment that runs these tests has it
    assert overlays.graphify_installed(), "graphify is missing from this environment; reinstall plangraph (pip install -e .[dev])"
    assert os.path.isabs(overlays.graphify_bin())
