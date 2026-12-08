"""`plangraph see`: look at a plan's preview the way a phone and a desktop would, and write down what was measured.

``see`` serves the plan's ``preview:`` file from its repo on a temporary local port (or, with ``preview_root:``, serves
that sub-folder as ``/`` so an app's absolute ``/app.js`` resolves; ``preview_query:`` is appended to the URL), loads it in headless
Chromium at desktop 1440x900 and a Pixel-class phone (412x915 CSS px, scale 3, touch), saves a PNG of each and a
``facts.json``. ``accept:: screen: <check>`` lines are judged from those facts by ``judge``; verify.py calls
``check_lines`` once per verification, so the browser starts once however many screen lines a node has.

The plan's ``preview_query:`` is one for the whole plan, so sibling screen cards can't each open their own
screen; a node may therefore carry its own query on a ``screen:`` line — ``screen: no-page-errors ?screen=voice``
(``&screen=voice`` or bare ``screen=voice`` are read the same) — and that query is merged over the plan's
(same key, the node's wins). One node opens one screen, so its lines must agree with each other: a second
distinct query refuses the run (``check_lines``); the plan check that warns when a screen page has no owner
(``checks.validate_accept``) is the sibling card's work, not in this tree.

The browser part is ``see.mjs`` (Node + Playwright). If Node, Playwright or Chromium is missing, nothing here
pretends: ``see`` raises ``CouldNotRun`` and screen criteria report "could not run", which is not a pass.
"""
from __future__ import annotations

import functools
import http.server
import json
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
from pathlib import Path
from urllib.parse import urlsplit

MJS = Path(__file__).with_name("see.mjs")
RUN_TIMEOUT = 60           # seconds for the whole browser run
VIEWPORT_NAMES = ("desktop", "phone")
COVER_MIN = 0.98           # fills-viewport: share of the viewport the main element must cover
STRETCH_TOL = 0.02         # no-stretch: allowed aspect-ratio error
BAR_MAX = 0.02             # no-bars: widest uncovered band, as a share of the viewport side
CHECKS = ("fills-viewport", "no-stretch", "no-bars", "no-page-errors", "long-press-prevented", "element-visible")

_SUFFIX_RE = re.compile(r"\s+@(phone|desktop)\s*$", re.IGNORECASE)


class CouldNotRun(RuntimeError):
    """The browser side is unavailable or failed; nothing was measured."""


# ---------------------------------------------------------------- the browser run
_probe_cache: dict[str, str | None] = {}


def unavailable() -> str | None:
    """Why `see` cannot run here (no Node, no Playwright, no Chromium), or None when it can."""
    key = os.environ.get("PLANGRAPH_PW_ROOT", "")
    if key not in _probe_cache:
        _probe_cache[key] = _probe()
    return _probe_cache[key]


def _probe() -> str | None:
    node = shutil.which("node")
    if not node:
        return "Node.js is not installed"
    try:
        p = subprocess.run([node, str(MJS), "--probe"], capture_output=True, text=True, timeout=40)
    except (OSError, subprocess.SubprocessError) as e:
        return f"could not start Node: {e}"
    try:
        d = json.loads(p.stdout)
    except ValueError:
        return (p.stderr.strip().splitlines() or ["Node failed"])[-1]
    return None if d.get("ok") else str(d.get("error") or "the browser failed to start")


class _Quiet(http.server.SimpleHTTPRequestHandler):
    """Static files from one folder; dotfiles (.git, .env) are never served. 404s are remembered by URL."""

    missing: list | None = None      # set by serve_dir: the list that collects not-found request paths

    def log_message(self, format, *args):  # noqa: A002
        pass

    def send_error(self, code, *args, **kw):
        if code == 404 and self.missing is not None:
            path = urlsplit(self.path).path
            if path != "/favicon.ico" and path not in self.missing:     # browsers always ask for it; not the page's fault
                self.missing.append(path)
        super().send_error(code, *args, **kw)

    def do_GET(self):
        if any(p.startswith(".") for p in urlsplit(self.path).path.split("/") if p):
            return self.send_error(404)
        super().do_GET()

    do_HEAD = do_GET


