# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""A private scratch directory a process holds while it lives, and the sweep of the ones a killed process left.

A clone command regenerates the recorded run in a fresh ``flux-clone-*`` directory under the
temporary directory, and a pool of workers shares what its parent hands them in a fresh
``flux-pool-*`` one (:data:`POOL_PREFIX`). Each is removed when its owner is done. A process killed with
``SIGKILL``, or with a ``SIGTERM`` that Python does not turn into an exception, never reaches that
removal, and the directory stays. So the owner holds an exclusive ``flock`` on the directory itself for
as long as it lives, and the kernel drops that lock when the owner exits, however it exits. Before it
makes its own, :func:`scratch_directory` sweeps the temporary directory: a directory with its prefix
whose lock it takes without waiting has no living owner, and it is removed while the lock is held, so
two sweeps never remove one directory twice and a living owner's directory is never touched. A sweep
looks only at the prefix it is given, so a clone's sweep never takes a pool's directory.

The sweep removes only an entry whose name is ``mkdtemp``'s (the prefix, then eight characters of its
alphabet), that is a real directory (an entry is opened with ``O_NOFOLLOW`` and never followed), that the
current user owns, whose lock it takes, and that says it is a scratch directory: an owner writes
:data:`MARKER` in it once it holds the lock, naming its host. Any other directory (no marker, as an
older engine leaves it; a marker cut short by a kill; one naming another host, whose lock this host
may not see on NFS without locking; or one naming this host under an older name) is removed only
once it is a day old, so a younger one is never taken from an owner whose lock is not seen. The sweep works through a descriptor of the temporary
directory, and checks that the name still names the directory it locked before it removes anything. A
failing sweep never fails the command. Where the file system has no ``flock``, nothing can be locked:
the owner keeps its directory unlocked and removes it when it is done, and the sweep removes nothing.
The sweep runs only in a temporary directory where no other user can rename an entry (one with the
sticky bit, or the user's own that no one else can write), takes only directories of mode ``0700``, as
``mkdtemp`` makes them, and looks at no more than :data:`_MOST_PER_SWEEP` names per command.
Windows has no lock on a directory, so there nothing is swept, and a killed process's directory stays.

A ``flock`` belongs to an open file description, not to a process, so two threads of one process that
each make a scratch directory cannot sweep each other's.
"""

from __future__ import annotations

import contextlib
import errno
import functools
import os
import re
import shutil
import stat
import sys
import tempfile
import time
from pathlib import Path
from typing import Iterator, Optional, Tuple

__all__ = ["MARKER", "POOL_PREFIX", "PREFIX", "UNMARKED_AGE_S", "scratch_directory", "sweep"]

#: The name a clone's scratch directories start with.
PREFIX = "flux-clone-"

#: The name the scratch directories of a run's pool of workers start with.
POOL_PREFIX = "flux-pool-"


@functools.lru_cache(maxsize=None)
def _name(prefix: str) -> "re.Pattern[str]":
    """The only names a sweep looks at: *prefix* and the eight characters ``tempfile.mkdtemp`` draws."""
    return re.compile(re.escape(prefix) + r"[a-z0-9_]{8}")


#: The file an owner writes in its scratch directory once it holds the lock.
MARKER = ".flux-clone-scratch"

#: The most bytes a marker holds.
_MARKER_MAX = 255

#: How old a directory with no marker must be before the sweep removes it, in seconds.
UNMARKED_AGE_S = 86_400

#: The errnos that mean another open description holds the lock; any other lock failure means the
#: file system cannot lock at all.
_HELD = frozenset({errno.EWOULDBLOCK, errno.EAGAIN})

#: How many fresh names a new scratch directory tries when each one vanishes or moves before its
#: owner has locked it.
_TRIES = 8

#: A sweep locks a fresh directory only for as long as it takes to see it has no marker and is
#: young, and then leaves it; the owner tries its lock this many times, a few milliseconds apart.
_LOCK_TRIES = 100
_LOCK_PAUSE_S = 0.005

#: The most names one sweep looks at, so a temporary directory filled with them
#: costs each command a bounded number of opens; the next command looks at the rest.
_MOST_PER_SWEEP = 256

_ROOT_FLAGS = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0)
#: An entry is never followed. The temporary directory itself may be a link (macOS's ``/tmp`` is).
_DIRECTORY_FLAGS = _ROOT_FLAGS | getattr(os, "O_NOFOLLOW", 0)


def _same(first: os.stat_result, second: os.stat_result) -> bool:
    return (first.st_dev, first.st_ino) == (second.st_dev, second.st_ino)


def _take(name: str, parent: int) -> Optional[int]:
    """A descriptor of the directory *name* in *parent* with its lock held, or ``None``.

    ``None`` when *name* is not a real directory the current user owns, when another open
    description holds its lock, or when *name* no longer names the directory once it is locked.
    """
    import fcntl

    try:
        descriptor = os.open(name, _DIRECTORY_FLAGS, dir_fd=parent)
    except OSError:
        return None
    try:
        status = os.fstat(descriptor)
        if not _ours(status):
            raise OSError("not a scratch directory of ours")
        fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if not _same(os.stat(name, dir_fd=parent, follow_symlinks=False), status):
            raise OSError("the name moved while it was locked")
        if not _says_scratch(descriptor, status):
            raise OSError("not marked and not a day old")
    except OSError:
        os.close(descriptor)
        return None
    return descriptor


def _ours(status: os.stat_result) -> bool:
    """Whether *status* is a directory the current user owns with mode ``0700``, as ``mkdtemp`` makes it."""
    return (
        stat.S_ISDIR(status.st_mode)
        and status.st_uid == os.getuid()
        and stat.S_IMODE(status.st_mode) == 0o700
    )


def _safe_parent(status: os.stat_result) -> bool:
    """Whether no other user can rename an entry of the directory *status*: sticky, or ours and not writable by others."""
    if status.st_mode & stat.S_ISVTX:
        # On a sticky directory its owner can still rename any entry, so it must be root or us.
        return status.st_uid in (0, os.getuid())
    return status.st_uid == os.getuid() and not status.st_mode & (stat.S_IWGRP | stat.S_IWOTH)


def _host() -> bytes:
    """This host's name, which a marker holds: a lock may hold on one host only (NFS without locking)."""
    return os.uname().nodename.encode("utf-8", "replace")[:_MARKER_MAX]


def _says_scratch(descriptor: int, status: os.stat_result) -> bool:
    """Whether the locked directory holds :data:`MARKER` naming this host, or is a day old.

    A directory with no marker, or a marker that is cut short, names another host or is not a plain
    file, is taken only once it is a day old: its owner may be alive on a host whose lock this one
    does not see. The marker is opened without blocking, so a FIFO there cannot hold the sweep.
    """
    return _marker_names_this_host(descriptor) or (time.time() - status.st_mtime >= UNMARKED_AGE_S)


def _marker_names_this_host(descriptor: int) -> bool:
    flags = os.O_RDONLY | os.O_NONBLOCK | getattr(os, "O_NOFOLLOW", 0)
    try:
        marker = os.open(MARKER, flags, dir_fd=descriptor)
    except OSError:
        return False
    try:
        if not stat.S_ISREG(os.fstat(marker).st_mode):
            return False
        return os.read(marker, _MARKER_MAX + 1) == _host()
    except OSError:
        return False
    finally:
        os.close(marker)


def sweep(root: Optional[Path] = None, *, prefix: str = PREFIX) -> None:
    """Remove every directory named from *prefix* in *root* (the temporary directory) whose owner is gone."""
    if sys.platform == "win32":  # pragma: no cover - the CI matrix runs Linux and macOS
        return
    where = Path(root) if root is not None else Path(tempfile.gettempdir())
    with contextlib.suppress(OSError):
        parent = os.open(where, _ROOT_FLAGS)
        try:
            if not _safe_parent(os.fstat(parent)):
                # Another user could rename one of our directories into a swept name.
                return
            with os.scandir(parent) as entries:
                names = [entry.name for entry in entries if _name(prefix).fullmatch(entry.name)]
            for name in names[:_MOST_PER_SWEEP]:
                held = _take(name, parent)
                if held is None:
                    continue
                try:
                    shutil.rmtree(name, dir_fd=parent, ignore_errors=True)
                finally:
                    os.close(held)
        finally:
            os.close(parent)


def _hold(path: Path) -> Tuple[str, Optional[int]]:
    """Lock the fresh directory *path*: ``("held", fd)``, ``("taken", None)`` or ``("unlockable", None)``.

    ``taken`` when it cannot be opened, is not the directory at that name (a link, or swapped),
    moved before it was locked, or stayed locked by another for half a second (it is then removed,
    best effort). ``unlockable`` when the file system has no ``flock``, or does not keep the mode
    and owner ``mkdtemp`` set (a squashing or mode-less mount) in a temporary directory no other user
    can rename entries in: the directory is used unlocked, and no sweep takes it. No sweep removes a
    fresh directory: it has no marker and is not a day old. A marker that cannot be written leaves
    the directory held and unmarked, so a sweep takes it a day after its owner is gone.
    """
    try:
        descriptor = os.open(path, _DIRECTORY_FLAGS)
    except OSError:
        return "taken", None
    try:
        status = os.fstat(descriptor)
        refused = _refuse_fresh(path, status)
    except OSError:
        refused = "taken"
    if refused is None:
        refused = _lock(descriptor)
    if refused is None and not _same_at(path, status):
        refused = "taken"  # it moved before it was locked
    if refused is not None:
        os.close(descriptor)
        if refused == "busy":
            shutil.rmtree(path, ignore_errors=True)
            refused = "taken"
        return refused, None
    _mark(descriptor)
    return "held", descriptor


def _same_at(path: Path, status: os.stat_result) -> bool:
    try:
        return _same(os.stat(path, follow_symlinks=False), status)
    except OSError:
        return False


def _refuse_fresh(path: Path, status: os.stat_result) -> Optional[str]:
    """``None`` for a fresh ``0700`` directory of ours at *path*; else why it is not locked.

    ``taken`` for anything but the directory at that name; ``unlockable`` for the directory on a
    mount that keeps no mode or owner, in a temporary directory no other user can rename entries in.
    """
    if not stat.S_ISDIR(status.st_mode) or not _same_at(path, status):
        return "taken"
    if _ours(status):
        return None
    return "unlockable" if _safe_parent(os.stat(path.parent)) else "taken"


def _lock(descriptor: int) -> Optional[str]:
    """Take the lock, trying a few times while a sweep holds it: ``None``, ``busy`` or ``unlockable``."""
    import fcntl

    for _ in range(_LOCK_TRIES):
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return None
        except OSError as error:
            if error.errno not in _HELD:
                return "unlockable"
            time.sleep(_LOCK_PAUSE_S)
    return "busy"


def _mark(descriptor: int) -> None:
    """Write :data:`MARKER`, naming this host; a marker that cannot be written leaves none."""
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
    with contextlib.suppress(OSError):
        marker = os.open(MARKER, flags, 0o600, dir_fd=descriptor)
        try:
            os.write(marker, _host())
        finally:
            os.close(marker)


@contextlib.contextmanager
def scratch_directory(*, prefix: str = PREFIX) -> Iterator[Path]:
    """A fresh directory named from *prefix*, locked while the block runs and removed when it ends.

    The temporary directory is swept first (:func:`sweep`). The directory is ``0700``, as
    ``tempfile.mkdtemp`` makes it.
    """
    if sys.platform == "win32":  # pragma: no cover - the CI matrix runs Linux and macOS
        plain = Path(tempfile.mkdtemp(prefix=prefix))
        try:
            yield plain
        finally:
            shutil.rmtree(plain, ignore_errors=True)
        return
    sweep(prefix=prefix)
    held: Optional[int] = None
    for _ in range(_TRIES):
        path = Path(tempfile.mkdtemp(prefix=prefix))
        state, held = _hold(path)
        if state == "held":
            break
        if state == "unlockable":
            # No lock on this file system: the directory is used unlocked, as before the sweep
            # existed, and no sweep can take it, since a sweep removes only what it locks.
            break
    else:
        raise OSError(f"no scratch directory could be held in {tempfile.gettempdir()}")
    try:
        yield path
    finally:
        try:
            shutil.rmtree(path, ignore_errors=True)
        finally:
            if held is not None:
                os.close(held)
