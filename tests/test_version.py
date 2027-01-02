import json
import re
import subprocess
import sys
from pathlib import Path
from typing import TypeGuard

import plangraph

ROOT = Path(__file__).resolve().parent.parent


def _pyproject_version() -> str:
    m = re.search(r'^version\s*=\s*"([^"]+)"', (ROOT / "pyproject.toml").read_text(), re.M)
    assert m
    return m.group(1)


def _installed_distribution() -> tuple[str, bool] | None:
    """The `(version, is_editable)` stamped into the installed plangraph distribution, None when nothing is installed.

    Editable metadata is written once at install time and never refreshes when the source version changes, so after
    a release bump it describes an older checkout and cannot be compared against the tree under test. Wheel and sdist
    metadata is a shipped artifact: it does say something about the source it was built from.
    """
    import importlib.metadata as md
    try:
        dist = md.distribution("plangraph")
    except md.PackageNotFoundError:
        return None
    editable = False
    try:
        url_info = json.loads(dist.read_text("direct_url.json") or "{}")
        editable = bool((url_info.get("dir_info") or {}).get("editable"))
    except (OSError, ValueError):
        pass
    return dist.version, editable


def _compares_installed_to_checkout(installed: tuple[str, bool] | None) -> TypeGuard[tuple[str, bool]]:
    """True when the installed metadata is a claim about this checkout worth checking.

    Only non-editable installs are. An editable install keeps the version it was installed at — in any checkout,
    the landing baseline included — so comparing it after a version bump is a false alarm that no reinstall
    can justify. Every other install is compared, so a real mismatch in a built wheel still fails.
    """
    return installed is not None and not installed[1]


def _version_check(installed: tuple[str, bool] | None, checkout: str) -> str | None:
    """Failure message when the installed version and the checkout's disagree, else None: they agree, the install
    is an editable snapshot, or nothing is installed — nothing to compare."""
    if not _compares_installed_to_checkout(installed):
        return None
    if installed[0] != checkout:
        return f"installed plangraph is {installed[0]} but this checkout declares {checkout}: reinstall it or fix the version"
    return None


def test_version_is_semver_and_matches_pyproject():
    assert re.fullmatch(r"\d+\.\d+\.\d+(rc\d+)?([.\-+]\w+)*", plangraph.__version__)
    checkout = _pyproject_version()
    assert re.fullmatch(r"\d+\.\d+\.\d+(rc\d+)?([.\-+]\w+)*", checkout)
    problem = _version_check(_installed_distribution(), checkout)
    assert problem is None, problem
    # An editable install's metadata is a snapshot from install time, so the equality check above is
    # skipped for it (see _compares_installed_to_checkout); the wheel case is kept honest by
    # test_a_built_wheel_with_a_real_mismatch_still_fails.


def test_a_built_wheel_with_a_real_mismatch_still_fails():
    # The card's adversarial case: the skip is for editable installs only. A wheel's metadata is a
    # shipped artifact — a wheel that disagrees with the source it was built from must fail the very
    # check test_version_is_semver_and_matches_pyproject runs.
    checkout = "1.2.3"
    assert _version_check(("1.2.3", False), checkout) is None         # matching wheel: fine
    assert _version_check(("1.2.2", False), checkout) is not None     # wheel from the wrong version: fails
    assert _version_check(("1.2.2", True), checkout) is None          # editable: install-time snapshot, never a claim
    assert _version_check(None, checkout) is None                     # nothing installed: nothing stamped
    assert not _compares_installed_to_checkout(("1.2.2", True))
    assert _compares_installed_to_checkout(("1.2.2", False))


def test_cli_version_flag():
    out = subprocess.run([sys.executable, "-m", "plangraph.cli", "--version"], capture_output=True, text=True, cwd=ROOT)
    assert out.returncode == 0
    assert out.stdout.strip() == f"plangraph {plangraph.__version__}"


def test_api_version():
    from fastapi.testclient import TestClient
    from plangraph import api
    body = TestClient(api.app).get("/api/version").json()
    assert body["version"] == plangraph.__version__