class serve_dir:
    """Context manager: serve `root` on a free 127.0.0.1 port; yields the base URL; stops on exit."""

    def __init__(self, root: str):
        self.root = root
        self.not_found: list[str] = []      # request paths that answered 404 (filled while serving)

    def __enter__(self) -> str:
        handler = type("_Handler", (_Quiet,), {"missing": self.not_found})
        h = functools.partial(handler, directory=self.root)
        self.srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), h)
        self.thread = threading.Thread(target=self.srv.serve_forever, daemon=True)
        self.thread.start()
        return f"http://127.0.0.1:{self.srv.server_address[1]}/"

    def __exit__(self, *exc):
        self.srv.shutdown()
        self.srv.server_close()
        self.thread.join(5)


def serve_base(root: str, preview_root: str = "") -> Path:
    """The folder served as `/`: the repo itself, or its `preview_root` sub-folder. Same escape and hidden-file
    rules as the preview file. Raises ValueError saying what is wrong."""
    base = Path(root).resolve()
    pr = (preview_root or "").strip().strip("/")
    if not pr or pr == ".":
        return base
    d = (base / pr).resolve()
    if base not in d.parents or any(p.startswith(".") for p in d.relative_to(base).parts):
        raise ValueError(f"preview_root: {preview_root} is outside the repo or a hidden folder")
    if not d.is_dir():
        raise ValueError(f"preview_root: {preview_root} is not a folder in {base}")
    return d


def preview_target(root: str, entry: str, preview_root: str = "") -> str:
    """The preview file's path inside the served folder (relative), or raise ValueError saying what is wrong.

    With `preview_root` the path is relative to that folder; a path that starts with the folder's own name
    (`preview: web/index.html` plus `preview_root: web`) is accepted too, so existing plans keep working."""
    entry = (entry or "").strip()
    if not entry:
        raise ValueError("this plan has no preview: line in its frontmatter, so there is nothing to look at")
    base = serve_base(root, preview_root)
    f = (base / entry).resolve()
    if not f.exists() and (preview_root or "").strip().strip("/") not in ("", "."):
        alt = (Path(root).resolve() / entry).resolve()
        if alt.exists() and (alt == base or base in alt.parents):     # preview: web/index.html with preview_root: web
            f = alt
    if f.is_dir():
        f = f / "index.html"
    if base not in f.parents or any(p.startswith(".") for p in f.relative_to(base).parts):
        raise ValueError(f"preview: {entry} is outside the {'preview_root' if base != Path(root).resolve() else 'repo'} or a hidden file")
    if not f.is_file():
        raise ValueError(f"preview: {entry} does not exist in {base}")
    return f.relative_to(base).as_posix()


def query_of(preview_query: str = "") -> str:
    """`fixtures=1` or `?fixtures=1` -> `?fixtures=1`; empty stays empty."""
    q = (preview_query or "").strip()
    if not q:
        return ""
    if q[0] in "?#":
        return q
    return "?" + q.lstrip("&")


# ---------------------------------------------------------------- per-line queries
_BARE_QV_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_.-]*=[^?\s]+$")


def _query_params(q: str) -> dict:
    """`?a=1&b=2` / `&a=1&b=2` / `a=1&b=2` -> `{"a": "1", "b": "2"}` in order; empty -> `{}`.

    A value may contain `=` (it is cut at the first one only)."""
    out: dict = {}
    for part in (q or "").strip().lstrip("?&").split("&"):
        k, _, v = part.strip().partition("=")
        k = k.strip()
        if k:
            out[k] = v.strip()
    return out


def _render(d: dict) -> str:
    return ("?" + "&".join(f"{k}={v}" for k, v in d.items())) if d else ""


