"""A plan that lives on GitHub: its local clone, the text last seen, and moving text to and from `PLAN.md`.

A shared plan is still an ordinary file in the plans folder. This module is the only place that talks to
the repository for it, with git alone: `register` keeps a clone holding only the `plan` branch under
plangraph's data folder; `pull` fetches the branch and brings a newer `PLAN.md` into the plans folder; and
`push` commits a text as `PLAN.md` on top of the last fetched tip and pushes it without force. A push that
loses the race (someone else pushed first) returns False and drops the local commit, so the caller can pull
and try again. A remote that cannot be reached, or refuses the login, raises `Offline`.

What is kept on this machine lives in `paths.state_dir()/shared.json`, keyed by the plan's path in the plans
folder: the repository url, where the clone is, the hash `seen` of the text last fetched or pushed, and
`kept`, the name of the file a hand edit was saved to when the other person had changed the plan first.
`checked` is when the plan was last pulled, `reached_at` when the remote was last reached (the last good
copy), and `offline_since` when it first couldn't be reached, cleared by the next pull that reaches it. The
file is read again only when its mtime changes, and an unknown plan is answered from it without running git.
Every change to it reads the file again from disk under a lock shared by all processes, so two plans written
at once keep each other's records.
"""
from __future__ import annotations

import fcntl
import hashlib
import json
import os
import re
import shutil
import subprocess
import threading
import time
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from . import ops, paths, settings
from .model import sha

BRANCH = "plan"
FILE = "PLAN.md"
HAND_EDIT_MESSAGE = "Edit the plan by hand"
STATE_NAME = "shared.json"

# Seconds a git call to the remote may take before the remote counts as unreachable. Tests that hang a
# remote shorten this.
TIMEOUT = 20

# Git's own words for "the remote can't be reached" and "the remote refuses the login". Matching on text is
# the only signal git gives; the messages stay English because _run sets LC_ALL=C.
_AUTH_MARKERS = (
    "authentication failed", "could not read username", "could not read password",
    "invalid username or password", "permission denied (publickey", "returned error: 401",
    "returned error: 403", "support for password authentication was removed",
)
_OFFLINE_MARKERS = (
    "could not resolve host", "failed to connect", "connection refused", "connection timed out",
    "operation timed out", "timed out", "network is unreachable", "no route to host", "unable to access",
    "could not read from remote repository", "does not appear to be a git repository", "does not exist",
    "host key verification failed", "unable to look up host", "couldn't connect to server",
    "repository not found", "repository '", "ssl_connect", "gnutls_handshake", "the remote end hung up",
    "early eof", "returned error: 404",
) + _AUTH_MARKERS

# Git's words for a push refused because the remote moved since it was last fetched. Any other push refusal
# (a protected branch, a hook) is a real error and is raised with git's reason. A branch that moves after git
# has read the remote tip but before it updates the ref is reported as `cannot lock ref ... but expected`.
_RACE_MARKERS = (
    "non-fast-forward", "fetch first", "updates were rejected because", "(stale info)",
)
_RACE_LOCK_RE = re.compile(r"cannot lock ref[^\n]*but expected", re.IGNORECASE)


class Offline(RuntimeError):
    """The repository can't be reached or refuses the login. Nothing was written to it."""


def _damaged(path: Path) -> Exception:
    """The plain error for a shared.json that is there but cannot be read or parsed."""
    return ops.OpError(
        f"The list of shared plans on this computer is damaged, so nothing was changed. The file is {path}")


@dataclass
class Shared:
    """One shared plan: its repository url, the local clone of the plan branch, and the hash last seen.

    `checked` is the time of the last pull attempt (for `refresh_due`), `reached_at` the time the remote was
    last reached, and `offline_since` the time it first couldn't be reached since then, all epoch seconds.
    """

    rel: str
    url: str
    clone: Path
    seen: str
    kept: str | None = None
    checked: float | None = None
    reached_at: float | None = None
    offline_since: float | None = None


_STATE_LOCK = threading.RLock()
_STATE_CACHE: dict[str, tuple[tuple[int, int, int], dict]] = {}
_LOCKS = threading.local()


def _state_file() -> Path:
    return paths.state_dir() / STATE_NAME


