"""graphify is a dependency of plangraph, so these run the real thing: no mocks, no skips. If graphify is missing
from the environment they FAIL, because plangraph's install is incomplete."""
import json
import subprocess

from plangraph import overlays


def _git(repo, *args):
    subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)


def test_real_refresh_graph_writes_graph_json_into_the_cache(tmp_path, monkeypatch):
    monkeypatch.setattr(overlays, "GRAPHIFY_CACHE", tmp_path / "cache")
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "m.py").write_text("from n import helper\n\n\ndef main():\n    return helper()\n")
    (repo / "n.py").write_text("def helper():\n    return 1\n")
    _git(repo, "init", "-q")
    _git(repo, "add", ".")
    _git(repo, "-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-q", "-m", "init")

    assert overlays.graphify_installed(), "graphify is missing from plangraph's environment"
    res = overlays.refresh_graph(str(repo), timeout=240)
    assert res["ok"] is True, res

    graph = tmp_path / "cache" / overlays.cache_key(str(repo)) / "graphify-out" / "graph.json"
    assert graph.is_file(), res
    data = json.loads(graph.read_text())
    assert data["nodes"], data
    # the revision sidecar pins the map to the commit it was built from, and the reader sees both files
    rev = overlays.graph_rev(str(repo))
    assert rev and rev["known"] and rev["stale"] is False, rev
    assert {"m.py", "n.py"} <= overlays.code_graph(str(repo)).files