def merge_query(base: str = "", extra: str = "") -> str:
    """A node's preview query merged over the plan's: same key, the node's wins.

    ``merge_query("fixtures=1", "?screen=voice")`` is ``?fixtures=1&screen=voice``;
    ``merge_query("?screen=home", "?screen=voice")`` is ``?screen=voice``."""
    d = _query_params(base)
    d.update(_query_params(extra))
    return _render(d)


def _split_query(rest: str) -> tuple:
    """A check argument split into (argument, query): ``#score ?screen=voice`` ->
    (``#score``, ``?screen=voice``).

    A query token starts with ``?`` or ``&`` or is a bare ``key=value``; everything else stays
    in the argument, so ``element-visible [data-x=1]`` keeps its attribute selector."""
    sel: list = []
    d: dict = {}
    for t in (rest or "").split():
        if t.startswith(("?", "&")) or _BARE_QV_RE.match(t):
            d.update(_query_params(t))
        else:
            sel.append(t)
    return " ".join(sel), _render(d)


def query_of_line(line: str) -> str:
    """The preview query carried by one `screen:` line (`?k=v&...` form, `""` when it carries none).

    `no-page-errors ?screen=voice` — `&screen=voice` and bare `screen=voice` read the same, so a
    node opens its own screen without touching the plan-wide `preview_query:`."""
    _name, rest, _which = parse_check(line)
    return _split_query(rest)[1]


def line_queries(lines) -> list:
    """The distinct preview queries a node's `screen:` lines carry (`[]` when they carry none).

    Two lines with the same query (however spelled) count as one: one node opens one screen."""
    out: list = []
    for l in lines or []:
        q = query_of_line(l)
        if q and q not in out:
            out.append(q)
    return out


def see(root: str, entry: str, out: str | None = None, *, selectors=(), tap: bool = False,
        timeout: float = RUN_TIMEOUT, preview_root: str = "", preview_query: str = "") -> dict:
    """Serve `entry` from `root` (or from its `preview_root` sub-folder as `/`), screenshot it at desktop and
    phone size and measure it. `preview_query` (e.g. `?fixtures=1`) is appended to the page URL.

    Writes desktop.png, phone.png and facts.json into `out` (a new temp dir by default). Returns the facts
    (also saved as facts.json) with an ``out`` key and ``notFound``: the URL paths the page asked for that
    answered 404 (a broken preview says why). Raises ValueError for a bad preview, CouldNotRun when the
    browser side is unavailable or fails."""
    rel = preview_target(root, entry, preview_root)
    base_dir = str(serve_base(root, preview_root))
    query = query_of(preview_query)
    why = unavailable()
    if why:
        raise CouldNotRun(why)
    out = os.path.abspath(out) if out else tempfile.mkdtemp(prefix="plangraph-see-", dir=os.environ.get("TMPDIR") or None)
    os.makedirs(out, exist_ok=True)
    t0 = time.monotonic()
    srv = serve_dir(base_dir)
    with srv as base:
        cmd = ["node", str(MJS), base + rel + query, "--out", out]
        for s in selectors:
            cmd += ["--selector", s]
        if tap:
            cmd.append("--tap")
        try:
            p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, stdin=subprocess.DEVNULL)
        except subprocess.TimeoutExpired:
            raise CouldNotRun(f"the browser took longer than {timeout:g}s") from None
        except OSError as e:
            raise CouldNotRun(f"could not start Node: {e}") from None
    try:
        facts = json.loads(p.stdout)
    except ValueError:
        raise CouldNotRun((p.stderr.strip().splitlines() or ["the browser printed nothing"])[-1]) from None
    if not facts.get("ok"):
        raise CouldNotRun(str(facts.get("error") or "the browser failed"))
    facts.update(preview=rel, out=out, seconds=round(time.monotonic() - t0, 1), notFound=list(srv.not_found))
    if preview_root:
        facts["previewRoot"] = str(preview_root)
    if query:
        facts["previewQuery"] = query
    with open(os.path.join(out, "facts.json"), "w") as fh:
        json.dump(facts, fh, indent=1)
    return facts