def _state_lock_path() -> Path:
    return paths.state_dir() / f"{STATE_NAME}.lock"


@contextmanager
def _state_lock():
    """Hold the lock for shared.json across processes for a whole read, change and write.

    The per-plan lock keeps one plan's git work apart; this one keeps two plans' records from overwriting
    each other in the one shared file. Re-entrant within one thread like `locked`.
    """
    with _flock(_state_lock_path()):
        yield


def _parse_state(path: Path, text: str) -> dict:
    """Parse shared.json text; anything but a JSON object is a damaged file, never 'nothing is shared'."""
    try:
        data = json.loads(text)
    except ValueError:
        raise _damaged(path) from None
    if not isinstance(data, dict):
        raise _damaged(path)
    return data


def _state() -> dict:
    """The parsed shared.json, from the cache while the file's mtime, size and inode are unchanged.

    A missing file means nothing is shared. A file that is there but cannot be read or parsed raises
    the damaged-list error instead of pretending no plan is shared.
    """
    p = _state_file()
    try:
        st = p.stat()
    except FileNotFoundError:
        return {}
    except OSError:
        with _STATE_LOCK:
            _STATE_CACHE.pop(str(p), None)
        raise _damaged(p) from None
    stamp = (st.st_mtime_ns, st.st_size, st.st_ino)
    with _STATE_LOCK:
        hit = _STATE_CACHE.get(str(p))
        if hit is not None and hit[0] == stamp:
            return hit[1]
    try:
        text = p.read_text(encoding="utf-8")
    except FileNotFoundError:
        return {}
    except (OSError, ValueError):
        with _STATE_LOCK:
            _STATE_CACHE.pop(str(p), None)
        raise _damaged(p) from None
    data = _parse_state(p, text)
    with _STATE_LOCK:
        _STATE_CACHE[str(p)] = (stamp, data)
    return data


def _read_state() -> dict:
    """Read shared.json straight from disk, bypassing the cache. Callers hold `_state_lock`."""
    p = _state_file()
    try:
        st = p.stat()
    except FileNotFoundError:
        return {}
    except OSError:
        raise _damaged(p) from None
    try:
        text = p.read_text(encoding="utf-8")
    except FileNotFoundError:
        return {}
    except (OSError, ValueError):
        with _STATE_LOCK:
            _STATE_CACHE.pop(str(p), None)
        raise _damaged(p) from None
    data = _parse_state(p, text)
    stamp = (st.st_mtime_ns, st.st_size, st.st_ino)
    with _STATE_LOCK:
        _STATE_CACHE[str(p)] = (stamp, data)
    return data


def _save_state(data: dict) -> None:
    """Write shared.json and cache it under the stamp taken while the writer still holds `_state_lock`."""
    p = _state_file()
    p.parent.mkdir(parents=True, exist_ok=True)
    ops._write_atomic(p, json.dumps(data, indent=2, sort_keys=True) + "\n")
    try:
        st = p.stat()
        stamp: tuple[int, int, int] | None = (st.st_mtime_ns, st.st_size, st.st_ino)
    except OSError:
        stamp = None
    with _STATE_LOCK:
        if stamp is None:
            _STATE_CACHE.pop(str(p), None)
        else:
            _STATE_CACHE[str(p)] = (stamp, data)


def _when(value) -> float | None:
    if value is None or value == "":
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _shared_from(rel: str, d) -> Shared | None:
    if not isinstance(d, dict):
        return None
    url = str(d.get("url") or "")
    clone = str(d.get("clone") or "")
    seen = str(d.get("seen") or "")
    if not url or not clone or not seen:
        return None
    kept = str(d["kept"]) if d.get("kept") else None
    return Shared(rel=rel, url=url, clone=Path(clone), seen=seen, kept=kept,
                  checked=_when(d.get("checked")), reached_at=_when(d.get("reached_at")),
                  offline_since=_when(d.get("offline_since")))


def entry(rel: str) -> Shared | None:
    """The record for `rel`, or None when the plan isn't shared. Reads shared.json only; no git call.

    When shared.json is damaged this raises for a plan under `Shared/`, which is where shared plans live.
    A plan outside `Shared/` that was never shared still loads: no record is claimed for it.
    """
    try:
        data = _state()
    except ops.OpError:
        if str(rel).replace("\\", "/").split("/", 1)[0] == "Shared":
            raise
        return None
    return _shared_from(rel, data.get(rel))


