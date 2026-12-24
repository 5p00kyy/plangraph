"""Two people, alice and bo, each running plangraph on their own machine, sharing one repository.

`two_people(tmp_path)` gives `(alice, bo, origin)`. `origin` is a bare repository whose `dev` branch holds
two small files; alice and bo each have a clone of it, a vault, a journal, their own XDG folders and their own
Hermes folder. Their git identity lives in their clone's own config, never in the machine's.

`service.VAULT` is read at import time, so two people cannot share one Python process: a person's snippets run
in a child process (`Person.run`) with only that person's environment and the `plangraph` from this tree on
`PYTHONPATH`. The child fails unless `plangraph.__file__` is inside that tree.
"""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]


def _git(cwd: Path, *args: str, env: dict[str, str] | None = None) -> str:
    r = subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=True, env=env, timeout=120)
    if r.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)} failed in {cwd}:\n{r.stderr}")
    return r.stdout.strip()


def _setup_env(home: Path) -> dict[str, str]:
    """A git environment that reads no machine config and no host `PLANGRAPH_*`/`XDG_*`/`HERMES_*` variables."""
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(("PLANGRAPH_", "XDG_", "GIT_", "HERMES_"))
           and k not in ("PYTHONPATH", "PYTHONHOME")}
    env["HOME"] = str(home)
    env["GIT_CONFIG_NOSYSTEM"] = "1"
    return env


class Person:
    """One person: their own vault, journal, settings and XDG folders, plus a clone of the shared repository."""

    def __init__(self, name: str, root: Path, repo: Path):
        self.name = name
        self.root = Path(root)
        self.repo = Path(repo)
        self.vault = self.root / "vault"
        self.journal = self.root / "journal"
        self.config = self.root / "config.yaml"
        self.home = self.root / "home"
        self.hermes = self.root / "hermes"
        for d in (self.vault, self.journal, self.home, self.hermes,
                  self.root / "config", self.root / "data", self.root / "state", self.root / "cache"):
            d.mkdir(parents=True, exist_ok=True)

    @property
    def env(self) -> dict[str, str]:
        """The child's environment: this person's own `PLANGRAPH_*`, `XDG_*` and `HERMES_*` variables and nothing
        from the machine. Built fresh from `os.environ` each time, so a host variable set (or changed) after the
        fixture was made still never reaches the child. `HERMES_HOME` wins over `HOME` in `plangraph.overlays`,
        and `HERMES_KANBAN_DB` points at a live board, so both are dropped and the person gets their own folder."""
        env = {k: v for k, v in os.environ.items()
               if not k.startswith(("PLANGRAPH_", "XDG_", "GIT_", "HERMES_"))
               and k not in ("PYTHONPATH", "PYTHONHOME")}
        env.update({
            "HOME": str(self.home),
            "HERMES_HOME": str(self.hermes),
            "PLANGRAPH_VAULT": str(self.vault),
            "PLANGRAPH_JOURNAL_DIR": str(self.journal),
            "PLANGRAPH_CONFIG": str(self.config),
            "XDG_CONFIG_HOME": str(self.root / "config"),
            "XDG_DATA_HOME": str(self.root / "data"),
            "XDG_STATE_HOME": str(self.root / "state"),
            "XDG_CACHE_HOME": str(self.root / "cache"),
            "PYTHONPATH": str(REPO),
            "PYTHONNOUSERSITE": "1",
            "GIT_CONFIG_NOSYSTEM": "1",
        })
        return env

    def run(self, code: str) -> str:
        """Run `code` as this person with `sys.executable -c` in their clone; return stdout verbatim.

        The `plangraph` imported by `code` must be the package in the tree these tests live in, not an editable
        install pointing at another checkout. Raises RuntimeError carrying stderr (and stdout) on failure.
        """
        wrapper = (
            "import sys\n"
            "from pathlib import Path\n"
            "import plangraph\n"
            f"_tree = Path({str(REPO)!r}).resolve()\n"
            "_file = Path(plangraph.__file__).resolve()\n"
            "if _tree not in _file.parents:\n"
            "    raise SystemExit('plangraph was imported from %s, not from the tree under test %s' % (_file, _tree))\n"
            f"exec(compile({code!r}, '<snippet>', 'exec'), {{'__name__': '__main__'}})\n"
        )
        r = subprocess.run([sys.executable, "-c", wrapper], cwd=str(self.repo), env=self.env,
                           capture_output=True, text=True, timeout=120)
        if r.returncode != 0:
            raise RuntimeError(f"{self.name}'s snippet failed with exit {r.returncode}\n"
                               f"--- stderr ---\n{r.stderr}\n--- stdout ---\n{r.stdout}")
        return r.stdout


def _make_person(name: str, root: Path, origin: Path, git_env: dict[str, str]) -> Person:
    root.mkdir(parents=True, exist_ok=True)
    repo = root / "repo"
    _git(root, "clone", "-q", "-b", "dev", str(origin), str(repo), env=git_env)
    _git(repo, "config", "--local", "user.name", name, env=git_env)
    _git(repo, "config", "--local", "user.email", f"{name}@example.com", env=git_env)
    _git(repo, "config", "--local", "commit.gpgsign", "false", env=git_env)
    return Person(name, root, repo)


def _make_two_people(tmp_path: Path) -> tuple[Person, Person, Path]:
    git_env = _setup_env(tmp_path / "setup-home")
    (tmp_path / "setup-home").mkdir(parents=True, exist_ok=True)

    origin = tmp_path / "origin.git"
    _git(tmp_path, "init", "-q", "--bare", "--initial-branch=dev", str(origin), env=git_env)

    seed = tmp_path / "seed"
    seed.mkdir()
    _git(seed, "init", "-q", "--initial-branch=dev", env=git_env)
    (seed / "README.md").write_text("# Shared repository\n")
    (seed / "notes.txt").write_text("one plan, two people\n")
    _git(seed, "add", "README.md", "notes.txt", env=git_env)
    _git(seed, "-c", "user.name=seed", "-c", "user.email=seed@example.com",
         "commit", "-qm", "Start the repository", env=git_env)
    _git(seed, "push", "-q", str(origin), "dev:dev", env=git_env)

    alice = _make_person("alice", tmp_path / "alice", origin, git_env)
    bo = _make_person("bo", tmp_path / "bo", origin, git_env)
    return alice, bo, origin


@pytest.fixture
def two_people(tmp_path):
    """(alice, bo, origin): two separate plangraphs and their clones of one bare repository with a `dev` branch."""
    return _make_two_people(tmp_path)
