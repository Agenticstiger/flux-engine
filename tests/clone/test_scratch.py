# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The scratch directory a clone regenerates its recorded run in, after its owner is killed.

A clone regenerates the recorded run in a ``flux-clone-*`` directory under the temporary directory
and removes it when it is done. A process killed with ``SIGKILL`` never gets there, so the next
clone command sweeps every such directory whose owner is gone, and keeps the ones a living process
holds, the ones another user owns, links and plain files.
"""

from __future__ import annotations

import json
import os
import signal
import stat
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, List

import pytest

from flux_engine.clone import replay_clone
from flux_engine.clone import scratch as scratch_mod
from flux_engine.core.errors import FluxError
from tests.clone._recorded import Recorded, build

pytestmark = [
    pytest.mark.skipif(not hasattr(signal, "SIGKILL"), reason="needs SIGKILL"),
    pytest.mark.skipif(sys.platform == "win32", reason="no lock on a directory on Windows"),
]

PREFIX = "flux-clone-"

#: The child: replay a clone, and kill itself with SIGKILL while the recorded run regenerates.
_KILLED_IN_GENESIS = r"""
import importlib, json, os, signal, sys

args = json.loads(sys.argv[1])
from flux_engine.clone import replay_clone
apply_mod = importlib.import_module("flux_engine.stages.apply")

def killed(*_args, **_kwargs):
    os.kill(os.getpid(), signal.SIGKILL)

apply_mod.apply = killed
replay_clone(args["bundle"], run_id=args["run"], state_dir=args["state"], through=1,
             assert_head="sha256:" + "0" * 64)
"""

#: The child: hold a scratch directory, print its path, and wait on stdin.
_HOLDS_SCRATCH = r"""
import sys
from flux_engine.clone.scratch import scratch_directory

with scratch_directory() as held:
    print(held, flush=True)
    sys.stdin.read()
"""


@pytest.fixture
def temp_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A temporary directory of the test's own, for this process and every child it starts."""
    root = tmp_path / "tmp"
    root.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(root))
    monkeypatch.setenv("TMPDIR", str(root))
    return root


def _scratch_dirs(root: Path) -> List[str]:
    return sorted(name for name in os.listdir(root) if name.startswith(PREFIX))


def _child_env(root: Path) -> dict:
    return {**os.environ, "TMPDIR": str(root), "OMP_NUM_THREADS": "1", "MKL_NUM_THREADS": "1"}


@pytest.mark.integration
def test_a_scratch_directory_a_killed_clone_left_is_swept_by_the_next_one(
    tmp_path_factory: pytest.TempPathFactory, temp_root: Path
) -> None:
    recorded: Recorded = build(tmp_path_factory.mktemp("recorded"))
    killed = subprocess.run(
        [
            sys.executable,
            "-c",
            _KILLED_IN_GENESIS,
            json.dumps(
                {
                    "bundle": str(recorded.bundle),
                    "run": recorded.run_id,
                    "state": str(recorded.state),
                }
            ),
        ],
        capture_output=True,
        timeout=600,
        env=_child_env(temp_root),
    )
    assert killed.returncode == -signal.SIGKILL, killed.stderr.decode(errors="replace")[-2000:]
    left = _scratch_dirs(temp_root)
    assert len(left) == 1, left

    with pytest.raises(FluxError, match="FLX-3407"):
        replay_clone(
            recorded.bundle,
            run_id=recorded.run_id,
            state_dir=recorded.state,
            through=1,
            assert_head="sha256:" + "0" * 64,
        )
    assert _scratch_dirs(temp_root) == []


def test_a_living_owners_scratch_is_kept_and_swept_once_it_is_killed(temp_root: Path) -> None:
    child = subprocess.Popen(
        [sys.executable, "-c", _HOLDS_SCRATCH],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        env=_child_env(temp_root),
    )
    try:
        assert child.stdout is not None
        held = Path(child.stdout.readline().decode().strip())
        (held / "inside").write_text("x", "utf-8")
        scratch_mod.sweep()
        assert held.is_dir() and (held / "inside").read_text("utf-8") == "x"
    finally:
        child.kill()
        child.wait(timeout=60)
    assert held.is_dir()
    scratch_mod.sweep()
    assert not held.exists()


def _left(root: Path, *, age_s: float = 0.0, marked: bool = False) -> Path:
    """A ``flux-clone-*`` directory as a dead owner leaves it: a run inside, marked or not, *age_s* old."""
    left = Path(tempfile.mkdtemp(prefix=PREFIX, dir=root))
    (left / "runs").mkdir()
    (left / "runs" / "plan.json").write_text("{}", "utf-8")
    if marked:
        (left / scratch_mod.MARKER).write_bytes(os.uname().nodename.encode())
    when = time.time() - age_s
    os.utime(left, (when, when))
    return left


