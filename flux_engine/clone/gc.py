# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""``clone gc``: the explicit collection of forks whose expiry has passed.

``clone fork --ttl`` only stamps an expiry in a fork's ``clone.json`` (``fork.expires``). Nothing
deletes a fork but this sweep, run on purpose, which is Neon's branch expiry as a separate, explicit
step, with ``git worktree prune``'s habits: a ``--dry-run`` that lists what would go, and a tree
that is locked is skipped.

Each path is a clone directory, or a folder whose immediate children are clone directories (one level;
a child that is not a clone is skipped without a word). A clone is removed only when every one of
these holds:

* its ``fork.expires`` is at or before now. A clone with no expiry, which is every clone that is not a
  fork and a fork made without ``--ttl``, is never removed;
* no writer holds its lock. A clone a writer holds is kept as running, without waiting for it. A check of
  whether a clone runs holds the lock for an instant too, and a sweep waits that out for up to a second;
* the user running the sweep owns it, and neither it nor the folder it is in grants group or other
  write permission (another user could swap an entry under the sweep);
* nothing in it is a link, a pipe, a device or any other entry that is not a plain file or directory,
  and nothing in it is a file or directory the clone layout does not write. A clone that holds one is
  kept where it is, and the reason names it.

**Removal never follows a link.** The clone directory is opened without following a link and locked,
its name is checked to still be the directory it opened, and it is renamed (one atomic step, in the
same folder) to a hidden staged name, ``.flux-gc-`` and 16 hex digits. Then only the names the clone
layout writes are unlinked, each through the descriptor of the directory that holds it, so no name is
looked up through a path again: ``clone.json`` first, so a clone cut off part way is no longer a
clone, then the segments, the checkpoint store, the control files and the rest. This is the shape of
CPython's link-safe ``shutil.rmtree`` (bpo-4489). Anything else that is inside stays, and the staged
directory is reported kept, with what is left. If the staged name turns out to hold another
directory than the one checked (the name was swapped in between), that directory is renamed back and
nothing is removed. A staged directory a cut sweep left behind is finished by the next sweep of its
folder, or by a sweep that names it, the same way, while it still holds ``clone.json``,
``leaves.ndjson`` or ``segments``; one that holds none of them is not shown to have been a clone and
is kept.