# ---------------------------------------------------------------- the checks
def parse_check(arg: str) -> tuple[str, str, tuple[str, ...]]:
    """`element-visible #hud @phone` -> ("element-visible", "#hud", ("phone",)); no suffix means both."""
    arg = (arg or "").strip()
    m = _SUFFIX_RE.search(arg)
    which = (m.group(1).lower(),) if m else VIEWPORT_NAMES
    if m:
        arg = arg[:m.start()]
    name, _, rest = arg.partition(" ")
    return name.strip().lower(), rest.strip(), which


def selectors_of(args) -> list[str]:
    """The selectors the checks need measured, so one browser run answers them all (queries stripped)."""
    out: list[str] = []
    for a in args:
        name, rest, _ = parse_check(a)
        if name != "element-visible":
            continue
        rest = _split_query(rest)[0]
        if rest and rest not in out:
            out.append(rest)
    return out


def _pct(x: float) -> str:
    return f"{x * 100:.1f}".rstrip("0").rstrip(".") + "%"


def _size(b: dict) -> str:
    return f"{b['w']:.0f}x{b['h']:.0f}"


def _what(v: dict) -> str:
    m = v["main"]
    return f"the {m['tag']}" + (f" #{m['id']}" if m.get("id") else "")


def _cover(v: dict) -> float:
    b, vw, vh = v["main"]["box"], v["viewport"]["w"], v["viewport"]["h"]
    w = max(0.0, min(b["x"] + b["w"], vw) - max(b["x"], 0))
    h = max(0.0, min(b["y"] + b["h"], vh) - max(b["y"], 0))
    return w * h / (vw * vh)


def _one(name: str, rest: str, v: dict) -> tuple[bool, str]:
    """Judge one check on one viewport's facts: (passed, plain-words reason)."""
    vp = v["viewport"]
    screen = f"{vp['w']}x{vp['h']}"
    m = v.get("main")
    if name == "no-page-errors":
        errs = v["errors"]["page"] + v["errors"]["console"]
        if not errs:
            return True, "no page or console errors"
        return False, f"{len(errs)} page or console error{'s' * (len(errs) != 1)}, expected none; first: {errs[0][:160]}"
    if name == "element-visible":
        if not rest:
            return False, "element-visible needs a CSS selector, like `screen: element-visible #score`"
        s = (v.get("selectors") or {}).get(rest)
        if s is None:
            return False, f"{rest} was not measured"
        if s.get("error"):
            return False, f"{rest} is {s['error']}"
        if s["visible"]:
            return True, f"{rest} is visible"
        if not s["found"]:
            return False, f"{rest} is not on the page (0 matches), expected it to be visible"
        if s.get("coveredBy"):
            return False, f"{rest} is on the page but covered by {s['coveredBy']} on a {screen} screen, expected it to be visible"
        return False, f"{rest} is on the page ({s['found']} match{'es' * (s['found'] != 1)}) but not visible on a {screen} screen (it may be display:none, empty, or off the page)"
    if m is None:
        return False, "nothing on the page to measure (no canvas or visible element)"
    if name == "fills-viewport":
        c = _cover(v)
        ok = c >= COVER_MIN
        return ok, (f"{_what(v)} covers {_pct(c)} of the {screen} screen" if ok else
                    f"{_what(v)} is {_size(m['box'])} and covers {_pct(c)} of the {screen} screen, expected at least {_pct(COVER_MIN)}")
    if name == "no-stretch":
        i, s = m.get("intrinsic"), m["shown"]
        if not i or not i["w"] or not i["h"]:
            if m["tag"] not in ("canvas", "img", "video"):
                return True, f"not applicable: the page has no canvas or image to measure ({_what(v)} is the biggest thing on it)"
            return False, f"could not measure: {_what(v)} has no intrinsic size to compare against yet (an image that has not loaded?)"
        want, got = i["w"] / i["h"], s["w"] / s["h"] if s["h"] else 0.0
        err = abs(got / want - 1)
        ok = err <= STRETCH_TOL
        return ok, (f"shown at aspect {got:.3f}, intrinsic {want:.3f}" if ok else
                    f"{_what(v)} is drawn {_size(s)} (aspect {got:.3f}) from {i['w']}x{i['h']} (aspect {want:.3f}): "
                    f"{err * 100:.1f}% stretched, expected within {STRETCH_TOL * 100:.0f}%")
    if name == "no-bars":
        s, w, h = m["shown"], vp["w"], vp["h"]
        gaps = {"top": max(0.0, s["y"]) / h, "bottom": max(0.0, h - s["y"] - s["h"]) / h,
                "left": max(0.0, s["x"]) / w, "right": max(0.0, w - s["x"] - s["w"]) / w}
        bad = {k: g for k, g in gaps.items() if g > BAR_MAX}
        if not bad:
            return True, "no uncovered band at any edge"
        worst = ", ".join(f"{k} {_pct(g)} of the {'height' if k in ('top', 'bottom') else 'width'}" for k, g in bad.items())
        return False, f"{_what(v)} leaves empty bands on the {screen} screen ({worst}), expected at most {_pct(BAR_MAX)} at each edge"
    if name == "long-press-prevented":
        css, prevented = m["css"], m["contextmenuPrevented"]
        problems = []
        if not prevented:
            problems.append("a long-press menu event (contextmenu) on it is not cancelled")
        if css.get("userSelect") != "none":
            problems.append(f"user-select is {css.get('userSelect') or 'unset'}, expected none")
        if problems:
            return False, f"{_what(v)}: " + "; ".join(problems)
        return True, "contextmenu is cancelled and user-select is none"
    raise AssertionError(name)


