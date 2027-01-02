"""Sharing a plan with another person: putting one on the repository's `plan` branch, and opening one shared.

`share(rel)` takes a plan that lives in the plans folder, checks that it can be one shared file, moves this
machine's own values (the frontmatter keys in `localnotes.META_KEYS`, and `card::` and `worktree::` lines on
nodes) into the local notes, and pushes the stripped text as the only file of a new, parentless `plan`
branch on its repository's `origin`. The branch starts empty and holds only `PLAN.md`, so no code is on it
and no CI runs. `owner:: you` means nothing to two people, so it is taken out of the shared text and the
open tasks that said it are listed back to the person. A repository
whose `plan` branch already exists is never overwritten: the person is told and offered `open_shared`. A
plan that continues in sub-plans through `plan::`, or that puts a `repo::` line on a section or task
naming a folder on one person's machine, is refused by name.

`open_shared(repo_url_or_slug, checkout="")` registers the plan as `Shared/<repo>.md` in the plans folder,
copies `PLAN.md` from the `plan` branch into it, and sets this machine's local `repo` to the checkout: the
one given, else a clone under Settings' code folder whose `origin` matches the shared repository, else
empty so the result asks for the path. A plan opened this way starts with local `autonomy: off`, so
opening someone else's plan never starts building.

Every failure a person reads is an `ops.OpError` with plain words. Tests use a bare repository in a temp
folder and never touch the network.
"""
from __future__ import annotations

import os
import re
import threading
from pathlib import Path

from . import localnotes, model, ops, settings, shared

# owner:: values that mean "the person reading this machine", not a person both of them know
_OWNER_SELF = re.compile(r"^(you|me|owner)$", re.IGNORECASE)
_CLOSED = ("done", "dropped")
# owner/repo, as typed on a terminal
_SLUG = re.compile(r"^[A-Za-z0-9][A-Za-z0-9.-]*/[A-Za-z0-9._-]+$")


# ------------------------------------------------------------------ repositories and names

def _norm_remote(url: str) -> str:
    """A remote url without a trailing slash or `.git`, as shared.py compares them."""
    return shared._norm_url(url)


def _repo_key(url: str) -> str:
    """A remote url reduced to what says which repository it is, so two spellings compare equal.

    A local path compares as a resolved path. A url compares as host/owner/repo without scheme, user,
    port or `.git`, ignoring case the way GitHub names do.
    """
    u = str(url or "").strip()
    if not u:
        return ""
    if u.startswith("file://"):
        u = u[len("file://"):]
    if u.startswith(("/", "~", ".")) or re.match(r"^[A-Za-z]:[\\/]", u):
        try:
            return str(Path(u).expanduser().resolve())
        except OSError:
            return _norm_remote(u)
    u = u.rstrip("/")
    if u.endswith(".git"):
        u = u[:-4]
    if "://" not in u:
        m = re.match(r"^(?:[^@/]+@)?([^:/]+):(.+)$", u)
        if m:
            u = f"{m.group(1)}/{m.group(2)}"
    else:
        m = re.match(r"^[A-Za-z][A-Za-z0-9+.-]*://(?:[^@/]+@)?([^/:]+)(?::\d+)?/(.*)$", u)
        if m:
            u = f"{m.group(1)}/{m.group(2)}"
    return u.strip("/").lower()


_USERINFO_RE = re.compile(r"(https?://)[^/\s@]+@", re.IGNORECASE)
# keep the ssh user name (git@, user@) but never its password
_SSH_PASSWORD_RE = re.compile(r"((?:ssh|git\+ssh)://[^/\s@:]+):[^/\s@]+@", re.IGNORECASE)


def _scrub(text: str) -> str:
    """Take any user name and token out of http(s) urls, and any password out of ssh urls, in a message
    or a printed value."""
    out = _USERINFO_RE.sub(r"\1", str(text or ""))
    return _SSH_PASSWORD_RE.sub(r"\1@", out)


