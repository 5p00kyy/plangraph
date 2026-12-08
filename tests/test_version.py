import re
import subprocess
import sys
from pathlib import Path

import plangraph

ROOT = Path(__file__).resolve().parent.parent


def _pyproject_version() -> str:
    m = re.search(r'^version\s*=\s*"([^"]+)"', (ROOT / "pyproject.toml").read_text(), re.M)
    assert m
    return m.group(1)


def test_version_is_semver_and_matches_pyproject():
    assert re.fullmatch(r"\d+\.\d+\.\d+([.\-+]\w+)*", plangraph.__version__)
    assert plangraph.__version__ == _pyproject_version()


def test_cli_version_flag():
    out = subprocess.run([sys.executable, "-m", "plangraph.cli", "--version"], capture_output=True, text=True, cwd=ROOT)
    assert out.returncode == 0
    assert out.stdout.strip() == f"plangraph {plangraph.__version__}"


def test_api_version():
    from fastapi.testclient import TestClient
    from plangraph import api
    body = TestClient(api.app).get("/api/version").json()
    assert body["version"] == plangraph.__version__