def test_a_directory_an_older_engine_left_is_swept_once_it_is_a_day_old(temp_root: Path) -> None:
    old = _left(temp_root, age_s=scratch_mod.UNMARKED_AGE_S + 60)
    young = _left(temp_root, age_s=60)
    scratch_mod.sweep()
    assert not old.exists()
    # No marker and younger than a day: perhaps an older engine still using it without a lock.
    assert (young / "runs" / "plan.json").is_file()


def test_a_marked_directory_whose_lock_is_free_is_swept_at_once(temp_root: Path) -> None:
    left = _left(temp_root, marked=True)
    scratch_mod.sweep()
    assert not left.exists()


def test_only_the_names_mkdtemp_makes_are_swept(temp_root: Path) -> None:
    kept = []
    for name in (
        f"{PREFIX}notes",
        f"{PREFIX}ABCDEFGH",
        f"{PREFIX}abcdefghi",
        "flux-clonexabcdefgh",
    ):
        path = temp_root / name
        path.mkdir(mode=0o700)
        (path / scratch_mod.MARKER).write_bytes(b"")
        kept.append(path)
    scratch_mod.sweep()
    assert all(path.is_dir() for path in kept)


def test_a_directory_that_is_not_mode_0700_is_kept(temp_root: Path) -> None:
    left = _left(temp_root, marked=True)
    left.chmod(0o755)
    scratch_mod.sweep()
    assert left.is_dir()


def test_the_sweep_follows_no_link_and_removes_no_plain_file(
    temp_root: Path, tmp_path: Path
) -> None:
    target = tmp_path / "elsewhere"
    target.mkdir(mode=0o700)
    (target / "kept").write_text("x", "utf-8")
    (target / scratch_mod.MARKER).write_bytes(b"")
    (temp_root / f"{PREFIX}linklink").symlink_to(target, target_is_directory=True)
    (temp_root / f"{PREFIX}filefile").write_text("y", "utf-8")
    (temp_root / "other-dir").mkdir()
    scratch_mod.sweep()
    assert (target / "kept").read_text("utf-8") == "x"
    assert (temp_root / f"{PREFIX}linklink").is_symlink()
    assert (temp_root / f"{PREFIX}filefile").read_text("utf-8") == "y"
    assert (temp_root / "other-dir").is_dir()