def judge(arg: str, facts: dict) -> tuple[bool, str]:
    """Judge one `screen:` check (e.g. `no-bars @phone`) from `see` facts: (passed, message).

    The message names the measured value and what was expected; for several viewports each failing one is listed."""
    name, rest, which = parse_check(arg)
    rest = _split_query(rest)[0]      # a `?screen=voice` query is not part of the selector
    if name not in CHECKS:
        return False, f"unknown screen check '{name or arg}'; known checks: " + ", ".join(CHECKS)
    views = facts.get("viewports") or {}
    fails, oks = [], []
    for w in which:
        v = views.get(w)
        if v is None:
            fails.append(f"{w}: no measurements")
            continue
        ok, msg = _one(name, rest, v)
        (oks if ok else fails).append(f"{w}: {msg}")
    msg = "; ".join(fails or oks)
    if fails and facts.get("notFound"):
        msg += "; the preview asked for files that 404ed: " + ", ".join(facts["notFound"][:8])
    return (not fails), msg


def check_lines(root: str | None, entry: str, args, out: str | None = None, *, timeout: float = RUN_TIMEOUT,
                preview_root: str = "", preview_query: str = "") -> tuple[list, dict | None]:
    """Judge many `screen:` checks with one browser run: ([(passed, message), ...], facts or None).

    A node may carry its own preview query on its `screen:` lines (see `query_of_line`); it is
    merged over `preview_query` (same key, the node's wins) and one run takes the merged URL.
    One node opens one screen: lines that disagree on the query refuse the run — every line fails
    with the disagreement, the browser never starts.

    Unknown check names fail without starting the browser; a missing preview or an unavailable
    browser fails every check with a message (an unrun check is never a pass)."""
    args = list(args)
    qs = line_queries(args)
    if len(qs) > 1:
        msg = (f"one task opens one screen: its screen: lines disagree on the preview query "
               f"({', '.join(qs)}); give each screen its own task")
        return [(False, msg)] * len(args), None
    query = merge_query(preview_query, qs[0]) if qs else preview_query
    known = [a for a in args if parse_check(a)[0] in CHECKS]
    facts = None
    why = None
    if known:
        try:
            if not root or not os.path.isdir(root):
                raise ValueError(f"no usable workspace (got {root!r}); set workspace: or repo: in the plan")
            facts = see(root, entry, out, selectors=selectors_of(known), timeout=timeout,
                        preview_root=preview_root, preview_query=query)
        except ValueError as e:
            why = str(e)
        except CouldNotRun as e:
            why = f"could not run: {e}"
    res = []
    for a in args:
        if parse_check(a)[0] not in CHECKS:
            res.append(judge(a, {}))
        elif facts is None:
            res.append((False, why or "could not run"))
        else:
            res.append(judge(a, facts))
    return res, facts


