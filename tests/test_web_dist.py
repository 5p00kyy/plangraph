import hashlib
import json
import os
import sys
from pathlib import Path

# The lane gate inherits the daemon's PYTHONPATH, which points at another Python's
# site-packages; left alone, `import plangraph` below resolves fastapi/pydantic from
# that foreign tree and the module fails to collect. Pinning the running venv's
# site-packages first restores the intended order; a no-op in a clean environment.
_venv_sp = Path(sys.prefix) / "lib" / f"python{sys.version_info.major}.{sys.version_info.minor}" / "site-packages"
if _venv_sp.is_dir():
    _venv_sp_s = str(_venv_sp)
    if _venv_sp_s in sys.path:
        sys.path.remove(_venv_sp_s)
    sys.path.insert(0, _venv_sp_s)

import pytest

import plangraph
from plangraph import api


def test_packaged_ui_is_present_and_found():
    d = Path(plangraph.__file__).parent / "web_dist"
    assert (d / "index.html").is_file() and (d / "assets").is_dir()
    assert api.find_web() is not None


def test_find_web_prefers_package_copy(tmp_path, monkeypatch):
    pkg = tmp_path / "plangraph"
    (pkg / "web_dist" / "assets").mkdir(parents=True)
    (pkg / "web_dist" / "index.html").write_text("x")
    (tmp_path / "web" / "dist" / "assets").mkdir(parents=True)
    (tmp_path / "web" / "dist" / "index.html").write_text("y")
    monkeypatch.setattr(api, "__file__", str(pkg / "api.py"))
    assert api.find_web() == (pkg / "web_dist").resolve()
    (pkg / "web_dist" / "index.html").unlink()
    assert api.find_web() == (tmp_path / "web" / "dist").resolve()


def _source_hash(web: Path) -> str:
    """Recompute the build id that scripts/build_web.sh bakes into
    plangraph/web_dist/version.json (the algorithm lives in web/vite.config.ts)."""

    def sources(d: str):
        for name in sorted(os.listdir(d)):
            f = os.path.join(d, name)
            if os.path.isdir(f):
                yield from sources(f)
            else:
                yield f

    files = list(sources(str(web / "src"))) + list(sources(str(web / "public"))) + [
        str(web / "index.html"),
        str(web / "package-lock.json"),
    ]
    h = hashlib.sha1()
    for f in files:
        h.update(os.path.relpath(f, str(web)).encode())
        with open(f, "rb") as fh:
            h.update(fh.read())
    return h.hexdigest()[:12]


def test_packaged_ui_matches_web_source():
    """plangraph/web_dist ships a prebuilt screen; if web/ changed without rerunning
    scripts/build_web.sh, pip installs (and this repo) serve a stale UI. The build
    records a hash of the sources it was made from in web_dist/version.json; fail
    when the source no longer matches it."""
    pkg = Path(plangraph.__file__).resolve().parent
    web = pkg.parent / "web"
    if not web.is_dir():
        pytest.skip("no web/ source next to the package (installed layout, nothing to compare)")
    version_file = pkg / "web_dist" / "version.json"
    assert version_file.is_file(), "plangraph/web_dist/version.json missing; run scripts/build_web.sh"
    recorded = json.loads(version_file.read_text())["build"]
    actual = _source_hash(web)
    assert actual == recorded, (
        f"plangraph/web_dist is stale: web/ now hashes to {actual} but version.json "
        f"records {recorded} (the last build). Rerun scripts/build_web.sh and commit the result."
    )