def test_a_temporary_directory_that_is_a_link_is_swept_through(
    temp_root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    left = _left(temp_root, marked=True)
    link = tmp_path / "tmp-link"
    link.symlink_to(temp_root, target_is_directory=True)
    monkeypatch.setattr(tempfile, "tempdir", str(link))
    with scratch_mod.scratch_directory() as held:
        assert held.parent == link and not left.exists()


def test_a_directory_another_user_owns_is_kept(
    temp_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    left = _left(temp_root, marked=True)
    monkeypatch.setattr(scratch_mod, "_safe_parent", lambda _status: True)
    me = os.getuid()
    monkeypatch.setattr(scratch_mod.os, "getuid", lambda: me + 1)
    scratch_mod.sweep()
    assert left.is_dir()


@pytest.mark.parametrize("mode", [0o770, 0o777])
def test_no_sweep_where_another_user_could_rename_an_entry(temp_root: Path, mode: int) -> None:
    left = _left(temp_root, marked=True)
    temp_root.chmod(mode)
    try:
        scratch_mod.sweep()
        assert left.is_dir()
        temp_root.chmod(mode | 0o1000)
        scratch_mod.sweep()
        assert not left.exists()
    finally:
        temp_root.chmod(0o700)


def test_a_sticky_temporary_directory_counts_only_when_root_or_the_user_owns_it() -> None:
    me = os.getuid()

    def status(mode: int, uid: int) -> os.stat_result:
        return os.stat_result((stat.S_IFDIR | mode, 0, 0, 0, uid, 0, 0, 0, 0, 0))

    assert scratch_mod._safe_parent(status(0o1777, 0))
    assert scratch_mod._safe_parent(status(0o1777, me))
    assert not scratch_mod._safe_parent(status(0o1777, me + 1))
    assert scratch_mod._safe_parent(status(0o700, me))
    assert not scratch_mod._safe_parent(status(0o777, me))
    assert not scratch_mod._safe_parent(status(0o700, me + 1))


def _marked_otherwise(root: Path, *, age_s: float) -> List[Path]:
    """Directories whose marker does not name this host: another host's, cut short, a link, a FIFO."""
    other = _left(root, age_s=age_s)
    (other / scratch_mod.MARKER).write_bytes(b"another-host")
    short = _left(root, age_s=age_s)
    (short / scratch_mod.MARKER).write_bytes(b"")
    linked = _left(root, age_s=age_s)
    (linked / scratch_mod.MARKER).symlink_to(other / scratch_mod.MARKER)
    fifo = _left(root, age_s=age_s)
    os.mkfifo(fifo / scratch_mod.MARKER)
    for path in (other, short, linked, fifo):
        os.utime(path, (time.time() - age_s,) * 2)
    return [other, short, linked, fifo]


def test_a_marker_that_does_not_name_this_host_waits_a_day(temp_root: Path) -> None:
    young = _marked_otherwise(temp_root, age_s=60)
    scratch_mod.sweep()  # a FIFO marker must not hold the sweep
    assert all(path.is_dir() for path in young)
    old = _marked_otherwise(temp_root, age_s=scratch_mod.UNMARKED_AGE_S + 60)
    scratch_mod.sweep()
    assert all(path.is_dir() for path in young)
    assert not any(path.exists() for path in old)


def test_a_temporary_directory_that_cannot_be_read_back_gives_the_fresh_one_up(
    temp_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    real_stat = scratch_mod.os.stat
    failed: List[Path] = []

    def parent_gone(path: Any, *args: Any, **kwargs: Any) -> Any:
        if isinstance(path, Path) and path == temp_root and not failed:
            failed.append(path)
            raise OSError(5, "input/output error")
        return real_stat(path, *args, **kwargs)

    monkeypatch.setattr(scratch_mod, "_ours", lambda _status: False)
    monkeypatch.setattr(scratch_mod.os, "stat", parent_gone)
    with scratch_mod.scratch_directory() as held:
        assert failed and held.is_dir()


def test_a_fresh_directory_that_cannot_be_opened_or_is_not_ours_is_never_used(
    temp_root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import errno
    import fcntl

    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    swapped: List[Path] = []
    real_mkdtemp = tempfile.mkdtemp

    def planted(*args: Any, **kwargs: Any) -> str:
        made = real_mkdtemp(*args, **kwargs)
        if not swapped:
            # Another user replaces the fresh directory with a link before its owner opens it.
            swapped.append(Path(made))
            os.rmdir(made)
            os.symlink(elsewhere, made)
        return made

    def no_lock(_descriptor: int, _operation: int) -> None:
        raise OSError(errno.ENOLCK, "no locks available")

    monkeypatch.setattr(scratch_mod.tempfile, "mkdtemp", planted)
    monkeypatch.setattr(fcntl, "flock", no_lock)
    with scratch_mod.scratch_directory() as held:
        assert swapped and held != swapped[0] and not held.is_symlink()
        (held / "secret").write_text("x", "utf-8")
    assert list(elsewhere.iterdir()) == []


def test_one_sweep_looks_at_a_bounded_number_of_names(
    temp_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(scratch_mod, "_MOST_PER_SWEEP", 3)
    for _ in range(5):
        _left(temp_root, marked=True)
    scratch_mod.sweep()
    assert len(_scratch_dirs(temp_root)) == 2
    scratch_mod.sweep()
    assert _scratch_dirs(temp_root) == []


def test_a_scratch_directory_is_marked_held_and_gone_when_its_block_ends(temp_root: Path) -> None:
    with scratch_mod.scratch_directory() as held:
        assert held.parent == temp_root and held.name.startswith(PREFIX)
        assert (held / scratch_mod.MARKER).is_file()
        (held / "inside").write_text("x", "utf-8")
        scratch_mod.sweep()
        assert (held / "inside").is_file()
    assert not held.exists()
    assert _scratch_dirs(temp_root) == []


def test_two_threads_never_sweep_each_others_scratch(temp_root: Path) -> None:
    import threading

    lost: List[str] = []
    failed: List[BaseException] = []
    done: List[int] = []

    def worker() -> None:
        try:
            for _ in range(20):
                with scratch_mod.scratch_directory() as held:
                    (held / "inside").write_text("x", "utf-8")
                    scratch_mod.sweep()
                    if not (held / "inside").is_file():
                        lost.append(str(held))
            done.append(1)
        except BaseException as error:  # noqa: BLE001 - a thread's error is the test's failure
            failed.append(error)

    threads = [threading.Thread(target=worker) for _ in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=120)
    assert not any(thread.is_alive() for thread in threads)
    assert failed == [] and len(done) == 4
    assert lost == [] and _scratch_dirs(temp_root) == []


def test_a_fresh_directory_a_sweep_takes_first_is_given_up_for_another(
    temp_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = scratch_mod._hold
    calls: List[Path] = []

    def taken_once(path: Path) -> Any:
        calls.append(path)
        if len(calls) == 1:
            import shutil

            shutil.rmtree(path)  # a sweep in another process locked and removed it
            return real(path)
        return real(path)

    monkeypatch.setattr(scratch_mod, "_hold", taken_once)
    with scratch_mod.scratch_directory() as held:
        assert len(calls) == 2 and held == calls[1] and held.is_dir()
    assert _scratch_dirs(temp_root) == []


def test_a_fresh_directory_whose_name_moves_before_its_lock_is_given_up(
    temp_root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    real_open = scratch_mod.os.open
    moved: List[Path] = []

    def swap_then_open(path: Any, flags: int, *args: Any, **kwargs: Any) -> int:
        descriptor = real_open(path, flags, *args, **kwargs)
        if not moved and isinstance(path, Path) and path.name.startswith(PREFIX):
            moved.append(path)
            path.rename(tmp_path / "moved-away")
            path.mkdir(mode=0o700)
        return descriptor

    monkeypatch.setattr(scratch_mod.os, "open", swap_then_open)
    with scratch_mod.scratch_directory() as held:
        assert moved and held != moved[0]
    assert (tmp_path / "moved-away").is_dir()


def test_a_file_system_with_no_lock_uses_the_directory_unlocked(
    temp_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import errno
    import fcntl

    left = _left(temp_root, marked=True)

    def no_lock(_descriptor: int, _operation: int) -> None:
        raise OSError(errno.ENOLCK, "no locks available")

    monkeypatch.setattr(fcntl, "flock", no_lock)
    with scratch_mod.scratch_directory() as held:
        assert held.is_dir()
        assert left.is_dir()  # nothing is swept that cannot be locked
    assert not held.exists()
    assert _scratch_dirs(temp_root) == [left.name]


def test_the_owner_waits_out_a_sweeps_brief_lock_and_gives_up_a_held_one(
    temp_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import errno
    import fcntl

    real_flock = fcntl.flock
    busy = {"left": 3}

    def briefly_held(descriptor: int, operation: int) -> None:
        if busy["left"] > 0:
            busy["left"] -= 1
            raise BlockingIOError(errno.EWOULDBLOCK, "held")
        real_flock(descriptor, operation)

    monkeypatch.setattr(scratch_mod, "_LOCK_PAUSE_S", 0.0)
    monkeypatch.setattr(fcntl, "flock", briefly_held)
    with scratch_mod.scratch_directory() as held:
        assert busy["left"] == 0 and (held / scratch_mod.MARKER).is_file()

    def always_held(_descriptor: int, _operation: int) -> None:
        raise BlockingIOError(errno.EWOULDBLOCK, "held")

    monkeypatch.setattr(fcntl, "flock", always_held)
    monkeypatch.setattr(scratch_mod, "_LOCK_TRIES", 2)
    with pytest.raises(OSError, match="no scratch directory could be held"):
        with scratch_mod.scratch_directory():
            pass
    assert _scratch_dirs(temp_root) == []


def test_a_mount_that_keeps_no_mode_or_owner_uses_the_directory_unlocked(
    temp_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(scratch_mod, "_ours", lambda _status: False)
    with scratch_mod.scratch_directory() as held:
        assert held.is_dir() and not (held / scratch_mod.MARKER).exists()
    assert _scratch_dirs(temp_root) == []


def test_a_marker_that_cannot_be_written_leaves_the_directory_held(
    temp_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import errno

    real_open = scratch_mod.os.open

    def full(path: Any, flags: int, *args: Any, **kwargs: Any) -> int:
        if path == scratch_mod.MARKER and flags & os.O_CREAT:
            raise OSError(errno.ENOSPC, "no space left on device")
        return real_open(path, flags, *args, **kwargs)

    monkeypatch.setattr(scratch_mod.os, "open", full)
    with scratch_mod.scratch_directory() as held:
        assert held.is_dir() and not (held / scratch_mod.MARKER).exists()
        scratch_mod.sweep()
        assert held.is_dir()
    assert _scratch_dirs(temp_root) == []


def test_the_sweep_runs_before_a_scratch_directory_is_made(temp_root: Path) -> None:
    left = _left(temp_root, marked=True)
    with scratch_mod.scratch_directory() as held:
        assert not left.exists() and held.is_dir()


def test_a_failing_sweep_never_fails_the_clone(
    temp_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(_status: object) -> bool:
        raise PermissionError(13, "denied")

    monkeypatch.setattr(scratch_mod, "_safe_parent", broken)
    with scratch_mod.scratch_directory() as held:
        assert held.is_dir()
    assert not held.exists()