def _open_target(url: str) -> str:
    """What the other person types after `plangraph open`: `owner/repo` for GitHub, else the url itself.

    User name and token are never part of a target printed for the other person: an http(s) url is shown
    without its user info, and an ssh url without its password.
    """
    u = str(url or "").strip()
    bare = u[len("file://"):] if u.startswith("file://") else u
    if bare.startswith(("/", "~", ".")):
        return u
    scheme = netloc = host = path = ""
    if "://" in bare:
        m = re.match(r"^([A-Za-z][A-Za-z0-9+.-]*)://((?:[^@/]+@)?[^/:]+(?::\d+)?)(/.*)?$", bare)
        if m:
            scheme, netloc, path = m.group(1), m.group(2), m.group(3) or ""
            host = netloc.rsplit("@", 1)[-1].split(":", 1)[0]
    else:
        m = re.match(r"^(?:[^@/]+@)?([^:/]+):(.+)$", bare)
        if m:
            host, path = m.group(1), m.group(2)
    if host.lower() == "github.com":
        p = path.strip("/")
        if p.endswith(".git"):
            p = p[:-4]
        parts = [q for q in p.split("/") if q]
        if len(parts) == 2:
            return "/".join(parts)
    if scheme.lower() in ("http", "https") and "@" in netloc:
        return f"{scheme}://{netloc.rsplit('@', 1)[-1]}{path}"
    return _scrub(u)


def _repo_name(url: str) -> str:
    """The repository's own name, safe as one file name: `owner/repo`, a url or a local path -> `repo`."""
    u = str(url or "").strip().rstrip("/")
    if u.startswith("file://"):
        u = u[len("file://"):]
    if u.endswith(".git"):
        u = u[:-4]
    if "://" in u:
        tail = u.rsplit("/", 1)[-1]
    elif "@" in u and ":" in u and not u.startswith(("/", "~", ".")):
        tail = u.rsplit(":", 1)[-1].rsplit("/", 1)[-1]
    else:
        tail = Path(u).name
    name = re.sub(r"[^A-Za-z0-9._-]+", "-", tail).strip(".-")
    return name or "shared"


def _resolve_input(repo_url_or_slug: str) -> tuple[str, str]:
    """The repository url to register and the name to show and to type again: (url, target)."""
    raw = str(repo_url_or_slug or "").strip()
    if not raw:
        raise ops.OpError("Give the repository to open, like owner/repo or its url.")
    if _SLUG.match(raw) and not raw.startswith(("/", "~", ".")):
        return f"https://github.com/{raw}", raw
    if raw.startswith(("/", "~", ".")) or Path(raw).expanduser().exists():
        p = Path(raw).expanduser()
        url = str(p.resolve()) if p.exists() else str(p)
        return url, _open_target(url)
    if "://" not in raw and not re.match(r"^[^@/\s]+@[^:/\s]+:.+$", raw):
        raise ops.OpError(f"That isn't a repository to open: {raw}. Use owner/repo or a repository url.")
    return raw, _open_target(raw)


def _repos_root() -> Path:
    from . import intake
    return intake.repos_root()


def _find_clone(url: str) -> Path | None:
    """A clone under Settings' code folder whose origin is this repository, or None."""
    key = _repo_key(url)
    if not key:
        return None
    try:
        root = _repos_root().resolve()
    except OSError:
        return None
    if not root.is_dir():
        return None

    def scan(folder: Path, depth: int) -> Path | None:
        try:
            kids = sorted((p for p in folder.iterdir()
                           if p.is_dir() and not p.name.startswith(".") and p.name not in ("node_modules", "__pycache__")),
                          key=lambda p: p.name)
        except OSError:
            return None
        for c in kids:
            if (c / ".git").exists():
                remote = shared._remote_url(c)
                if remote and _repo_key(remote) == key:
                    return c
                continue
            if depth > 0:
                hit = scan(c, depth - 1)
                if hit is not None:
                    return hit
        return None

    return scan(root, 2)


def _register_slug(rel: str, url: str, slug: str, checkout: str) -> shared.Shared:
    """Register a plan opened as `owner/repo`. The way this machine's own clone reaches the repository comes
    first, then https, then ssh, so a person signed in only one way never has to know which one a slug means.
    When none works, what https answered is the one shown."""
    urls = [url, f"git@github.com:{slug.removesuffix('.git')}.git"]
    if checkout:
        mine = shared._remote_url(Path(checkout))
        if mine and _repo_key(mine) == _repo_key(url):
            urls = [mine] + [u for u in urls if u != mine]
    failed: dict[str, shared.Offline] = {}
    for u in urls:
        try:
            return shared.register(rel, u)
        except shared.Offline as e:
            failed[u] = e
            if "refused the login" not in str(e):
                break                                 # no answer at all: another login won't help
    raise failed.get(url) or next(iter(failed.values()))