def _update(rel: str, **changes) -> Shared:
    with _STATE_LOCK, _state_lock():
        data = _read_state()
        cur = dict(data.get(rel) or {})
        cur.update(changes)
        data[rel] = cur
        _save_state(data)
    s = _shared_from(rel, cur)
    if s is None:
        raise RuntimeError(f"The record for {rel} is incomplete")
    return s


def _need(rel: str) -> Shared:
    s = entry(rel)
    if s is None:
        raise RuntimeError(f"{rel} is not a shared plan")
    return s


def _rel_key(rel: str) -> str:
    return hashlib.sha1(rel.encode("utf-8")).hexdigest()[:12]


def _lock_path(rel: str) -> Path:
    return paths.state_dir() / "shared" / f"{_rel_key(rel)}.lock"


@contextmanager
def _flock(path: Path):
    """Hold an exclusive flock on `path`; re-entrant within one thread, another thread or process waits."""
    key = str(path)
    held = getattr(_LOCKS, "held", None)
    if held is None:
        held = {}
        _LOCKS.held = held
    if held.get(key):
        held[key] += 1
        try:
            yield
        finally:
            held[key] -= 1
            if held[key] <= 0:
                held.pop(key, None)
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    fh = path.open("a")
    try:
        fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
        held[key] = 1
        try:
            yield
        finally:
            held.pop(key, None)
            try:
                fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
            except OSError:
                pass
    finally:
        fh.close()


@contextmanager
def locked(rel: str):
    """Hold the lock for one plan across the app, the CLI and the factory.

    Re-entrant within one thread: `service.apply` holds it around pull, the write and push, and those
    call `locked` again; a second flock on a new file handle would block itself. Another thread or process
    waits until the holder leaves.
    """
    with _flock(_lock_path(rel)):
        yield


# ------------------------------------------------------------------ git

def _run(args: list[str], *, input: str | None = None, env_extra: dict[str, str] | None = None,
         timeout: float | None = None) -> subprocess.CompletedProcess:
    """Run git once with prompts and interactive ssh turned off. Bytes in and out, so text stays exact."""
    env = os.environ.copy()
    env.setdefault("GIT_TERMINAL_PROMPT", "0")
    env.setdefault("GIT_SSH_COMMAND", "ssh -o BatchMode=yes -o ConnectTimeout=15")
    env["LC_ALL"] = "C"
    if env_extra:
        env.update(env_extra)
    kw: dict = {}
    if input is not None:
        kw["input"] = input.encode("utf-8")
    else:
        kw["stdin"] = subprocess.DEVNULL
    try:
        return subprocess.run(args, capture_output=True, env=env,
                              timeout=TIMEOUT if timeout is None else timeout, **kw)
    except subprocess.TimeoutExpired:
        raise Offline("GitHub didn't answer in time, so the plan couldn't be synced.") from None
    except OSError as exc:
        raise RuntimeError(f"git couldn't run: {exc}") from None


def _text(raw: bytes | None) -> str:
    return (raw or b"").decode("utf-8", "replace")


def _detail(p: subprocess.CompletedProcess) -> str:
    raw = _text(p.stderr).strip() or _text(p.stdout).strip()
    lines = [ln.strip() for ln in raw.splitlines() if ln.strip()]
    return " ".join(lines)[:400] or f"exit {p.returncode}"


def _error(action: str, p: subprocess.CompletedProcess) -> Exception:
    """Offline when git couldn't reach the remote or log in; RuntimeError with git's reason otherwise."""
    raw = _text(p.stderr) + "\n" + _text(p.stdout)
    low = raw.lower()
    detail = _detail(p)
    if "[remote rejected]" in low:
        # The remote answered and refused the update; broad offline words in a hook's message must not
        # turn that into "GitHub can't be reached".
        return RuntimeError(f"git {action} failed: {detail}")
    if any(m in low for m in _AUTH_MARKERS):
        return Offline(f"GitHub refused the login, so the plan couldn't be synced. {detail}")
    if any(m in low for m in _OFFLINE_MARKERS):
        return Offline(f"GitHub can't be reached, so the plan couldn't be synced. {detail}")
    return RuntimeError(f"git {action} failed: {detail}")


