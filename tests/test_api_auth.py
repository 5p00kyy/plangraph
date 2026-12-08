"""The API answers only its own pages.

Replays a hostile-origin attack: a page on another origin POSTs /api/create, then /api/apply to add a
node with an `accept:: run:` line, then /api/verify to run it. Every mutating request is checked against the
served host (Origin, Referer as fallback; the request's own Host and X-Forwarded-Host count as "served", which is
what Tailscale Serve sends), needs Content-Type application/json, and off loopback needs PLANGRAPH_TOKEN as the
X-Plangraph-Token header (the served index hands it to the web app in a same-site cookie). Reads stay open.
"""
import subprocess
import uuid

import pytest
from fastapi.testclient import TestClient

from plangraph import api, overlays, service

SAME = "http://testserver"                       # TestClient's Host is `testserver`
EVIL = "https://evil.example"
TS = "phone.example:8469"                        # a phone PWA on a private network, via Tailscale Serve -> 127.0.0.1:8470


@pytest.fixture()
def env(tmp_path, monkeypatch):
    repo = tmp_path / "game"
    repo.mkdir()
    (repo / "README.md").write_text("game\n")
    g = lambda *a: subprocess.run(["git", "-C", str(repo), "-c", "user.email=t@t", "-c", "user.name=t", *a],  # noqa: E731
                                  capture_output=True, text=True, check=True)
    g("init", "-q", "-b", "main")
    g("add", "-A")
    g("commit", "-qm", "init")
    vault = tmp_path / "vault"
    (vault / "P").mkdir(parents=True)
    monkeypatch.setattr(service, "VAULT", vault)
    monkeypatch.setattr(overlays, "kanban_lookup", lambda ids: {})
    monkeypatch.setenv("PLANGRAPH_HOST", "127.0.0.1")
    monkeypatch.delenv("PLANGRAPH_TOKEN", raising=False)
    plan = f"P/{uuid.uuid4().hex[:8]}.md"
    marker = tmp_path / "pwned"
    return type("E", (), {"repo": repo, "vault": vault, "plan": plan, "marker": marker})()


@pytest.fixture()
def c():
    return TestClient(api.app, client=("127.0.0.1", 50000))


def attack(c, env, headers):
    """The three steps of the replay, each sent with `headers`. Returns the responses in order."""
    out = [c.post("/api/create", headers=headers,
                  json={"path": env.plan, "title": "Game", "repo": str(env.repo)})]
    if out[-1].status_code != 200:
        return out
    # the attacker's node: a workspace pointing at the repo and a run line that leaves a mark
    import re   # the new-plan defaults already wrote `workspace: worktrees:...`; the attacker swaps it for a dir:
    text = re.sub(r"(?m)^workspace:.*\n", "", (env.vault / env.plan).read_text())
    (env.vault / env.plan).write_text(text.replace("type: plan\n", f"type: plan\nworkspace: dir:{env.repo}\n"))
    base = c.get("/api/plan", params={"path": env.plan}).json()["base"]
    out.append(c.post("/api/apply", headers=headers, json={
        "path": env.plan, "base": base, "ops": [{"op": "add", "parent": "root", "title": "Owned",
                                                 "fields": {"id": "owned", "accept": f"run: touch {env.marker}"}}]}))
    if out[-1].status_code != 200:
        return out
    out.append(c.post("/api/verify", headers=headers, json={"path": env.plan, "node": "owned"}))
    return out


# ------------------------------------------------------------------ the replay --
def test_hostile_origin_attack_fails_at_the_first_step(env, c):
    r = attack(c, env, {"Origin": EVIL})
    assert len(r) == 1 and r[0].status_code == 403, [x.status_code for x in r]
    assert "origin" in r[0].json()["detail"].lower()
    assert not (env.vault / env.plan).exists() and not env.marker.exists()


def test_hostile_referer_without_origin_fails_too(env, c):
    r = attack(c, env, {"Referer": EVIL + "/page.html"})
    assert len(r) == 1 and r[0].status_code == 403
    assert not (env.vault / env.plan).exists()


@pytest.mark.parametrize("origin", ["null", "http://testserver.evil.example", "http://testserver:8080",
                                    "https://testserver", "file://"])
def test_lookalike_and_opaque_origins_are_refused(env, c, origin):
    assert attack(c, env, {"Origin": origin})[0].status_code == 403
    assert not (env.vault / env.plan).exists()