# ------------------------------------------------------------------ plain errors

def _plain(exc: shared.Offline, what: str) -> ops.OpError:
    """The offline sentence for sharing or opening, keeping git's detail after the first sentence."""
    text = str(exc)
    first, sep, rest = text.partition(". ")
    if "login" in first.lower():
        base = f"GitHub refused the login, so the plan wasn't {what}"
    else:
        base = f"GitHub can't be reached, so the plan wasn't {what}"
    return ops.OpError(_scrub(base + (". " + rest if rest else ".")))


def _branch_exists(target: str) -> ops.OpError:
    target = _scrub(target)
    return ops.OpError(
        f"The repository at {target} already has a plan branch, so this plan wasn't shared. "
        f"Open it instead: plangraph open {target}")


# ------------------------------------------------------------------ share

def _refuse_unsupported(rel: str, plan: model.Plan) -> None:
    """Refuse a plan 0.5 can't share: sub-plans through plan::, or a repo:: line on a section or task."""
    subs = [f"{n.title} ({n.id})" for n in plan.nodes.values() if n.f("plan").strip()]
    if subs:
        raise ops.OpError(
            f"'{rel}' continues in sub-plans through plan:: ({', '.join(subs)}), and a shared plan has to be "
            "one file. Fold those sub-plans into the plan before sharing.")
    repos = [f"{n.title} ({n.id})" for n in plan.nodes.values() if n.f("repo").strip()]
    if repos:
        raise ops.OpError(
            f"'{rel}' has a repo:: line naming a folder on this computer in {', '.join(repos)}. "
            "The other person doesn't have that folder, so remove those repo:: lines before sharing.")


def _prepare(text: str, plan: model.Plan) -> tuple[str, dict, list[dict]]:
    """Take this machine's keys out of the plan text: (shared_text, notes, open tasks that said owner:: you).

    The frontmatter keys in localnotes.META_KEYS and each node's card:: and worktree:: lines go to the notes.
    `owner:: you` means "whoever is reading this machine", so it is taken out of the shared text everywhere
    and the open tasks that said it are listed back to the person. Every other line is kept exactly as written.
    """
    # Shared text and the local file are always LF, so a CRLF plan isn't pushed as LF and written back as CRLF,
    # which the next pull would see as a hand edit.
    text = str(text).replace("\r\n", "\n")
    lines = text.split("\n")
    drop: set[int] = set()
    notes: dict = {"meta": {}, "nodes": {}}
    end = None

    if lines and lines[0].strip() == "---":
        end = next((i for i in range(1, len(lines)) if lines[i].strip() == "---"), None)
        if end is not None:
            for i in range(1, end):
                m = re.match(r"^([A-Za-z_][\w-]*):\s*(.*)$", lines[i])
                if not m:
                    continue
                key, val = m.group(1), m.group(2).strip()
                if len(val) >= 2 and val[0] == val[-1] and val[0] in "\"'":
                    val = val[1:-1]
                if key in localnotes.META_KEYS:
                    drop.add(i)
                    if val:
                        notes["meta"][key] = val

    owner_you: list[dict] = []
    for node in plan.nodes.values():
        if node.file != plan.path:
            continue
        for key in localnotes.NODE_KEYS:
            for ln in node.field_lines.get(key, []):
                drop.add(ln)
            val = node.f(key).strip()
            if val:
                notes["nodes"].setdefault(node.id, {})[key] = val
        flagged = False
        for ln, val in zip(node.field_lines.get("owner", []), node.fl("owner")):
            if _OWNER_SELF.match(str(val).strip()):
                drop.add(ln)
                if node.status not in _CLOSED:
                    flagged = True
        if flagged:
            owner_you.append({"id": node.id, "title": node.title})

    if end and _needs_pull_requests(plan):
        lines[end] = "land: pr\n---"
    shared_text = "\n".join(line for i, line in enumerate(lines) if i not in drop)
    return shared_text, notes, owner_you