def _rev(clone: Path, ref: str) -> str:
    p = _run(["git", "-C", str(clone), "rev-parse", "--verify", "--quiet", ref])
    if p.returncode != 0:
        raise RuntimeError(f"The shared clone has no {ref}: {_detail(p)}")
    return _text(p.stdout).strip()


def _show_file(clone: Path, rev: str) -> str:
    p = _run(["git", "-C", str(clone), "cat-file", "-p", f"{rev}:{FILE}"])
    if p.returncode != 0:
        raise RuntimeError(f"The {BRANCH} branch has no {FILE}: {_detail(p)}")
    return _text(p.stdout)


def _reset(clone: Path, rev: str) -> None:
    p = _run(["git", "-C", str(clone), "reset", "--hard", "--quiet", rev])
    if p.returncode != 0:
        raise RuntimeError(f"git reset failed: {_detail(p)}")


def _set_ref(clone: Path, ref: str, value: str) -> None:
    p = _run(["git", "-C", str(clone), "update-ref", ref, value])
    if p.returncode != 0:
        raise RuntimeError(f"git update-ref {ref} failed: {_detail(p)}")


def _fetch(clone: Path) -> str:
    refspec = f"+refs/heads/{BRANCH}:refs/remotes/origin/{BRANCH}"
    p = _run(["git", "-C", str(clone), "fetch", "--quiet", "--no-tags", "origin", refspec])
    if p.returncode != 0:
        raise _error("fetch", p)
    return _rev(clone, f"refs/remotes/origin/{BRANCH}")


def _identity(clone: Path) -> list[str]:
    """`-c user.*` only when git has no identity of its own here, as intake does, so commits never fail."""
    p = _run(["git", "-C", str(clone), "config", "--get", "user.email"], timeout=10)
    if p.returncode == 0 and _text(p.stdout).strip():
        return []
    return ["-c", "user.name=plangraph", "-c", "user.email=plangraph@localhost"]


def _commit_text(clone: Path, parent: str, text: str, message: str) -> str:
    """A commit on `parent` whose only change to the tree is `PLAN.md` = text. Returns the commit sha."""
    ident = _identity(clone)
    p = _run(["git", "-C", str(clone), "hash-object", "-w", "--stdin"], input=text)
    if p.returncode != 0:
        raise RuntimeError(f"git hash-object failed: {_detail(p)}")
    blob = _text(p.stdout).strip()
    index = clone / ".git" / f"pg-index-{os.getpid()}-{threading.get_ident()}"
    env = {"GIT_INDEX_FILE": str(index)}
    try:
        for args in (["read-tree", parent],
                     ["update-index", "--add", "--cacheinfo", f"100644,{blob},{FILE}"]):
            p = _run(["git", "-C", str(clone), *args], env_extra=env)
            if p.returncode != 0:
                raise RuntimeError(f"git {args[0]} failed: {_detail(p)}")
        p = _run(["git", "-C", str(clone), "write-tree"], env_extra=env)
        if p.returncode != 0:
            raise RuntimeError(f"git write-tree failed: {_detail(p)}")
        tree = _text(p.stdout).strip()
    finally:
        try:
            index.unlink()
        except OSError:
            pass
    p = _run(["git", "-C", str(clone), *ident, "commit-tree", tree, "-p", parent, "-m", message], input="")
    if p.returncode != 0:
        raise RuntimeError(f"git commit-tree failed: {_detail(p)}")
    return _text(p.stdout).strip()


def _drop(clone: Path, base: str) -> None:
    """Throw away a commit that didn't land: put the local branch back on the last fetched tip."""
    try:
        _reset(clone, base)
    except Exception:
        pass


