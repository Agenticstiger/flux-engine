# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""A scratch directory made under a prefix is swept under that prefix only (:mod:`flux_engine.stages._scratch`).

The clone's directories and a run's pool's directories share the lock and the sweep and not the name,
so a command of one kind never takes a directory of the other, and a living owner's directory is never
taken. ``tests/clone/test_scratch.py`` holds the rest of the module's tests.
"""

from __future__ import annotations

import os
import signal
import subprocess
import sys
from pathlib import Path
from typing import List

import pytest

from flux_engine.stages import _scratch as scratch

pytestmark = [
    pytest.mark.unit,
    pytest.mark.skipif(not hasattr(signal, "SIGKILL"), reason="needs SIGKILL"),
    pytest.mark.skipif(sys.platform == "win32", reason="no lock on a directory on Windows"),
]

_HOLDS_SCRATCH = r"""
import sys
from flux_engine.stages import _scratch as scratch

with scratch.scratch_directory(prefix=sys.argv[1]) as held:
    print(held, flush=True)
    sys.stdin.read()
"""


def _names(root: Path) -> List[str]:
    return sorted(os.listdir(root))


def _holder(root: Path, prefix: str) -> "subprocess.Popen[bytes]":
    return subprocess.Popen(
        [sys.executable, "-c", _HOLDS_SCRATCH, prefix],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        env={**os.environ, "TMPDIR": str(root)},
    )


def test_a_sweep_takes_the_dead_directories_of_its_prefix_and_no_others(temp_root: Path) -> None:
    held: List[Path] = []
    children = [_holder(temp_root, prefix) for prefix in (scratch.PREFIX, scratch.POOL_PREFIX)]
    try:
        for child in children:
            assert child.stdout is not None
            held.append(Path(child.stdout.readline().decode().strip()))
    finally:
        for child in children:
            child.kill()
            child.wait(timeout=60)
    clone, pool = held
    assert clone.name.startswith(scratch.PREFIX) and pool.name.startswith(scratch.POOL_PREFIX)

    scratch.sweep(prefix=scratch.POOL_PREFIX)
    assert clone.is_dir() and not pool.exists()
    scratch.sweep()
    assert not clone.exists()
    assert _names(temp_root) == []


def test_a_living_owners_pool_directory_is_kept_by_a_sweep_of_its_prefix(temp_root: Path) -> None:
    child = _holder(temp_root, scratch.POOL_PREFIX)
    try:
        assert child.stdout is not None
        held = Path(child.stdout.readline().decode().strip())
        scratch.sweep(prefix=scratch.POOL_PREFIX)
        assert held.is_dir()
    finally:
        child.kill()
        child.wait(timeout=60)
    scratch.sweep(prefix=scratch.POOL_PREFIX)
    assert not held.exists()


def test_a_pools_directory_is_private_and_removed_when_its_block_ends(temp_root: Path) -> None:
    with scratch.scratch_directory(prefix=scratch.POOL_PREFIX) as held:
        assert held.parent == temp_root and held.name.startswith(scratch.POOL_PREFIX)
        assert (held.stat().st_mode & 0o777) == 0o700
    assert _names(temp_root) == []