def _needs_pull_requests(plan: model.Plan) -> bool:
    """True when a plan being shared has to say `land: pr`: its tasks land on a branch, it doesn't say how, and
    the repository is on GitHub. Without it a finished task is merged on one computer only, while the plan tells
    both people it is done."""
    from .cifix import slug_of
    repo = str(plan.meta.get("repo") or "").strip()
    return (not str(plan.meta.get("land") or "").strip()
            and str(plan.meta.get("workspace") or "").strip().startswith("worktrees:")
            and bool(repo) and bool(slug_of(str(Path(repo).expanduser()))))


def _plan_rel(vault: Path, typed: str) -> tuple[str, Path]:
    """The plan's canonical path inside the plans folder: (rel, file), from a path as a person typed it.

    `./Projects/App.md`, `Projects//App.md` and an absolute path inside the folder all reduce to
    `Projects/App.md`, the one name the record, the local notes and the rest of plangraph read. A path
    outside the plans folder, including a symlink pointing out of it, is refused before anything is pushed.
    """
    cand = Path(typed).expanduser()
    if not cand.is_absolute():
        cand = vault / cand
    try:
        inside = cand.resolve().relative_to(vault.resolve())
    except (ValueError, OSError):
        raise ops.OpError(
            f"'{typed}' is outside the plans folder at {vault}, so it wasn't shared. "
            "Share a plan from the plans folder.") from None
    rel = inside.as_posix()
    if not rel or rel == ".":
        raise ops.OpError(f"'{typed}' is the plans folder itself, not a plan file, so it wasn't shared.")
    return rel, vault / rel


def _push_new_branch(repo: Path, text: str, message: str, target: str) -> bool:
    """Push `text` as PLAN.md alone on a new, parentless `plan` branch of `repo`'s origin.

    Returns True when the branch was created. When the remote already has a `plan` branch, returns False if
    that branch holds exactly this text, so a re-run after a failed setup can finish without pushing again;
    otherwise refuses with `_branch_exists`. Never forces: a branch created between the check and the push
    is refused by git and reported the same way.
    """
    p = shared._run(["git", "-C", str(repo), "ls-remote", "--quiet", "--heads", "origin",
                     f"refs/heads/{shared.BRANCH}"])
    if p.returncode != 0:
        raise shared._error("ls-remote", p)
    if shared._text(p.stdout).strip():
        p = shared._run(["git", "-C", str(repo), "fetch", "--quiet", "--no-tags", "origin",
                         f"refs/heads/{shared.BRANCH}"])
        if p.returncode == 0:
            existing = ""
            p = shared._run(["git", "-C", str(repo), "cat-file", "-p", f"FETCH_HEAD:{shared.FILE}"])
            if p.returncode == 0:
                existing = shared._text(p.stdout)
            if existing == text:
                return False
            raise _branch_exists(target)
        low = (shared._text(p.stderr) + shared._text(p.stdout)).lower()
        if "couldn't find remote ref" not in low and "not our ref" not in low:
            raise shared._error("fetch", p)
        # The branch vanished between ls-remote and fetch; try to create it below.

    p = shared._run(["git", "-C", str(repo), "hash-object", "-w", "--stdin"], input=text)
    if p.returncode != 0:
        raise RuntimeError(f"git hash-object failed: {shared._detail(p)}")
    blob = shared._text(p.stdout).strip()
    p = shared._run(["git", "-C", str(repo), "rev-parse", "--absolute-git-dir"])
    if p.returncode != 0:
        raise RuntimeError(f"git rev-parse failed: {shared._detail(p)}")
    gitdir = Path(shared._text(p.stdout).strip())
    index = gitdir / f"pg-share-{os.getpid()}-{threading.get_ident()}"
    env = {"GIT_INDEX_FILE": str(index)}
    try:
        for args in (["read-tree", "--empty"],
                     ["update-index", "--add", "--cacheinfo", f"100644,{blob},{shared.FILE}"]):
            p = shared._run(["git", "-C", str(repo), *args], env_extra=env)
            if p.returncode != 0:
                raise RuntimeError(f"git {args[0]} failed: {shared._detail(p)}")
        p = shared._run(["git", "-C", str(repo), "write-tree"], env_extra=env)
        if p.returncode != 0:
            raise RuntimeError(f"git write-tree failed: {shared._detail(p)}")
        tree = shared._text(p.stdout).strip()
    finally:
        try:
            index.unlink()
        except OSError:
            pass

    ident = shared._identity(repo)
    p = shared._run(["git", "-C", str(repo), *ident, "commit-tree", tree, "-m", message], input="")
    if p.returncode != 0:
        raise RuntimeError(f"git commit-tree failed: {shared._detail(p)}")
    commit = shared._text(p.stdout).strip()

    p = shared._run(["git", "-C", str(repo), "push", "--quiet", "origin",
                     f"{commit}:refs/heads/{shared.BRANCH}"])
    if p.returncode == 0:
        return True
    low = (shared._text(p.stderr) + shared._text(p.stdout)).lower()
    if any(m in low for m in shared._RACE_MARKERS) or shared._RACE_LOCK_RE.search(low) or "already exists" in low:
        raise _branch_exists(target)
    raise shared._error("push", p)


