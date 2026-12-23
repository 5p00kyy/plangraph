"""Stopping a command together with everything it started."""
from __future__ import annotations

import os
import signal
import subprocess


def _descendants(pid: int) -> list[int]:
    """Every process below `pid`, nearest first; [] when `ps` can't say."""
    try:
        out = subprocess.run(["ps", "-A", "-o", "pid=,ppid="], capture_output=True, text=True, timeout=10).stdout
    except (OSError, subprocess.SubprocessError):
        return []
    children: dict[int, list[int]] = {}
    for line in out.splitlines():
        cols = line.split()
        if len(cols) == 2 and cols[0].isdigit() and cols[1].isdigit():
            children.setdefault(int(cols[1]), []).append(int(cols[0]))
    found, todo = [], [pid]
    while todo:
        kids = children.get(todo.pop(0), [])
        found += kids
        todo += kids
    return found


def kill_tree(p: subprocess.Popen) -> None:
    """Kill `p`, its process group and everything below it. The group alone is not enough: a test
    runner starts its web server in a group of its own, and that server would keep the port."""
    below = _descendants(p.pid)     # read first: once `p` is gone its children no longer lead back to it
    try:
        os.killpg(p.pid, signal.SIGKILL)
    except OSError:
        p.kill()
    for pid in below:
        try:
            os.kill(pid, signal.SIGKILL)
        except OSError:
            pass