# ---------------------------------------------------------------- the CLI command
def summary(facts: dict) -> str:
    """Paths plus one line of measured facts per viewport."""
    lines = [f"preview {facts['preview']}{facts.get('previewQuery', '')} looked at in {facts['seconds']}s"
             + (f" (serving {facts['previewRoot']} as /)" if facts.get("previewRoot") else ""),
             f"facts:   {facts['out']}/facts.json"]
    if facts.get("notFound"):
        lines.append("404:     " + ", ".join(facts["notFound"]))
    for n in VIEWPORT_NAMES:
        v = facts["viewports"][n]
        vp, m = v["viewport"], v["main"]
        errs = len(v["errors"]["page"]) + len(v["errors"]["console"])
        body = "nothing to measure" if m is None else (
            f"{_what(v)} {_size(m['box'])} at ({m['box']['x']:.0f},{m['box']['y']:.0f})"
            + (f", intrinsic {m['intrinsic']['w']}x{m['intrinsic']['h']}" if m.get("intrinsic") else "")
            + f", contextmenu {'cancelled' if m['contextmenuPrevented'] else 'not cancelled'}")
        lines.append(f"{n:8} {facts['out']}/{n}.png  {vp['w']}x{vp['h']} @{vp['dpr']:g}x; {body}; "
                     f"page scroll {v['scroll']['w']}x{v['scroll']['h']}; {errs} error{'s' * (errs != 1)}")
    return "\n".join(lines)


def command(plan_path: str, node: str | None = None, out: str | None = None) -> tuple[str, int]:
    """`plangraph see <plan> [--node id] [--out dir]`: (text, exit code). With --node, the node's
    `screen:` accept lines are judged from the same run and a failing line makes the exit code 1."""
    from . import service as svc
    from .model import load_plan
    from .verify import _resolve_workspace, parse_accept
    plan = load_plan(svc.VAULT, svc._safe_rel(plan_path))
    root = _resolve_workspace(plan.meta, None)
    entry = str(plan.meta.get("preview") or "")
    proot, pquery = str(plan.meta.get("preview_root") or ""), str(plan.meta.get("preview_query") or "")
    lines = []
    if node:
        n = plan.nodes.get(node)
        if n is None:
            return f"ERROR: no task {node}", 1
        lines = [c.target for c in parse_accept(n.fl("accept")) if c.kind == "screen"]
    qs = line_queries(lines)
    if len(qs) > 1:
        return ("ERROR: one task opens one screen: its screen: lines disagree on the preview query "
                + f"({', '.join(qs)}); give each screen its own task"), 1
    if qs:                                    # the node's own screen, over the plan's query
        pquery = merge_query(pquery, qs[0])
    if not root or not os.path.isdir(root):
        return f"ERROR: no usable workspace (got {root!r}); set repo: in the plan", 1
    try:
        facts = see(root, entry, out, selectors=selectors_of(lines), preview_root=proot, preview_query=pquery)
    except (ValueError, CouldNotRun) as e:
        return f"ERROR: {e}", 1
    text, code = [summary(facts)], 0
    for chk, (ok, msg) in zip(lines, [judge(c, facts) for c in lines]):
        text.append(f"{'PASS' if ok else 'FAIL'} screen: {chk}\n      {msg}")
        code |= not ok
    return "\n".join(text), code