def _finish_failed(target: str, rel: str, created: bool, exc: Exception) -> ops.OpError:
    """The error when the plan branch holds the plan but this machine couldn't record it as shared."""
    what = "was created with this plan" if created else "already holds this plan"
    detail = _scrub(str(exc)).strip()
    if detail and not detail.endswith((".", "!", "?")):
        detail += "."
    tail = (f"Run plangraph share {rel} again to finish setting it up, "
            f"or open it with plangraph open {target}.")
    return ops.OpError(
        f"The plan branch at {_scrub(target)} {what}, but this computer couldn't finish setting up the "
        f"shared plan. {detail} {tail}".replace("  ", " "))


def share(rel: str) -> dict:
    """Put the plan at `rel` on a new `plan` branch of its repository's `origin` and register it as shared.

    Returns a dict with the plan path, the repository url, the short name to type again (`target`), the
    branch and file name, what was moved to the local notes, and the open tasks that said `owner:: you`.
    """
    typed = str(rel or "").strip().replace("\\", "/")
    if not typed:
        raise ops.OpError("Give the plan to share, as its path in the plans folder.")
    vault = settings.plans_dir()
    rel, path = _plan_rel(vault, typed)
    if not path.is_file():
        raise ops.OpError(f"There is no plan at {rel} in {vault}, so there is nothing to share.")
    try:
        shared._state()
    except ops.OpError as e:
        raise ops.OpError(str(e)) from None
    try:
        already = shared.entry(rel)
    except ops.OpError as e:
        raise ops.OpError(str(e)) from None
    if already is not None:
        raise ops.OpError(
            f"{rel} is already a shared plan, at {_scrub(already.url)}. Nothing was changed.")

    plan = model.load_plan(vault, rel)
    _refuse_unsupported(rel, plan)

    repo_raw = str(plan.meta.get("repo") or "").strip()
    if not repo_raw:
        raise ops.OpError(
            f"'{rel}' has no repo: setting, so there is no repository to put the shared plan on. "
            "Add the repository the plan builds in first.")
    repo_path = Path(repo_raw).expanduser()
    if not repo_path.is_dir():
        raise ops.OpError(f"The repo: folder named by '{rel}' is missing: {repo_raw}")
    url = shared._remote_url(repo_path) if (repo_path / ".git").exists() else ""
    if not url:
        raise ops.OpError(
            f"The folder {repo_raw} named by '{rel}' isn't a git clone with an origin remote, "
            "so there is nowhere to put the shared plan.")
    target = _open_target(url)

    text = plan.files.get(rel)
    if text is None:
        text = path.read_text(encoding="utf-8")
    shared_text, notes, owner_you = _prepare(text, plan)

    try:
        pushed = _push_new_branch(repo_path, shared_text, f"Share {rel}", target)
    except shared.Offline as e:
        raise _plain(e, "shared") from None
    except ops.OpError:
        raise
    except RuntimeError as e:
        raise ops.OpError(_scrub(str(e))) from None

    # Take the lock before the record exists, so nothing can pull this plan between the record being made
    # and the local file losing its card, worktree and frontmatter lines.
    with shared.locked(rel):
        try:
            shared.register(rel, url)
        except (shared.Offline, RuntimeError, ops.OpError) as e:
            raise _finish_failed(target, rel, pushed, e) from None

        current = shared._read_plan(path)
        if current is None:
            current = text
        # Read the current text as a plain plan: this rel may already be registered as shared, and lay_over
        # would otherwise take the local keys out of the parsed fields before _prepare can note them.
        raw_rel = f"{rel} (sharing)"
        plan_now = model.load_plan(vault, raw_rel, reader=lambda p, _t=current: _t if p == raw_rel else None)
        prepared_now, extra, owner_now = _prepare(current, plan_now)
        merged_meta = dict(notes["meta"])
        merged_meta.update(extra["meta"])
        merged_nodes = {nid: dict(nd) for nid, nd in notes["nodes"].items()}
        for nid, nd in extra["nodes"].items():
            merged_nodes.setdefault(nid, {}).update(nd)
        notes = {"meta": merged_meta, "nodes": merged_nodes}
        shared_text = prepared_now
        if owner_now:
            owner_you = owner_now
        data = localnotes.load(rel)
        data["meta"].update(notes["meta"])
        for nid, nd in notes["nodes"].items():
            data["nodes"].setdefault(nid, {}).update(nd)
        localnotes._save(rel, data)
        path.parent.mkdir(parents=True, exist_ok=True)
        ops._write_atomic(path, shared_text)

    return {
        "rel": rel,
        "url": _scrub(url),
        "target": target,
        "branch": shared.BRANCH,
        "file": shared.FILE,
        "moved": {
            "meta": sorted(notes["meta"]),
            "nodes": {nid: sorted(nd) for nid, nd in sorted(notes["nodes"].items())},
        },
        "owner_you": owner_you,
        "land_pr": not str(plan.meta.get("land") or "").strip() and "\nland: pr\n" in shared_text,
    }


