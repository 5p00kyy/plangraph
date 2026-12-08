"""Nothing private ships in the wheel: every text file under hermes_assets (skills, references, plugin, personas)."""
from pathlib import Path

import pytest

ASSETS = Path(__file__).parent.parent / "plangraph" / "hermes_assets"
FORBIDDEN = ("pa" + "cey", "spo" + "oky", "home" + "lab", "qw" + "en", "bas" + "alt", "lla" + "ma", "192" + ".168", "/ro" + "ot/", "priv" + "ate", "5p00" + "kyy"[:0] + "ky", "pcon" + "ning")


def _files():
    return sorted(p for p in ASSETS.rglob("*") if p.is_file() and "__pycache__" not in p.parts)


def test_there_are_assets_to_check():
    names = {p.relative_to(ASSETS).parts[0] for p in _files()}
    assert {"skills", "plugins", "souls"} <= names


@pytest.mark.parametrize("path", _files(), ids=lambda p: str(p.relative_to(ASSETS)))
def test_no_private_text(path):
    low = path.read_text(encoding="utf-8").lower()
    assert not [w for w in FORBIDDEN if w in low], f"{path.relative_to(ASSETS)} names something private"
