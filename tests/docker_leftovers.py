# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""Containers and networks of a test run that was stopped do not stay behind.

A fixture removes what it started in a ``finally`` block. SIGTERM and SIGKILL skip that block, and
so does a pytest-xdist worker whose parent is stopped. So a test that starts a container or makes a
network itself passes :func:`labels` to Docker:

    docker("run", "-d", *labels(), IMAGE)

The first call makes a random id for this process and starts a watcher, a small process in a session
of its own. The watcher reads from a pipe whose other end only this process holds. However this
process ends, the system closes that end, and the watcher removes the containers, with their
anonymous volumes, and the networks that carry exactly this id. After a run that ended by itself it
finds nothing. It never goes by a name or an age: other runs share the machine.

The broker that ``fluxsim clone up --local`` starts is not marked: it has a label and a clean-up of
its own, so a test of it that gets SIGKILL leaves that broker behind.

* A child started with :mod:`subprocess` does not get the open end. One that is forked would, and
  would keep the watcher waiting for as long as it lives, so it closes its copy at once.
* A ``docker run`` that was under way can make its container after the test process has ended. The
  watcher therefore stops only after two looks in a row that found nothing, or after
  :data:`LIMIT` seconds. An image that takes longer to download is not waited for.

The idea is that of Ryuk, the container Testcontainers starts for this (MIT). Only the standard
library is imported here, because the watcher runs this file as a script.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
import time
import uuid
from typing import Callable, List, Optional, Tuple

LABEL = "flux-test-run"
#: Between two looks, and the longest the watcher goes on after the run has ended, in seconds.
PAUSE = 3.0
LIMIT = 120.0

_run: Optional[str] = None
_open_end: Optional[int] = None


def labels() -> Tuple[str, str]:
    """The arguments that mark a container or a network as this process's own."""
    global _run
    if _run is None:
        run = uuid.uuid4().hex
        _start_watcher(run)
        _run = run
    return "--label", f"{LABEL}={_run}"


def _start_watcher(run: str) -> None:
    global _open_end
    read_end, _open_end = os.pipe()
    try:
        # Nothing of this process's own output goes to the watcher: who reads pytest's output
        # through a pipe would wait for the watcher to end, too.
        subprocess.Popen(
            [sys.executable, "-I", os.path.abspath(__file__), run],
            stdin=read_end,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
    finally:
        os.close(read_end)


def _forget_in_a_forked_child() -> None:
    """A forked child is not the run: it closes its copy, and its own containers get an own id."""
    global _run, _open_end
    if _open_end is not None:
        os.close(_open_end)
    _run = _open_end = None


if hasattr(os, "register_at_fork"):
    os.register_at_fork(after_in_child=_forget_in_a_forked_child)


def _docker(*args: str) -> Optional[List[str]]:
    """The words Docker answered with, or ``None`` when the command failed."""
    try:
        done = subprocess.run(["docker", *args], capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return done.stdout.split() if done.returncode == 0 else None


def remove_run(
    run: str,
    docker: Callable[..., Optional[List[str]]] = _docker,
    sleep: Callable[[float], None] = time.sleep,
    now: Callable[[], float] = time.monotonic,
) -> None:
    """Remove the containers and networks of *run*, until two looks in a row found none.

    After :data:`LIMIT` seconds it stops, whatever is left: Docker does not answer, or refuses.
    """
    if not re.fullmatch(r"[0-9a-f]{32}", run):
        raise ValueError(f"not the id of a test run: {run!r}")
    mine = ("--filter", f"label={LABEL}={run}")
    give_up, empty = now() + LIMIT, 0
    while True:
        containers = docker("ps", "-a", "-q", *mine)
        if containers:
            docker("rm", "-f", "-v", *containers)
        networks = docker("network", "ls", "-q", *mine)
        if networks:
            docker("network", "rm", *networks)
        # A look that failed says nothing, so it does not count as an empty one.
        empty = empty + 1 if containers == [] and networks == [] else 0
        if empty == 2 or now() >= give_up:
            return
        sleep(PAUSE)


if __name__ == "__main__":
    sys.stdin.buffer.read()  # returns when the test process has ended
    remove_run(sys.argv[1])