def _push_locked(rel: str, s: Shared, text: str, message: str) -> bool:
    clone = Path(s.clone)
    base = _rev(clone, f"refs/remotes/origin/{BRANCH}")
    commit = _commit_text(clone, base, text, message)
    _set_ref(clone, f"refs/heads/{BRANCH}", commit)
    try:
        p = _run(["git", "-C", str(clone), "push", "--quiet", "origin",
                  f"refs/heads/{BRANCH}:refs/heads/{BRANCH}"])
    except BaseException:
        _drop(clone, base)
        raise
    if p.returncode != 0:
        low = (_text(p.stderr) + _text(p.stdout)).lower()
        _drop(clone, base)
        if any(m in low for m in _RACE_MARKERS) or _RACE_LOCK_RE.search(low):
            return False
        raise _error("push", p)
    _set_ref(clone, f"refs/remotes/origin/{BRANCH}", commit)
    _reset(clone, commit)
    now = time.time()
    _update(rel, seen=sha(text), checked=now, reached_at=now, offline_since=None)
    return True


def _record_offline(rel: str) -> None:
    """Remember when a shared plan first couldn't be reached since it last was; the last good copy stays.

    Best effort: failing to write the record must not replace the Offline error the caller needs.
    """
    try:
        s = entry(rel)
        if s is None:
            return
        since = s.offline_since if s.offline_since is not None else time.time()
        _update(rel, offline_since=since)
    except Exception:  # noqa: BLE001
        pass


def push(rel: str, text: str, message: str) -> bool:
    """Commit `text` as PLAN.md on top of the last fetched tip and push it without force.

    True when it landed. False when someone else was first: the local commit is dropped, and the caller
    pulls and tries again. Raises Offline when the remote can't be reached, and RuntimeError with git's
    reason for any other refusal (a protected branch, say).
    """
    with locked(rel):
        s = _need(rel)
        try:
            return _push_locked(rel, s, text, message)
        except Offline:
            _record_offline(rel)
            raise


def _plan_path(rel: str) -> Path:
    return settings.plans_dir() / rel