# ------------------------------------------------------------------ open

def _remote_text(s: shared.Shared) -> str:
    clone = Path(s.clone)
    tip = shared._rev(clone, f"refs/remotes/origin/{shared.BRANCH}")
    return shared._show_file(clone, tip)


def _clone_usable(prior: shared.Shared) -> bool:
    """True when the recorded clone is still there and still points at the shared repository."""
    clone = Path(prior.clone)
    if not (clone / ".git").exists():
        return False
    try:
        remote = shared._remote_url(clone)
    except (shared.Offline, RuntimeError, OSError):
        return False
    return bool(remote) and _repo_key(remote) == _repo_key(prior.url)


def open_shared(repo_url_or_slug: str, checkout: str = "") -> dict:
    """Open a plan someone shared: register it as `Shared/<repo>.md` and copy PLAN.md into the plans folder.

    `checkout` is this machine's clone of the repository; without it a clone under Settings' code folder
    whose origin matches is used, and when neither is there the result has `needs_checkout` set so the
    caller can ask for the path. A newly opened plan keeps local `autonomy: off` and its `repo` set to the
    checkout, so nothing starts building by itself. Re-opening a plan keeps the record and clone it already
    has when they are usable, and pulls the newest text, so it never pushes this machine's older copy over
    the other person's edits; when the clone must be made again, the text last seen is kept from the old
    record, so a real hand edit is still sent or saved beside the plan as `pull` decides.
    """
    url, target = _resolve_input(repo_url_or_slug)
    vault = settings.plans_dir()
    rel = f"Shared/{_repo_name(url)}.md"
    path = vault / rel

    try:
        prior = shared.entry(rel)
        records = shared._state()
    except ops.OpError as e:
        raise ops.OpError(str(e)) from None
    # A repository has one plan branch, so a plan this computer already shares for it is the one to use.
    for other_rel in sorted(records):
        if other_rel == rel:
            continue
        other = shared._shared_from(other_rel, records.get(other_rel))
        if other is not None and _repo_key(other.url) == _repo_key(url):
            raise ops.OpError(
                f"This computer already shares this repository at {other_rel}, so {rel} wasn't opened. "
                f"Use {other_rel} instead.")
    if path.exists() and prior is None:
        raise ops.OpError(
            f"There is already a plan at {rel} in your plans folder that isn't this shared plan, "
            "so nothing was changed.")
    if prior is not None and _repo_key(prior.url) != _repo_key(url):
        if path.exists():
            raise ops.OpError(
                f"There is already a plan at {rel} in your plans folder that isn't this shared plan, "
                "so nothing was changed.")
        raise ops.OpError(
            f"{rel} is already a shared plan for {_open_target(prior.url)}, so nothing was changed.")
    same = prior is not None
    if same:
        url = prior.url
        target = _open_target(url)

    chosen = ""
    if str(checkout or "").strip():
        c = Path(str(checkout).strip()).expanduser()
        if not c.is_dir():
            raise ops.OpError(
                f"There is no folder at {checkout}, so {rel} wasn't opened. Give the path to your clone.")
        chosen = str(c.resolve())
    else:
        if same:
            # Reopening without --checkout keeps the checkout this plan already notes while that folder
            # is still there; a code-folder match is only a fallback.
            noted = str(localnotes.load(rel)["meta"].get("repo") or "").strip()
            if noted:
                p = Path(noted).expanduser()
                if p.is_dir():
                    chosen = str(p.resolve())
        if not chosen:
            hit = _find_clone(url)
            if hit is not None:
                chosen = str(hit.resolve())

    if same:
        if not _clone_usable(prior):
            try:
                s = shared.register(rel, prior.url)
            except shared.Offline as e:
                raise _plain(e, "opened") from None
            except ops.OpError as e:
                raise ops.OpError(str(e)) from None
            except RuntimeError as e:
                raise ops.OpError(_scrub(str(e))) from None
            if s.seen != prior.seen:
                with shared.locked(rel):
                    try:
                        shared._update(rel, seen=prior.seen)
                    except ops.OpError as e:
                        raise ops.OpError(str(e)) from None
        try:
            shared.pull(rel)
        except shared.Offline as e:
            raise _plain(e, "opened") from None
        except ops.OpError as e:
            raise ops.OpError(str(e)) from None
        except RuntimeError as e:
            raise ops.OpError(_scrub(str(e))) from None
        text = shared._read_plan(path)
        if text is None:
            s = shared.entry(rel)
            if s is None:
                raise ops.OpError(f"{rel} is not recorded as a shared plan any more, so it wasn't opened.")
            try:
                text = _remote_text(s)
            except RuntimeError as e:
                raise ops.OpError(_scrub(str(e))) from None
            path.parent.mkdir(parents=True, exist_ok=True)
            ops._write_atomic(path, text)
    else:
        raw = str(repo_url_or_slug or "").strip()
        try:
            s = _register_slug(rel, url, raw, chosen) if url == f"https://github.com/{raw}" else shared.register(rel, url)
            url = s.url
        except shared.Offline as e:
            raise _plain(e, "opened") from None
        except ops.OpError as e:
            raise ops.OpError(str(e)) from None
        except RuntimeError as e:
            raise ops.OpError(_scrub(str(e))) from None
        try:
            text = _remote_text(s)
        except RuntimeError as e:
            raise ops.OpError(_scrub(str(e))) from None
        path.parent.mkdir(parents=True, exist_ok=True)
        ops._write_atomic(path, text)
        localnotes.set_meta(rel, "autonomy", "off")
    if chosen:
        localnotes.set_meta(rel, "repo", chosen)

    mode = str(localnotes.load(rel)["meta"].get("autonomy") or "off")
    return {
        "rel": rel,
        "url": _scrub(url),
        "target": target,
        "checkout": chosen,
        "needs_checkout": not bool(chosen),
        "autonomy": mode,
    }


