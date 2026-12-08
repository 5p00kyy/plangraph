"""Where plangraph keeps its own files, following the XDG Base Directory spec.

One helper per kind, each reading `$XDG_*_HOME` when it is set to an absolute path (the spec says to ignore a
relative one) and falling back to the usual default under the home folder:

    config_dir()  $XDG_CONFIG_HOME/plangraph   default ~/.config/plangraph       settings and agent config
    data_dir()    $XDG_DATA_HOME/plangraph     default ~/.local/share/plangraph  journal, holdouts: things worth keeping
    state_dir()   $XDG_STATE_HOME/plangraph    default ~/.local/state/plangraph  machine state (the CI watcher's marker)
    cache_dir()   $XDG_CACHE_HOME/plangraph    default ~/.cache/plangraph        anything that can be rebuilt

The explicit `PLANGRAPH_*` overrides (PLANGRAPH_CONFIG, PLANGRAPH_JOURNAL_DIR, ...) are checked by each caller and
always win over these. Nothing here creates or moves a folder.
"""
from __future__ import annotations

import os
from pathlib import Path

APP = "plangraph"


def _base(var: str, default: tuple[str, ...]) -> Path:
    v = os.environ.get(var, "").strip()
    if v and os.path.isabs(v):
        return Path(v)
    return Path.home().joinpath(*default)


def config_dir() -> Path:
    return _base("XDG_CONFIG_HOME", (".config",)) / APP


def data_dir() -> Path:
    return _base("XDG_DATA_HOME", (".local", "share")) / APP


def state_dir() -> Path:
    return _base("XDG_STATE_HOME", (".local", "state")) / APP


def cache_dir() -> Path:
    return _base("XDG_CACHE_HOME", (".cache",)) / APP