def test_same_origin_runs_the_whole_flow(env, c):
    """The control: the identical steps from the app's own page work, so the refusal above is the guard."""
    r = attack(c, env, {"Origin": SAME})
    assert [x.status_code for x in r] == [200, 200, 200], [x.text[:200] for x in r]
    assert "id:: owned" in (env.vault / env.plan).read_text()
    assert env.marker.exists()


def test_same_origin_referer_fallback_works(env, c):
    r = attack(c, env, {"Referer": SAME + "/plan/P/x.md"})
    assert r[0].status_code == 200


def test_tailscale_serve_public_host_is_its_own_origin(env, c):
    """Tailscale Serve proxies the phone to loopback with the public Host (and X-Forwarded-Host)."""
    origin = "https://" + TS
    assert c.post("/api/create", json={"path": env.plan, "title": "G"},
                  headers={"Origin": origin, "Host": TS}).status_code == 200
    other = f"P/{uuid.uuid4().hex[:8]}.md"
    assert c.post("/api/create", json={"path": other, "title": "G"},
                  headers={"Origin": origin, "Host": "127.0.0.1:8470", "X-Forwarded-Host": TS,
                           "X-Forwarded-Proto": "https"}).status_code == 200
    # another service on the same tailnet name but a different port is a different origin
    evil = f"P/{uuid.uuid4().hex[:8]}.md"
    assert c.post("/api/create", json={"path": evil, "title": "G"},
                  headers={"Origin": "https://phone.example:8443", "Host": TS}).status_code == 403
    assert not (env.vault / evil).exists()


def test_host_without_port_matches_the_default_port_only(env, c):
    assert c.post("/api/create", json={"path": env.plan, "title": "G"},
                  headers={"Origin": "https://phone.example", "Host": "127.0.0.1:8470",
                           "X-Forwarded-Host": "phone.example", "X-Forwarded-Proto": "https"}).status_code == 200
    assert c.post("/api/create", json={"path": "P/b.md", "title": "G"},
                  headers={"Origin": "https://phone.example:8443", "Host": "127.0.0.1:8470",
                           "X-Forwarded-Host": "phone.example", "X-Forwarded-Proto": "https"}).status_code == 403


# ------------------------------------------------------------ content type --
def test_form_encoded_post_is_refused_even_from_the_same_origin(env, c):
    for ct in ("application/x-www-form-urlencoded", "multipart/form-data; boundary=x", "text/plain"):
        r = c.post("/api/create", headers={"Origin": SAME, "Content-Type": ct},
                   content=f'{{"path": "{env.plan}", "title": "G"}}')
        assert r.status_code == 415, (ct, r.status_code)
    r = c.post("/api/create", headers={"Origin": SAME}, data={"path": env.plan, "title": "G"})
    assert r.status_code == 415
    assert not (env.vault / env.plan).exists()


def test_json_with_charset_is_fine(env, c):
    r = c.post("/api/create", headers={"Origin": SAME, "Content-Type": "application/json; charset=utf-8"},
               content=f'{{"path": "{env.plan}", "title": "G"}}')
    assert r.status_code == 200


def test_put_and_delete_are_guarded_as_well(env, c):
    for m in ("PUT", "DELETE", "PATCH"):
        assert c.request(m, "/api/apply", headers={"Origin": EVIL}).status_code == 403


# -------------------------------------------------------------------- reads --
def test_reads_and_sse_stay_open_cross_origin(env, c):
    c.post("/api/create", json={"path": env.plan, "title": "G"})
    for url, params in (("/api/plans", None), ("/api/plan", {"path": env.plan}), ("/api/agent", None)):
        assert c.get(url, params=params, headers={"Origin": EVIL}).status_code == 200, url
    with c.stream("GET", "/api/events", params={"path": env.plan}, headers={"Origin": EVIL}) as r:
        assert r.status_code == 200 and r.headers["content-type"].startswith("text/event-stream")
        assert next(r.iter_lines()).startswith("event: hello")


# -------------------------------------------------------------------- token --
def test_loopback_needs_no_token_and_sets_no_cookie(env, c):
    assert c.post("/api/create", json={"path": env.plan, "title": "G"}).status_code == 200
    if api.WEB is not None:
        assert "plangraph_token" not in c.get("/").headers.get("set-cookie", "")