# ------------------------------------------------------------------ CLI text

def render_share(r: dict) -> str:
    """Two or three plain lines: what was shared, any owner:: you tasks, and the exact open command."""
    lines = [
        f"Shared {r['rel']} as {r['file']} on the {r['branch']} branch of {r['target']}. "
        "Its settings and cards stay on this computer."
    ]
    if r.get("owner_you"):
        names = ", ".join(x["title"] for x in r["owner_you"])
        lines.append(f"These open tasks said owner:: you and are no longer held for you: {names}.")
    if r.get("land_pr"):
        lines.append("Finished work now goes to GitHub as a pull request (land: pr), so you both get the code.")
    lines.append(f"The other person opens it with: plangraph open {r['target']}")
    return "\n".join(lines)


def render_open(r: dict) -> str:
    """Two plain lines: what was opened, and where the checkout is or how to give the path."""
    mode = r.get("autonomy") or "off"
    tail = "Autonomy is off, so nothing starts building." if mode == "off" else f"Autonomy is {mode}."
    if r.get("needs_checkout"):
        second = (f"Where is your clone of the repository? Run: plangraph open {r['target']} "
                  f"--checkout PATH. {tail}")
    else:
        second = f"Your checkout is {r['checkout']}. {tail}"
    return "\n".join([f"Opened {r['rel']} from {r['target']}.", second])
