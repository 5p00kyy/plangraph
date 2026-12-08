"""A missing plan file must name the resolved vault path, so a wrong PLANGRAPH_VAULT is visible.

When the requested plan file cannot be found, the error names the exact vault path that was
resolved (the PLANGRAPH_VAULT value when set, else the default). Adversarial shape: the plan
path is relative (bare `Plan.md`) while the vault comes from PLANGRAPH_VAULT — the message
shows the fully-resolved absolute vault path, and the same error fires when the vault
directory itself does not exist (a missing vault, not just a missing file inside one).
"""
import re
import shutil
import sys
from pathlib import Path

import pytest


def _purge_foreign_site_packages() -> None:
    # The gate's accept line can run under a PYTHONPATH that leaks another
    # Python version's site-packages (shared terminal env between agent and
    # worker). Foreign-version packages then shadow the venv's on sys.path and
    # importing the CLI (mcp_server -> mcp) dies with an ABI ImportError.
    # Same purge as tests/test_mcp_budget.py.
    own = f"python{sys.version_info[0]}.{sys.version_info[1]}"
    for entry in list(sys.path):
        if "site-packages" not in entry:
            continue
        m = re.search(r"python\d+\.\d+", entry)
        if m and m.group(0) != own:
            sys.path.remove(entry)


_purge_foreign_site_packages()

FIX = Path(__file__).parent / "fixtures" / "vault"

from plangraph import cli, service  # noqa: E402

P = "Projects/Demo/Plan.md"


def make_vault(tmp_path, name="vault"):
    v = tmp_path / name
    shutil.copytree(FIX, v)
    return v


def test_missing_file_in_existing_vault_names_resolved_vault(tmp_path, monkeypatch):
    v = make_vault(tmp_path)
    monkeypatch.setattr(service, "VAULT", v)
    with pytest.raises(ValueError) as e:
        service.view("Nope.md", overlays=False)
    msg = str(e.value)
    assert "Plan file not found" in msg
    assert str(v.resolve()) in msg


def test_missing_vault_directory_raises_the_same_error(tmp_path, monkeypatch):
    # PLANGRAPH_VAULT points at a directory that does not exist: a missing vault,
    # not just a missing file inside an existing vault — the same error fires.
    missing = tmp_path / "no-such-vault"
    monkeypatch.setattr(service, "VAULT", missing)
    with pytest.raises(ValueError) as e:
        service.view("Plan.md")
    msg = str(e.value)
    assert "Plan file not found" in msg
    assert str(missing.resolve()) in msg


def test_relative_plan_and_relative_vault_show_absolute_vault_path(tmp_path, monkeypatch):
    # The adversarial case: the plan path is relative (bare `Plan.md`) and the vault came
    # from a relative PLANGRAPH_VAULT value — the message must show the fully-resolved
    # absolute vault path, not the relative name it was handed.
    (tmp_path / "vault").mkdir()
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(service, "VAULT", Path("vault"))
    with pytest.raises(ValueError) as e:
        service.view("Plan.md")
    msg = str(e.value)
    resolved = str(service.VAULT.resolve())
    assert resolved in msg
    assert resolved.startswith("/")  # absolute, not the relative name it was handed
    assert "(vault: vault)" not in msg


def test_outside_vault_error_also_names_the_vault(tmp_path, monkeypatch):
    v = make_vault(tmp_path)
    monkeypatch.setattr(service, "VAULT", v)
    with pytest.raises(ValueError) as e:
        service._safe_rel(str(tmp_path / "outside.md"))
    msg = str(e.value)
    assert "must be a .md file inside the vault" in msg
    assert str(v.resolve()) in msg


def test_existing_plan_still_loads(tmp_path, monkeypatch):
    v = make_vault(tmp_path)
    monkeypatch.setattr(service, "VAULT", v)
    d = service.view(P, overlays=False)
    assert d["path"] == P


def test_create_plan_still_creates_a_missing_file(tmp_path, monkeypatch):
    v = tmp_path / "vault"
    v.mkdir()
    monkeypatch.setattr(service, "VAULT", v)
    r = service.create_plan("Fresh.md", "Fresh plan")
    assert r["created"] == "Fresh.md"
    assert (v / "Fresh.md").is_file()


def test_cli_prints_resolved_vault_on_missing(tmp_path, monkeypatch, capsys):
    # End-to-end: the failure line `plangraph json Plan.md` prints (wrong vault) must
    # carry the fully-resolved absolute vault path.
    missing = tmp_path / "no-such-vault"
    monkeypatch.setattr(service, "VAULT", missing)
    code = cli.main(["json", "Plan.md"])
    out = capsys.readouterr().out
    assert code == 1
    assert "ERROR: Plan file not found" in out
    assert str(missing.resolve()) in out
