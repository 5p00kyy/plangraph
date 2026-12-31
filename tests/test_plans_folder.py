"""The plans folder: one resolver for every entry point, a plangraph-owned default created on first run."""
import importlib
from pathlib import Path

import pytest

from plangraph import settings


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("PLANGRAPH_CONFIG", str(tmp_path / "cfg.yaml"))
    monkeypatch.delenv("PLANGRAPH_VAULT", raising=False)
    monkeypatch.setattr(settings, "FIRST_RUN_SETUP", True)
    return tmp_path


def test_default_is_plangraph_not_vault(home):
    assert settings.plans_dir() == home / "plangraph"
    s = settings.BY_KEY["vault"]
    assert s.label == "Plans folder" and "Obsidian" in s.help and s.section == "general"
    assert "vault" not in s.label.lower() and s.default == "~/plangraph"


def test_first_run_creates_the_folder_with_the_example(home):
    d = settings.ensure_plans_dir()
    assert d == home / "plangraph"
    ex = d / "first-plan.md"
    assert ex.is_file() and ex.read_text().startswith("---\ntype: plan")
    from plangraph.model import find_plans
    assert [p["path"] for p in find_plans(d)] == ["first-plan.md"]


def test_first_run_never_overwrites_or_refills(home):
    d = home / "plangraph"; d.mkdir()
    (d / "mine.md").write_text("# mine\n")
    assert settings.ensure_plans_dir() is None
    assert [p.name for p in d.iterdir()] == ["mine.md"]
    (d / "mine.md").unlink()
    settings.ensure_plans_dir()                       # empty existing folder gets the example
    assert (d / "first-plan.md").is_file()
    (d / "first-plan.md").write_text("edited")
    assert settings.ensure_plans_dir() is None and (d / "first-plan.md").read_text() == "edited"


def test_a_chosen_folder_is_never_created_for_the_user(home, monkeypatch, tmp_path):
    monkeypatch.setenv("PLANGRAPH_VAULT", str(tmp_path / "typo"))
    assert settings.ensure_plans_dir() is None and not (tmp_path / "typo").exists()
    assert settings.plans_dir() == tmp_path / "typo"
    monkeypatch.delenv("PLANGRAPH_VAULT")
    settings.save({"vault": str(tmp_path / "chosen")})
    assert settings.ensure_plans_dir() is None and not (tmp_path / "chosen").exists()
    assert settings.plans_dir() == tmp_path / "chosen"


def test_chosen_empty_existing_folder_gets_the_example(home, monkeypatch, tmp_path):
    chosen = tmp_path / "chosen"; chosen.mkdir()
    monkeypatch.setenv("PLANGRAPH_VAULT", str(chosen))
    assert settings.ensure_plans_dir() == chosen
    ex = chosen / "first-plan.md"
    assert ex.is_file() and ex.read_text().startswith("---\ntype: plan")
    ex.write_text("edited")
    assert settings.ensure_plans_dir() is None and ex.read_text() == "edited"
    monkeypatch.delenv("PLANGRAPH_VAULT")
    other = tmp_path / "saved"; other.mkdir()
    settings.save({"vault": str(other)})
    assert settings.ensure_plans_dir() == other
    assert (other / "first-plan.md").is_file()


def test_chosen_nonempty_existing_folder_is_left_alone(home, monkeypatch, tmp_path):
    chosen = tmp_path / "chosen"; chosen.mkdir()
    (chosen / "mine.md").write_text("# mine\n")
    monkeypatch.setenv("PLANGRAPH_VAULT", str(chosen))
    assert settings.ensure_plans_dir() is None
    assert [p.name for p in chosen.iterdir()] == ["mine.md"]


def test_every_entry_point_uses_the_one_resolver(home, monkeypatch):
    from plangraph import api, cli, holdout, mcp_server, service
    monkeypatch.setenv("PLANGRAPH_VAULT", str(home / "elsewhere"))
    importlib.reload(service)
    try:
        assert service.VAULT == holdout._vault() == settings.plans_dir() == home / "elsewhere"
    finally:
        monkeypatch.delenv("PLANGRAPH_VAULT")
        importlib.reload(service)
    assert service.VAULT == home / "plangraph"
    for mod in (cli, mcp_server, api):
        src = Path(mod.__file__).read_text()
        assert "ensure_plans_dir" in src and "~/vault" not in src


def test_cli_first_run_creates_and_lists_the_example(home, capsys):
    from plangraph import cli, service
    importlib.reload(service)
    cli.main(["list"]); assert "first-plan.md" in capsys.readouterr().out
    assert (home / "plangraph" / "first-plan.md").is_file()


def test_gate_plugin_resolves_the_same_folder(home, monkeypatch):
    spec = importlib.util.spec_from_file_location("gate", Path(settings.__file__).parent / "hermes_assets/plugins/plangraph-gate/__init__.py")
    g = importlib.util.module_from_spec(spec); spec.loader.exec_module(g)
    assert g._plans_dir() == (home / "plangraph").resolve()
    settings.save({"vault": str(home / "chosen")})
    assert g._plans_dir() == (home / "chosen").resolve()
    monkeypatch.setenv("PLANGRAPH_VAULT", str(home / "env"))
    assert g._plans_dir() == (home / "env").resolve()


def test_example_ships_in_the_package():
    assert (Path(settings.__file__).parent / "examples" / "first-plan.md").is_file()
    assert "examples/*.md" in (Path(settings.__file__).parent.parent / "pyproject.toml").read_text()
