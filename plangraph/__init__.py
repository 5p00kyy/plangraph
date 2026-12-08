"""plangraph: Markdown plans as a live, code-aware dependency graph."""
from __future__ import annotations

try:
    from importlib.metadata import PackageNotFoundError, version as _dist_version
except ImportError:  # pragma: no cover
    _dist_version = None  # type: ignore[assignment]


def _read_version() -> str:
    """The installed version (pyproject.toml is the one source of truth).

    Falls back to reading pyproject.toml next to a source checkout, then to "0+unknown"."""
    if _dist_version is not None:
        try:
            return _dist_version("plangraph")
        except PackageNotFoundError:
            pass
    try:
        import re
        from pathlib import Path
        text = (Path(__file__).resolve().parent.parent / "pyproject.toml").read_text(encoding="utf-8")
        m = re.search(r'^version\s*=\s*"([^"]+)"', text, re.M)
        if m:
            return m.group(1)
    except OSError:
        pass
    return "0+unknown"


__version__ = _read_version()