def _write_plan(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    ops._write_atomic(path, text)


def _read_plan(path: Path) -> str | None:
    """The plan file's exact text without newline translation, so it compares like with like to `seen`."""
    if not path.is_file():
        return None
    return path.read_bytes().decode("utf-8")


def _without_plan_type(text: str) -> str:
    """The text with `type: plan` taken out of its frontmatter, so the saved copy isn't a second plan."""
    lines = text.split("\n")
    if not lines or lines[0].strip() != "---":
        return text
    end = next((i for i in range(1, len(lines)) if lines[i].strip() == "---"), None)
    if end is None:
        return text
    meta = []
    for line in lines[1:end]:
        m = re.match(r"^\s*type\s*:\s*(.*?)\s*$", line)
        if m and m.group(1).strip("\"'").strip().lower() == "plan":
            continue
        meta.append(line)
    if not any(ln.strip() for ln in meta):
        return "\n".join(lines[end + 1:])
    return "\n".join(["---", *meta, "---", *lines[end + 1:]])


def _save_edit(path: Path, text: str) -> str:
    """Save a hand-edited text beside the plan without `type: plan`, and return the new file's name."""
    stem = path.stem
    stamp = time.strftime("%Y-%m-%d %H-%M")
    candidate = path.with_name(f"{stem} (your edit {stamp}).md")
    if candidate.exists():
        stamp = time.strftime("%Y-%m-%d %H-%M-%S")
        candidate = path.with_name(f"{stem} (your edit {stamp}).md")
        n = 2
        while candidate.exists():
            candidate = path.with_name(f"{stem} (your edit {stamp} {n}).md")
            n += 1
    _write_plan(candidate, _without_plan_type(text))
    return candidate.name


def pull(rel: str) -> bool:
    """Fetch the plan branch and bring a newer PLAN.md into the plans folder.

    True when the remote text differs from `seen` and was written to the plans folder. A hand edit (the
    plan file's hash isn't `seen`) goes out as "Edit the plan by hand" when the remote hasn't moved; when it
    has, the edited text is saved beside the plan, its name recorded as `kept`, and the remote version taken.
    Records `checked` on every attempt, `reached_at` and clears `offline_since` when the fetch works, and
    records `offline_since` when the remote can't be reached, leaving the last good copy on disk.
    """
    with locked(rel):
        s = _need(rel)
        clone = Path(s.clone)
        s = _update(rel, checked=time.time())
        for _ in range(3):
            try:
                tip = _fetch(clone)
            except Offline:
                _record_offline(rel)
                raise
            now = time.time()
            s = _update(rel, checked=now, reached_at=now, offline_since=None)
            remote_text = _show_file(clone, tip)
            rhash = sha(remote_text)
            _reset(clone, tip)              # drop an unpushed commit left by a crash; sync the worktree
            path = _plan_path(rel)
            local_text = _read_plan(path)
            local_hash = sha(local_text) if local_text is not None else None
            if rhash != s.seen:
                changes: dict = {"seen": rhash}
                if local_text is not None and local_hash != s.seen and local_hash != rhash:
                    changes["kept"] = _save_edit(path, local_text)
                _write_plan(path, remote_text)
                s = _update(rel, **changes)
                return True
            if local_text is not None and local_hash != s.seen:
                try:
                    landed = _push_locked(rel, s, local_text, HAND_EDIT_MESSAGE)
                except Offline:
                    _record_offline(rel)
                    raise
                if landed:
                    return False
                # Someone else was first between our fetch and push; fetch again and save the edit.
                s = entry(rel) or s
                continue
            return False
        return False


# ------------------------------------------------------------- refresh

# Plans with a pull running right now. The background loop asks again on every wake while one remote hangs
# until TIMEOUT, so a plan being pulled is left alone instead of a second pull stacking up behind its lock.
_INFLIGHT: set[str] = set()
_INFLIGHT_LOCK = threading.Lock()


def _release(rel: str) -> None:
    with _INFLIGHT_LOCK:
        _INFLIGHT.discard(rel)


def _claim_due(now: float, every: float) -> list[str]:
    """Registered plans due for a pull and not being pulled, sorted by path; marks each one in flight.

    A pull stamps `checked` when it starts, so a plan is due again `every` seconds later even while its
    previous pull is still hanging. The in-flight mark keeps that from starting a second pull on it.
    """
    data = _state()
    claimed: list[str] = []
    with _INFLIGHT_LOCK:
        for rel in sorted(data):
            s = _shared_from(rel, data[rel])
            if s is None or rel in _INFLIGHT:
                continue
            if s.checked is not None and now - s.checked < every:
                continue
            _INFLIGHT.add(rel)
            claimed.append(rel)
    return claimed


def _pull_inflight(rel: str) -> bool:
    """Pull one plan claimed by `_claim_due`, releasing the in-flight mark whatever happens."""
    try:
        return pull(rel)
    except Exception:  # noqa: BLE001 - one broken plan must not stop the rest
        return False
    finally:
        _release(rel)


def _spawn(due: list[str], target) -> list[threading.Thread]:
    """One daemon thread per claimed plan; a plan whose thread can't start is released, not left in flight."""
    threads: list[threading.Thread] = []
    try:
        for rel in due:
            t = threading.Thread(target=target, args=(rel,), daemon=True, name="shared-refresh-plan")
            t.start()
            threads.append(t)
    except RuntimeError:
        for rel in due[len(threads):]:
            _release(rel)
        raise
    return threads


def start_due(every: float = 60.0) -> list[str]:
    """Start a pull for each due plan not already being pulled; return the paths started, without waiting.

    The background loop in api.py calls this on each wake, so one plan's remote hanging until TIMEOUT
    holds up neither another plan nor the next look, and a plan still being pulled is not started again.
    """
    due = _claim_due(time.time(), every)
    if due:
        _spawn(due, _pull_inflight)
    return due


def refresh_due(every: float = 60.0) -> list[str]:
    """Pull each registered shared plan not pulled within `every` seconds; return the ones that changed.

    One daemon thread per due plan, so a remote that hangs until TIMEOUT holds up neither another plan
    nor process shutdown. Waits for every plan it started; a plan already being pulled (by another caller
    or the background loop's `start_due`) is skipped rather than pulled twice. A plan whose remote can't
    be reached keeps its last good copy and gets `offline_since` until a pull reaches the remote again.
    One plan's error never stops the others.
    """
    due = _claim_due(time.time(), every)
    if not due:
        return []
    changed: set[str] = set()
    lock = threading.Lock()

    def one(rel: str) -> None:
        if _pull_inflight(rel):
            with lock:
                changed.add(rel)

    for t in _spawn(due, one):
        t.join()
    return [rel for rel in due if rel in changed]


def refresh_for_read(rel: str, every: float = 5.0) -> Shared | None:
    """Bring a shared plan up to date before it is read on the command line or by an agent; its record after.

    A read never publishes: a plan file with a hand edit is left as it is, and the edit goes out on the next
    sync or change. A plan checked within `every` seconds (a minute while GitHub can't be reached) isn't asked
    for again, so a run of reads costs one fetch. Never raises for the remote: the last copy is read instead,
    and `offline_since` on the record says it may be behind. None when the plan isn't shared.
    """
    s = entry(rel)
    if s is None or not (Path(s.clone) / ".git").exists():
        return s
    wait = 60.0 if s.offline_since else every
    if s.checked is not None and 0 <= time.time() - s.checked < wait:
        return s
    try:
        with locked(rel):
            s = _need(rel)
            text = _read_plan(_plan_path(rel))
            if text is not None and sha(text) != s.seen:
                return s
            pull(rel)
    except Exception:  # noqa: BLE001 - a read shows the last copy when the pull fails
        pass
    return entry(rel)


# ------------------------------------------------------------- register

def _norm_url(url: str) -> str:
    u = str(url).strip().rstrip("/")
    if u.endswith(".git"):
        u = u[:-4]
    return u


def _slug_from_url(url: str) -> str:
    """`owner-repo` from https, ssh or a local path, safe as one folder name."""
    u = _norm_url(url).replace(":", "/")
    parts = [p for p in re.split(r"[/\\]+", u) if p]
    tail = parts[-2:] if len(parts) >= 2 else parts
    slug = re.sub(r"[^A-Za-z0-9._-]+", "-", "-".join(tail)).strip(".-") or "shared"
    return slug.lower()


def _remote_url(clone: Path) -> str:
    p = _run(["git", "-C", str(clone), "config", "--get", "remote.origin.url"], timeout=10)
    return _text(p.stdout).strip() if p.returncode == 0 else ""


def _clone_dir(url: str) -> Path:
    root = paths.data_dir() / "shared"
    slug = _slug_from_url(url)
    cand = root / slug
    n = 2
    while cand.exists():
        if (cand / ".git").is_dir() and _norm_url(_remote_url(cand)) == _norm_url(url):
            return cand
        cand = root / f"{slug}-{n}"
        n += 1
    return cand


def register(rel: str, url: str) -> Shared:
    """Keep a clone of the repository's `plan` branch for `rel` under the data folder and record it."""
    url = str(url).strip()
    if not url:
        raise RuntimeError("A shared plan needs a repository url")
    # A damaged shared.json must fail every write without touching the file or cloning anything.
    with _STATE_LOCK, _state_lock():
        _read_state()
    with locked(rel):
        root = paths.data_dir() / "shared"
        clone = _clone_dir(url)
        if not clone.exists():
            root.mkdir(parents=True, exist_ok=True)
            tmp = root / f".{clone.name}.{os.getpid()}.{threading.get_ident()}.tmp"
            if tmp.exists():
                shutil.rmtree(tmp, ignore_errors=True)
            p = _run(["git", "clone", "--quiet", "--branch", BRANCH, "--single-branch", "--no-tags",
                      url, str(tmp)])
            if p.returncode != 0:
                shutil.rmtree(tmp, ignore_errors=True)
                low = (_text(p.stderr) + _text(p.stdout)).lower()
                if "remote branch" in low or "couldn't find remote ref" in low:
                    raise RuntimeError(f"The repository at {url} has no {BRANCH} branch: {_detail(p)}")
                raise _error("clone", p)
            tmp.rename(clone)
        tip = _rev(clone, f"refs/remotes/origin/{BRANCH}")
        seen = sha(_show_file(clone, tip))
        with _STATE_LOCK, _state_lock():
            data = _read_state()
            old = _shared_from(rel, data.get(rel))
            kept = old.kept if old is not None and _norm_url(old.url) == _norm_url(url) else None
            data[rel] = {"url": url, "clone": str(clone), "seen": seen, "kept": kept}
            _save_state(data)
        return Shared(rel=rel, url=url, clone=clone, seen=seen, kept=kept)