The sweep reads the clock only to compare it with an expiry. It runs only where a directory can be
addressed by descriptor (POSIX).
"""

from __future__ import annotations

import errno
import json
import os
import re
import secrets
import stat
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import (
    Any,
    Callable,
    Dict,
    List,
    Mapping,
    Optional,
    Pattern,
    Sequence,
    Set,
    Tuple,
    Union,
)

from flux_engine.api.accuracy import IDENTIFIER_PATTERN
from flux_engine.clone.calls import OUTCOMES_DIR, OUTCOMES_INDEX
from flux_engine.clone.directory import (
    _LOCK_RETRY_SECONDS,
    _LOCK_RETRY_STEP,
    CONTROL_FILES,
    MAX_FILE_BYTES,
    _check_manifest,
    _is_staged,
)
from flux_engine.clone.run import CloneUsageError, WallClock

__all__ = ["GcEntry", "GcReport", "collect", "remove_layout", "remove_layout_at", "safe_folder"]

#: The name a clone is renamed to before its layout is removed: a hidden name, and one only a sweep makes.
_STAGED = re.compile(r"\A\.flux-gc-[0-9a-f]{16}\Z")
_STAGED_PREFIX = ".flux-gc-"

_DIRECTORY_FLAGS = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)
#: The errnos that mean another open description holds the lock.
_HELD = frozenset({errno.EWOULDBLOCK, errno.EAGAIN})

_Rules = Tuple[Tuple[Pattern[str], str], ...]


def _names(*names: str) -> Pattern[str]:
    return re.compile(r"\A(?:" + "|".join(re.escape(name) for name in names) + r")\Z")


#: The layout a clone directory writes, one entry per directory kind: the file names it may hold and
#: the directory names it may hold, each with the kind that directory has. Staged names a cut write
#: leaves (``.<hex>.tmp``) are the layout's too, at every level.
_LEVELS: Dict[str, Tuple[Pattern[str], _Rules]] = {
    "root": (
        _names(
            "source.json",
            "clone.json",
            "leaves.ndjson",
            "entries.ndjson",
            OUTCOMES_INDEX,
            "checkpoints.json",
            *CONTROL_FILES,
        ),
        (
            (_names("segments"), "segments"),
            (_names("checkpoints", OUTCOMES_DIR), "store"),
        ),
    ),
    "segments": (re.compile(r"\A[0-9]{12}\.manifest\.json\Z"), ((_names("streams"), "streams"),)),
    "streams": (re.compile(r"\A(?!x)x"), ((IDENTIFIER_PATTERN, "stream"),)),
    "stream": (re.compile(r"\A[0-9]{12}\.ndjson\Z"), ()),
    "store": (_names("oci-layout", "index.json"), ((_names("blobs"), "blobs"),)),
    "blobs": (re.compile(r"\A(?!x)x"), ((_names("sha256"), "sha256"),)),
    "sha256": (re.compile(r"\A[0-9a-f]{64}\Z"), ()),
}


@dataclass(frozen=True)
class GcEntry:
    """One clone the sweep looked at: where it is, its id when it reads, why it was kept, its expiry."""

    path: str
    clone_id: Optional[str] = None
    reason: Optional[str] = None
    #: ``fork.expires`` in milliseconds; ``None`` for a clone with none.
    expires_ms: Optional[int] = None

    def as_document(self) -> Dict[str, Any]:
        return {
            "path": self.path,
            "cloneId": self.clone_id,
            "reason": self.reason,
            "expires": None if self.expires_ms is None else str(self.expires_ms),
        }


@dataclass(frozen=True)
class GcReport:
    """What a sweep did: the clones removed (or, on a dry run, that would be), kept with a reason, and not yet expired."""

    removed: Tuple[GcEntry, ...] = ()
    kept: Tuple[GcEntry, ...] = ()
    not_expired: Tuple[GcEntry, ...] = ()
    dry_run: bool = False

    def as_document(self) -> Dict[str, Any]:
        return {
            "dryRun": self.dry_run,
            "removed": [entry.as_document() for entry in self.removed],
            "kept": [entry.as_document() for entry in self.kept],
            "notExpired": [entry.as_document() for entry in self.not_expired],
        }


def _errno_name(error: OSError) -> str:
    return errno.errorcode.get(error.errno or 0, "OSError")


def _user() -> int:
    return os.geteuid()


def _same(first: os.stat_result, second: os.stat_result) -> bool:
    return (first.st_dev, first.st_ino) == (second.st_dev, second.st_ino)


def safe_folder(info: os.stat_result) -> bool:
    """Whether no other user can rename an entry of the folder *info*: ours and closed to group and other, or sticky."""
    if info.st_mode & stat.S_ISVTX:
        return info.st_uid in (0, _user())
    return info.st_uid == _user() and not info.st_mode & (stat.S_IWGRP | stat.S_IWOTH)


class _Found:
    """What a walk met that it did not remove: entries that are not plain, and names the layout does not write."""

    def __init__(self) -> None:
        self.offenders: List[str] = []
        self.extras: List[str] = []

    def left(self) -> List[str]:
        return self.offenders + self.extras


def _kind_of(rules: _Rules, name: str) -> Optional[str]:
    for pattern, kind in rules:
        if pattern.fullmatch(name):
            return kind
    return None


def _walk(fd: int, kind: str, prefix: str, *, remove: bool, found: _Found) -> None:
    """Look at the directory *fd*, of layout *kind*; with *remove*, unlink the layout's own names.

    Every name is looked at with ``lstat`` through *fd* and opened, when it is a directory, with
    ``O_NOFOLLOW`` and checked to be the entry that was looked at, so a name swapped for a link
    between the two is met as one. A link, a pipe, a device or an entry another user owns is an
    offender and a name the layout does not write is an extra; neither is touched.
    """
    files, rules = _LEVELS[kind]
    try:
        names = os.listdir(fd)
    except OSError:
        found.offenders.append(prefix or ".")
        return
    for name in sorted(names, key=lambda item: (item != "clone.json", item)):
        _visit(fd, name, prefix + name, files, rules, remove=remove, found=found)


def _visit(
    fd: int,
    name: str,
    shown: str,
    files: Pattern[str],
    rules: _Rules,
    *,
    remove: bool,
    found: _Found,
) -> None:
    """Look at one *name* of the directory *fd*: walk a directory, record what is not plain, unlink a layout file."""
    try:
        info = os.stat(name, dir_fd=fd, follow_symlinks=False)
    except FileNotFoundError:
        return
    except OSError:
        found.offenders.append(shown)
        return
    if info.st_uid != _user():
        found.offenders.append(shown)
    elif stat.S_ISDIR(info.st_mode):
        _walk_directory(fd, name, info, rules, shown, remove=remove, found=found)
    elif not stat.S_ISREG(info.st_mode):
        found.offenders.append(shown)
    elif not (files.fullmatch(name) or _is_staged(name)):
        found.extras.append(shown)
    elif remove:
        try:
            os.unlink(name, dir_fd=fd)
        except FileNotFoundError:
            pass
        except OSError:
            found.offenders.append(shown)


def _walk_directory(
    parent: int,
    name: str,
    info: os.stat_result,
    rules: _Rules,
    shown: str,
    *,
    remove: bool,
    found: _Found,
) -> None:
    kind = _kind_of(rules, name)
    if kind is None:
        found.extras.append(shown + "/")
        return
    try:
        child = os.open(name, _DIRECTORY_FLAGS, dir_fd=parent)
    except OSError:
        found.offenders.append(shown)
        return
    try:
        if not _same(os.fstat(child), info):
            found.offenders.append(shown)
            return
        _walk(child, kind, shown + "/", remove=remove, found=found)
    finally:
        os.close(child)
    if remove:
        try:
            os.rmdir(name, dir_fd=parent)
        except OSError:
            pass  # it still holds what was left, which is already in *found*


def remove_layout(root: Union[str, Path]) -> List[str]:
    """Remove the names the clone layout writes under *root*, never following a link; what is left, by name.

    *root* itself is not removed. For a clone whose start failed after it wrote something.
    """
    descriptor = os.open(root, _DIRECTORY_FLAGS)
    try:
        return remove_layout_at(descriptor)
    finally:
        os.close(descriptor)


def remove_layout_at(descriptor: int) -> List[str]:
    """:func:`remove_layout` for a directory already open as *descriptor*, so no path is looked up again."""
    found = _Found()
    _walk(descriptor, "root", "", remove=True, found=found)
    return found.left()


def _read_manifest(fd: int) -> Tuple[str, Any]:
    """``clone.json`` of the clone directory *fd*: ``("ok", manifest)``, ``("absent", None)`` or ``("bad", why)``."""
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        descriptor = os.open("clone.json", flags, dir_fd=fd)
    except FileNotFoundError:
        return "absent", None
    except OSError:
        return "bad", "clone.json cannot be opened (a link, or not readable)"
    try:
        info = os.fstat(descriptor)
        if not stat.S_ISREG(info.st_mode) or info.st_size > MAX_FILE_BYTES:
            return "bad", "clone.json is not a plain file of a size a clone writes"
        data = os.read(descriptor, info.st_size + 1)
    finally:
        os.close(descriptor)
    try:
        manifest = json.loads(data.decode("utf-8"))
        _check_manifest(manifest)
    except (
        Exception
    ):  # noqa: BLE001 - any crafted document is a clone that is kept, never a sweep that stops
        return "bad", "clone.json does not read as a clone manifest"
    return "ok", manifest


def _ask(fd: int, operation: int) -> bool:
    """Ask for a lock on the directory *fd* without blocking; ``False`` when another holder refuses it."""
    import fcntl

    try:
        fcntl.flock(fd, operation | fcntl.LOCK_NB)
    except OSError as error:
        if error.errno in _HELD:
            return False
        raise
    return True


def _lock(fd: int, holder: str = "a writer") -> Optional[str]:
    """Take the writer's lock on the directory *fd*: ``None`` when it is taken, else why it is not.

    A writer and another sweep, which *holder* names, hold it exclusively, and a liveness probe
    (:func:`~flux_engine.clone.directory.writer_lock_held`) shares it for an instant. So a lock that is
    refused is asked for shared: refused again, a writer or a sweep has it, and that is said at once.
    Granted, only probes had it, and the lock is asked for again, for as long as a writer that starts
    waits a probe out.
    """
    import fcntl

    deadline = time.monotonic() + _LOCK_RETRY_SECONDS
    while not _ask(fd, fcntl.LOCK_EX):
        if not _ask(fd, fcntl.LOCK_SH):
            return f"running: {holder} holds its lock"
        fcntl.flock(fd, fcntl.LOCK_UN)
        if time.monotonic() >= deadline:
            return "another process kept looking at it, so it is left as it is: sweep it again"
        time.sleep(_LOCK_RETRY_STEP)
    return None


def _has_manifest(descriptor: int) -> bool:
    """Whether the directory *descriptor* has a ``clone.json`` entry, read by name only."""
    try:
        os.stat("clone.json", dir_fd=descriptor, follow_symlinks=False)
    except OSError:
        return False
    return True


#: The names a staged directory must still hold, one of them, before a sweep finishes it: a cut sweep
#: removes ``clone.json`` first and ``segments`` after ``leaves.ndjson``, so a leftover of a clone
#: holds one of them until little is left, and a directory that merely has a staged name holds none.
_CLONE_MARKS = ("clone.json", "leaves.ndjson", "segments")
_NO_CLONE_MARK = (
    "it holds no clone.json, leaves.ndjson or segments, so nothing shows it was a clone; "
    "it is left as it is"
)


def _shows_a_clone(descriptor: int) -> bool:
    """Whether the directory *descriptor* holds an entry named as one of :data:`_CLONE_MARKS`."""
    for name in _CLONE_MARKS:
        try:
            os.stat(name, dir_fd=descriptor, follow_symlinks=False)
        except OSError:
            continue
        return True
    return False


def _distrust(info: os.stat_result) -> Optional[str]:
    """Why the clone directory *info* is not one this user may remove, or ``None``."""
    if info.st_uid != _user():
        return "it is not owned by you"
    if info.st_mode & (stat.S_IWGRP | stat.S_IWOTH):
        return "it grants group or other write permission"
    return None


def _clip(names: Sequence[str]) -> str:
    shown = ", ".join(names[:5])
    return shown if len(names) <= 5 else f"{shown} and {len(names) - 5} more"


class _Sweep:
    """One sweep: the clock reading, the lists it fills and the directories it has already met."""

    def __init__(self, now_ms: int, dry_run: bool) -> None:
        self.now = now_ms
        self.dry_run = dry_run
        self.removed: List[GcEntry] = []
        self.kept: List[GcEntry] = []
        self.not_expired: List[GcEntry] = []
        self.seen: Set[Tuple[int, int]] = set()

    def report(self) -> GcReport:
        return GcReport(
            tuple(self.removed), tuple(self.kept), tuple(self.not_expired), self.dry_run
        )

    # -- one path ---------------------------------------------------------------------------

    def require(self, raw: Union[str, Path]) -> None:
        """Look at *raw* once, before any sweep removes anything: a path that cannot be looked at is a usage error."""
        path = Path(os.path.abspath(raw))
        try:
            os.lstat(path)
        except OSError as error:
            raise CloneUsageError(
                f"{path} cannot be looked at ({errno.errorcode.get(error.errno or 0, 'OSError')})"
            ) from None

    def path(self, raw: Union[str, Path]) -> None:
        path = Path(os.path.abspath(raw))
        try:
            info = os.lstat(path)
        except OSError as error:
            # It was there when the sweep began and an earlier removal or another process took it.
            self.kept.append(
                GcEntry(
                    str(path),
                    reason=f"it could not be looked at when its turn came ({_errno_name(error)})",
                )
            )
            return
        if stat.S_ISLNK(info.st_mode):
            self.kept.append(
                GcEntry(str(path), reason="it is a link, which a sweep does not follow")
            )
            return
        if not stat.S_ISDIR(info.st_mode):
            self.kept.append(GcEntry(str(path), reason="it is not a directory"))
            return
        if _STAGED.fullmatch(path.name):
            self._leftover(path)
        elif os.path.lexists(path / "clone.json"):
            self._one(path)
        else:
            self._folder(path)

    def _in_its_folder(self, path: Path, act: Callable[[int, str, str], None]) -> None:
        """Run *act* on the entry *path* names, through a descriptor of the folder that holds it."""
        folder = self._open_folder(path.parent, str(path), follow=True)
        if folder is None:
            return
        try:
            act(folder, path.name, str(path))
        finally:
            os.close(folder)

    def _leftover(self, path: Path) -> None:
        """A staged directory named by itself: finished as a sweep of its folder finishes it."""
        self._in_its_folder(path, self._staged)

    def _one(self, path: Path) -> None:
        self._in_its_folder(path, self._consider)

    def _folder(self, path: Path) -> None:
        folder = self._open_folder(path, str(path), follow=False)
        if folder is None:
            return
        try:
            for name in sorted(os.listdir(folder)):
                shown = str(path / name)
                if _STAGED.fullmatch(name):
                    self._staged(folder, name, shown)
                else:
                    self._consider(folder, name, shown, quiet=True)
        finally:
            os.close(folder)

    def _open_folder(self, path: Path, shown: str, *, follow: bool) -> Optional[int]:
        """A descriptor of the folder in which names are renamed, or ``None`` (and a kept entry) when it is not safe."""
        flags = _DIRECTORY_FLAGS if not follow else _DIRECTORY_FLAGS & ~getattr(os, "O_NOFOLLOW", 0)
        try:
            descriptor = os.open(path, flags)
        except OSError:
            self.kept.append(GcEntry(shown, reason="its folder cannot be opened"))
            return None
        if not safe_folder(os.fstat(descriptor)):
            os.close(descriptor)
            self.kept.append(
                GcEntry(
                    shown,
                    reason="its folder is not yours alone: others could rename an entry in it",
                )
            )
            return None
        return descriptor

    # -- one clone --------------------------------------------------------------------------

    def _open(self, folder: int, name: str) -> Optional[Tuple[int, os.stat_result]]:
        """A descriptor of the real directory *name* in *folder*, with the status it had; ``None`` for anything else."""
        try:
            before = os.stat(name, dir_fd=folder, follow_symlinks=False)
        except OSError:
            return None
        if not stat.S_ISDIR(before.st_mode):
            return None
        try:
            descriptor = os.open(name, _DIRECTORY_FLAGS, dir_fd=folder)
        except OSError:
            return None
        if not _same(os.fstat(descriptor), before):
            os.close(descriptor)
            return None
        return descriptor, before

    def _consider(self, folder: int, name: str, shown: str, *, quiet: bool = False) -> None:
        opened = self._open(folder, name)
        if opened is None:
            if not quiet:
                self.kept.append(GcEntry(shown, reason="it is not a directory of its own"))
            return
        descriptor, info = opened
        try:
            distrust = _distrust(info)
            if distrust is not None:
                # Another user's directory, or one others can write to: its clone.json is not parsed.
                if not _has_manifest(descriptor):
                    if not quiet:
                        self.kept.append(GcEntry(shown, reason="it is not a clone directory"))
                    return
                self.kept.append(GcEntry(shown, reason=distrust))
                return
            state, content = _read_manifest(descriptor)
            if state == "absent":
                if not quiet:
                    self.kept.append(GcEntry(shown, reason="it is not a clone directory"))
                return
            if state == "bad":
                self.kept.append(GcEntry(shown, reason=str(content)))
                return
            try:
                self._decide(folder, descriptor, info, name, shown, content)
            except (OSError, ValueError, KeyError, TypeError, OverflowError) as error:
                # One entry that cannot be decided is kept, with a reason that names no value of it.
                self.kept.append(
                    GcEntry(
                        shown,
                        str(content.get("cloneId")),
                        f"it could not be swept ({type(error).__name__}); it is left as it is",
                    )
                )
        finally:
            os.close(descriptor)

    def _decide(
        self,
        folder: int,
        descriptor: int,
        info: os.stat_result,
        name: str,
        shown: str,
        manifest: Mapping[str, Any],
    ) -> None:
        key = (info.st_dev, info.st_ino)
        if key in self.seen:
            return
        self.seen.add(key)
        clone_id = str(manifest["cloneId"])
        fork = manifest.get("fork")
        expires = None if fork is None or fork["expires"] is None else int(fork["expires"])
        if expires is None or expires > self.now:
            self.not_expired.append(GcEntry(shown, clone_id, None, expires))
            return

        def keep(reason: str, where: str = shown) -> None:
            self.kept.append(GcEntry(where, clone_id, reason, expires))

        if info.st_uid != _user():
            keep("it is not owned by you")
            return
        if info.st_mode & (stat.S_IWGRP | stat.S_IWOTH):
            keep("it grants group or other write permission")
            return
        held = _lock(descriptor)
        if held is not None:
            keep(held)
            return
        # The lock goes with the descriptor, which the caller closes.
        if not _same(os.stat(name, dir_fd=folder, follow_symlinks=False), os.fstat(descriptor)):
            keep("it moved while it was looked at")
            return
        found = _Found()
        _walk(descriptor, "root", "", remove=False, found=found)
        if found.offenders:
            keep(
                "it holds a link or an entry that is not a plain file or directory: "
                + _clip(found.offenders)
            )
            return
        if found.extras:
            keep(
                "it holds what the clone layout does not write, so it is left as it is: "
                + _clip(found.extras)
            )
            return
        if self.dry_run:
            self.removed.append(GcEntry(shown, clone_id, None, expires))
            return
        staged = _STAGED_PREFIX + secrets.token_hex(8)
        os.rename(name, staged, src_dir_fd=folder, dst_dir_fd=folder)
        left = str(Path(shown).parent / staged)
        if not _same(os.stat(staged, dir_fd=folder, follow_symlinks=False), os.fstat(descriptor)):
            # The name was swapped after it was checked, so the rename took another directory:
            # it goes back, and nothing is removed.
            try:
                os.rename(staged, name, src_dir_fd=folder, dst_dir_fd=folder)
            except OSError:
                keep("it moved while it was looked at, and what took its name is left here", left)
                return
            keep("it moved while it was looked at")
            return
        self._empty(folder, descriptor, staged, left, GcEntry(shown, clone_id, None, expires))

    def _empty(self, folder: int, descriptor: int, staged: str, where: str, entry: GcEntry) -> None:
        """Remove the layout from the staged directory *descriptor* and the directory; what stays is kept."""
        found = _Found()
        _walk(descriptor, "root", "", remove=True, found=found)
        left = found.left()
        if not left:
            try:
                os.rmdir(staged, dir_fd=folder)
            except OSError:
                left = ["the directory itself"]
        if left:
            self.kept.append(
                GcEntry(
                    where,
                    entry.clone_id,
                    "the clone layout is removed and this stays: " + _clip(left),
                    entry.expires_ms,
                )
            )
        else:
            self.removed.append(entry)

    # -- what a cut sweep left ------------------------------------------------------------------

    def _staged(self, folder: int, name: str, shown: str) -> None:
        """Finish the removal of a staged directory a cut sweep left in *folder*."""
        opened = self._open(folder, name)
        if opened is None:
            return
        descriptor, info = opened
        try:
            if (info.st_dev, info.st_ino) in self.seen:
                return
            self.seen.add((info.st_dev, info.st_ino))
            if _distrust(info) is not None:
                self.kept.append(GcEntry(shown, None, "it is not yours alone"))
                return
            if not _shows_a_clone(descriptor):
                self.kept.append(GcEntry(shown, None, _NO_CLONE_MARK))
                return
            state, content = _read_manifest(descriptor)
            clone_id = str(content["cloneId"]) if state == "ok" else None
            entry = GcEntry(shown, clone_id)
            held = _lock(descriptor, "another sweep")
            if held is not None:
                self.kept.append(GcEntry(shown, clone_id, held))
                return
            found = _Found()
            _walk(descriptor, "root", "", remove=False, found=found)
            if found.offenders:
                self.kept.append(
                    GcEntry(
                        shown,
                        clone_id,
                        "it holds a link or an entry that is not a plain file or directory: "
                        + _clip(found.offenders),
                    )
                )
                return
            if self.dry_run:
                if found.extras:
                    reason = "it would stay: " + _clip(found.extras)
                    self.kept.append(GcEntry(shown, clone_id, reason))
                else:
                    self.removed.append(entry)
                return
            self._empty(folder, descriptor, name, shown, entry)
        finally:
            os.close(descriptor)


def collect(
    paths: Sequence[Union[str, Path]],
    *,
    dry_run: bool = False,
    clock: Optional[WallClock] = None,
) -> GcReport:
    """Remove the forks under *paths* whose expiry has passed; see the module docstring for what is never removed.

    Each path is a clone directory or a folder of them. With *dry_run* nothing is removed and the
    report lists what would be. Every path is looked at before the first sweep, so a path that does not exist is a usage error and nothing is removed; one that is gone by its turn is kept in the report.
    """
    if not paths:
        raise CloneUsageError("give a clone directory, or a folder of clone directories")
    if sys.platform == "win32":  # pragma: no cover - the CI matrix runs Linux and macOS
        raise CloneUsageError("clone gc needs a platform that opens a directory by descriptor")
    sweep = _Sweep((clock or WallClock()).now_ms(), dry_run)
    for raw in paths:
        sweep.require(raw)
    for raw in paths:
        sweep.path(raw)
    return sweep.report()