@pytest.mark.parametrize("host", ["0.0.0.0", "100.64.1.2", "::"])
def test_token_required_off_loopback(env, c, monkeypatch, host):
    monkeypatch.setenv("PLANGRAPH_HOST", host)
    monkeypatch.setenv("PLANGRAPH_TOKEN", "s3cret-token")
    hdr = {"Origin": SAME}
    assert c.post("/api/create", json={"path": env.plan, "title": "G"}, headers=hdr).status_code == 403
    assert c.post("/api/create", json={"path": env.plan, "title": "G"},
                  headers={**hdr, "X-Plangraph-Token": "wrong"}).status_code == 403
    assert not (env.vault / env.plan).exists()
    assert c.post("/api/create", json={"path": env.plan, "title": "G"},
                  headers={**hdr, "X-Plangraph-Token": "s3cret-token"}).status_code == 200
    # the token does not excuse a hostile origin
    assert c.post("/api/create", json={"path": "P/z.md", "title": "G"},
                  headers={"Origin": EVIL, "X-Plangraph-Token": "s3cret-token"}).status_code == 403
    # reads stay open
    assert c.get("/api/plan", params={"path": env.plan}).status_code == 200


def test_off_loopback_without_a_token_configured_refuses_writes(env, c, monkeypatch):
    monkeypatch.setenv("PLANGRAPH_HOST", "0.0.0.0")
    r = c.post("/api/create", json={"path": env.plan, "title": "G"}, headers={"Origin": SAME})
    assert r.status_code == 403 and "PLANGRAPH_TOKEN" in r.json()["detail"]
    assert not (env.vault / env.plan).exists()


@pytest.mark.skipif(api.WEB is None, reason="web UI not built")
def test_index_hands_the_token_to_the_web_app_in_a_same_site_cookie(env, c, monkeypatch):
    monkeypatch.setenv("PLANGRAPH_HOST", "0.0.0.0")
    monkeypatch.setenv("PLANGRAPH_TOKEN", "s3cret-token")
    for url in ("/", "/plan/P/x.md"):
        r = c.get(url)
        assert r.status_code == 200 and "text/html" in r.headers["content-type"]
        ck = r.headers["set-cookie"]
        assert "plangraph_token=s3cret-token" in ck and "samesite=strict" in ck.lower()
        assert "httponly" not in ck.lower()          # the web app reads it once and sends it as the header
    # the cookie alone (what a cross-site form would carry) is not the header
    c.cookies.set("plangraph_token", "s3cret-token")
    assert c.post("/api/create", json={"path": env.plan, "title": "G"}, headers={"Origin": SAME}).status_code == 403


def test_main_refuses_to_bind_off_loopback_without_a_token(monkeypatch):
    import uvicorn
    ran = []
    monkeypatch.setattr(uvicorn, "run", lambda *a, **k: ran.append(k))
    monkeypatch.setenv("PLANGRAPH_HOST", "0.0.0.0")
    monkeypatch.delenv("PLANGRAPH_TOKEN", raising=False)
    with pytest.raises(SystemExit):
        api.main()
    assert ran == []
    monkeypatch.setenv("PLANGRAPH_TOKEN", "t")
    api.main()
    assert ran and ran[0]["host"] == "0.0.0.0"


@pytest.mark.parametrize("site", ["cross-site", "same-site"])
def test_a_cross_site_fetch_metadata_is_refused_even_with_no_origin(env, c, site):
    """Sec-Fetch-Site is the browser's own word for where a request came from; no Origin/Referer is no excuse."""
    h = {"Content-Type": "application/json", "Sec-Fetch-Site": site}
    r = c.post("/api/create", headers=h, json={"path": env.plan, "title": "G"})
    assert r.status_code == 403 and "Sec-Fetch-Site" in r.json()["detail"]
    assert not (env.vault / env.plan).exists()


@pytest.mark.parametrize("site", ["same-origin", "none"])
def test_same_origin_fetch_metadata_still_writes(env, c, site):
    h = {"Content-Type": "application/json", "Sec-Fetch-Site": site}
    assert c.post("/api/create", headers=h, json={"path": env.plan, "title": "G"}).status_code == 200


@pytest.mark.parametrize("path", ["/api/create", "/api/apply", "/api/verify"])
def test_text_plain_cross_site_posts_are_refused(env, c, path):
    """The hole: a simple text/plain POST with a hostile Origin gets no preflight, so the server must refuse it."""
    r = c.post(path, content="{}", headers={"Origin": EVIL, "Content-Type": "text/plain"})
    assert r.status_code in (403, 415)
    assert not (env.vault / env.plan).exists()
