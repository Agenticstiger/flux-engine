# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""Writes and reads under the state directory that never follow a link.

The state directory is where the engine records a run: ``plan.json``, the
ledgers, the emit streams, the receipt, ``EVIDENCE.md`` and the golden records.
Every one of those is a file this engine owns the name of. A link planted at
that name, by anything with write access to the directory, must not turn the
engine's write into a write somewhere else, and must not turn a read that feeds
a digest or a report into a read of some other file.

Four rules, held in one place so a call site cannot get them subtly wrong:

* **Replace, never write through.** :func:`write_text_atomic` and
  :func:`write_bytes_atomic` stage the bytes in the target's own directory and
  ``os.replace`` them over the name. A link at the name is replaced, not
  followed, and a reader never sees a half-written file.
* **Create only a name nobody holds.** :func:`write_text_new` stages the text and
  gives it the name with a hard link, which fails when the name is taken by a file,
  a directory or a link, so an owner's output never replaces anything.
* **Append only to a regular file.** :func:`open_append` and
  :func:`append_text` open with ``O_NOFOLLOW`` and check the descriptor, after
  the open, is a regular file (``FLX-2117``).
* **Read what the name holds, not what it points at.** :func:`read_bytes_nofollow`
  and :func:`read_text_nofollow` open with ``O_NOFOLLOW`` and ``O_NONBLOCK`` and
  check the descriptor is a regular file, so a name swapped for a pipe or a
  link to ``/dev/zero`` cannot hang or flood a stage.

The directories themselves are checked by :func:`require_real_directory` and
:func:`refuse_links_within` (``FLX-2118``).

This module imports ``os``, so it lives outside the kernel packages, which may
not. The kernel's writers take the writing function as an argument instead.

**What this does not close.**

* The directory checks (:func:`require_real_directory`,
  :func:`refuse_links_within`) are check, then use: a directory swapped for a link
  after the check and before the write is not caught. Closing that fully needs
  every open to be relative to a directory descriptor (``dir_fd``), which a path
  based API cannot do. The file-level checks are made on the open descriptor and
  have no such gap.
* Where ``os.open`` has no ``O_NOFOLLOW`` (Windows), the open is preceded by an
  ``lstat`` of the name, which a race can still beat.
* A Windows junction is not a symbolic link to ``lstat``. Where
  ``os.path.isjunction`` exists (Python 3.12 and later) it is checked as well;
  earlier interpreters do not see one.
"""

from __future__ import annotations

import errno
import os
import secrets
import stat
import sys
from pathlib import Path
from typing import IO, Any, BinaryIO, List, Optional, Sequence, Tuple, Union

from flux_engine.core.errors import ErrorCode, FluxError, register

__all__ = [
    "FLX_2117",
    "FLX_2118",
    "UnsafeFileError",
    "append_text",
    "is_inside",
    "is_regular_file",
    "json_lines",
    "open_append",
    "read_bytes_nofollow",
    "read_text_nofollow",
    "refuse_links_within",
    "require_real_directory",
    "sync_file",
    "write_blocks_atomic",
    "write_bytes_atomic",
    "write_text_atomic",
    "write_text_new",
]

FLX_2117: ErrorCode = register(
    "FLX-2117",
    "a run file is a link or is not a regular file",
    "The engine appends to some files of a run in place, and it reads others "
    "back to digest or to report on. It does neither through a link: a name "
    "that is a symbolic link, a directory, a pipe or a device is not the file "
    "the engine wrote, and following it would write to, or report on, some "
    "other path. The type is checked on the open descriptor, after the open, so "
    "a name swapped between a check and the open cannot slip through. Remove "
    "the entry named in the message, or delete the run directory and run "
    "`fluxsim plan` again. The files the engine writes whole are replaced "
    "rather than refused, so a link at one of those names is overwritten "
    "without its target being touched.",
)

FLX_2118: ErrorCode = register(
    "FLX-2118",
    "a state directory is a link, or holds one",
    "The directories the engine writes under (`runs/`, the run directory, "
    "`emits/` and `golden/` in the state directory, its `boundary/` directory, "
    "a file sink's stream directory and the output directory of an evidence "
    "pack) are created by the engine and hold only what it writes. One of them "
    "being a symbolic link would send every file written under it to wherever "
    "the link points, and a run directory that already holds a link would do "
    "the same for that one name. The engine refuses before it writes anything. "
    "Remove the link (the target is not touched), or choose another "
    "--state-dir or output directory.",
)

_NOFOLLOW = getattr(os, "O_NOFOLLOW", 0)
_NONBLOCK = getattr(os, "O_NONBLOCK", 0)
#: How much one read of :func:`read_bytes_nofollow` asks for when a limit is given.
_READ_PIECE = 1 << 20

#: ``fcntl`` command that makes the drive write out its own cache (51 in ``<sys/fcntl.h>``); macOS only, where ``os.fsync`` does not.
_F_FULLFSYNC: Optional[int] = 51 if sys.platform == "darwin" else None

#: What a filesystem that cannot do ``F_FULLFSYNC`` (a network mount, say) answers with.
_NO_FULL_FSYNC = frozenset({errno.ENOTSUP, errno.EOPNOTSUPP, errno.ENOTTY, errno.EINVAL})


class UnsafeFileError(FluxError, OSError):
    """``FLX-2117``, also an ``OSError``.

    The refusal is a catalogued code for the CLI and a test, and an ``OSError``
    for a caller that already treats an unreadable record as one.
    """


PathLike = Union[str, "os.PathLike[str]"]


def _is_junction(path: PathLike) -> bool:
    isjunction = getattr(os.path, "isjunction", None)
    return bool(isjunction is not None and isjunction(path))


def _lstat_is_link(path: Path) -> bool:
    """Whether *path* is a link (or a junction), for platforms whose ``open`` has no ``O_NOFOLLOW``."""
    try:
        return stat.S_ISLNK(os.lstat(path).st_mode) or _is_junction(path)
    except OSError:
        return False


def sync_file(descriptor: int, *, to_drive: bool = False) -> None:
    """Flush the file behind *descriptor*; with *to_drive*, the drive's own write cache too.

    ``os.fsync`` is enough on Linux, where it asks the drive to flush. On macOS it hands the
    bytes to the drive and returns, and the drive may still hold them in a cache that a power
    cut empties: ``fcntl(F_FULLFSYNC)`` is what asks it to write them out, and it costs
    milliseconds where ``os.fsync`` costs microseconds. So the commit points of a clone ask
    for it (*to_drive*), and the rest of the engine's writes do not. A filesystem that has
    no ``F_FULLFSYNC`` answers ``ENOTSUP``, ``ENOTTY`` or ``EINVAL``, and gets ``os.fsync``
    instead; any other error, ``EIO`` or ``ENOSPC`` for one, is the caller's. Where the drive
    cache is flushed by ``os.fsync`` already, *to_drive* is the same call.
    """
    if to_drive and _F_FULLFSYNC is not None:
        import fcntl

        while True:
            try:
                fcntl.fcntl(descriptor, _F_FULLFSYNC)
                return
            except InterruptedError:  # pragma: no cover - a signal; flush again
                continue
            except OSError as error:
                if error.errno not in _NO_FULL_FSYNC:
                    raise
                break
    os.fsync(descriptor)


def _fsync_directory(directory: Path, *, to_drive: bool = False) -> None:
    """Make a rename durable, where the platform can; best effort, as a staged write is."""
    if os.name != "posix":
        return
    try:
        descriptor = os.open(directory, os.O_RDONLY)
    except OSError:
        return
    try:
        sync_file(descriptor, to_drive=to_drive)
    except OSError:
        pass
    finally:
        os.close(descriptor)


def _short(name: str) -> str:
    """The first 100 bytes of *name*, for a staged name, as a name (a cut character is dropped)."""
    cut = os.fsencode(name)[:100]
    return os.fsdecode(cut) if name.isascii() else cut.decode("utf-8", errors="ignore")


def _create_staged(target: Path) -> Tuple[int, str]:
    """A new, exclusive, hidden staged file beside *target*: its descriptor and name."""
    flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY | _NOFOLLOW
    for _ in range(100):
        # The target's name is shortened: a staged name is longer than the name it stages, and a
        # name near the file system's limit must still be writable.
        staged = target.parent / f".{_short(target.name)}-{secrets.token_hex(8)}.tmp"
        try:
            return os.open(staged, flags, 0o666), str(staged)
        except FileExistsError:
            continue
    # Not a FileExistsError: callers read that as "the name is taken", and it is not.
    raise OSError(errno.EBUSY, f"no unused staged name beside {target}")


def _write_atomic(
    path: PathLike,
    data: Union[bytes, str, Sequence[bytes]],
    *,
    to_drive: bool = False,
    mode: Optional[int] = None,
) -> Path:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    # Created here, not by mkstemp, with the mode a plain open would ask for: the
    # kernel applies the process umask, which is read nowhere and set nowhere.
    handle, staged = _create_staged(target)
    try:
        if mode is not None and hasattr(os, "fchmod"):
            # Before the first byte, so the data is never in a file of a looser mode.
            os.fchmod(handle, mode)
        pieces: Sequence[Union[bytes, str]]
        if isinstance(data, str):
            stream: IO[Any] = os.fdopen(handle, "w", encoding="utf-8", newline="")
            pieces = (data,)
        else:
            stream = os.fdopen(handle, "wb")
            pieces = (data,) if isinstance(data, bytes) else data
        with stream:
            for piece in pieces:
                stream.write(piece)
            stream.flush()
            sync_file(stream.fileno(), to_drive=to_drive)
        os.replace(staged, target)
        _fsync_directory(target.parent, to_drive=to_drive)
    except BaseException:
        Path(staged).unlink(missing_ok=True)
        raise
    return target


def write_bytes_atomic(
    path: PathLike, data: bytes, *, to_drive: bool = False, mode: Optional[int] = None
) -> Path:
    """Write *data* to *path* through a staged file and one ``os.replace``.

    The staged file sits in the target's own directory, is synced, and takes the
    target's name in one rename: the name either is not there or holds the whole
    document, and a link at the name is replaced, not written through. Parent
    directories are created. With *to_drive* the file and the rename are flushed
    through the drive's write cache too (:func:`sync_file`), for a commit point. With
    *mode* the file has that mode, whatever the umask, from before its first byte is
    written. Returns *path*.
    """
    return _write_atomic(path, data, to_drive=to_drive, mode=mode)


def write_blocks_atomic(path: PathLike, blocks: Sequence[bytes]) -> Path:
    """:func:`write_bytes_atomic` of ``b"".join(blocks)``, written a block at a time.

    The file holds the blocks' bytes in order, and they are never joined into one more
    copy: an emit stream of a few hundred megabytes is written from the blocks it is held in.
    """
    return _write_atomic(path, blocks)


def write_text_atomic(path: PathLike, text: str) -> Path:
    """:func:`write_bytes_atomic` of *text* as UTF-8, with no newline translation."""
    return _write_atomic(path, text)


#: What ``os.link`` fails with where the file system has no hard links, or where the name may not be
#: given one: the write is refused, since the only other way to make the name is to replace one.
_NO_HARD_LINKS = frozenset(
    code
    for code in (
        getattr(errno, "ENOTSUP", None),
        getattr(errno, "EOPNOTSUPP", None),
        getattr(errno, "EPERM", None),
        getattr(errno, "EMLINK", None),
    )
    if code is not None
)


def write_text_new(path: PathLike, text: str, *, mode: Optional[int] = None) -> Path:
    """Write *text* (UTF-8) to *path*, which must not exist, in one step.

    The text is staged in the target's own directory and synced, then given the target's
    name with a hard link, which fails when the name is taken by anything at all: a file, a
    directory or a link, even a dangling one. So an existing name is never replaced and a
    link is never written through, and the name either is not there or holds the whole text.
    The directory is not created and is resolved by path, as it is for every write here. With
    *mode* the new file has that mode, whatever the umask. ``FileExistsError`` when the name is
    taken, :class:`UnsafeFileError` (``FLX-2117``) when the file system has no hard links; the
    staged file is removed either way.
    """
    target = Path(path)
    handle, staged = _create_staged(target)
    try:
        try:
            stream = os.fdopen(handle, "w", encoding="utf-8", newline="")
        except BaseException:
            os.close(handle)
            raise
        with stream:
            if mode is not None and hasattr(os, "fchmod"):
                os.fchmod(stream.fileno(), mode)
            stream.write(text)
            stream.flush()
            sync_file(stream.fileno())
            written = os.fstat(stream.fileno())
        try:
            os.link(staged, target, follow_symlinks=False)
        except NotImplementedError as error:
            raise _refusal(target, _NO_LINKS) from error
        except OSError as error:
            if error.errno in _NO_HARD_LINKS and not isinstance(error, FileExistsError):
                raise _refusal(target, _NO_LINKS) from error
            raise
        mismatch: Optional[str] = None
        try:
            found = os.lstat(target)
        except OSError:
            mismatch = "could not be inspected after it was written"
        else:
            if not stat.S_ISREG(found.st_mode) or (found.st_dev, found.st_ino) != (
                written.st_dev,
                written.st_ino,
            ):
                mismatch = "was replaced by something else while it was written"
        if mismatch is not None:
            # What was linked is not what was written (the staged name was swapped before the
            # link). It is taken off the name again, and the write has failed whatever happens to
            # that cleanup.
            try:
                Path(target).unlink(missing_ok=True)
            except OSError:
                pass
            raise _refusal(target, mismatch)
        _fsync_directory(target.parent)
    finally:
        try:
            Path(staged).unlink(missing_ok=True)
        except OSError:
            # Best effort: a staged file that cannot be removed is a leftover, and it must not
            # replace the error that brought us here, nor fail a write that is already committed.
            pass
    return target


_NO_LINKS = (
    "cannot be created: this file system may not support hard links, and a name is never replaced"
)


def _refusal(path: Path, why: str) -> UnsafeFileError:
    return UnsafeFileError(FLX_2117, f"{path}: {why}")


def open_append(path: PathLike) -> BinaryIO:
    """Open *path* for appending, creating it, and never through a link.

    ``O_NOFOLLOW`` makes the open fail on a link; the descriptor is then checked
    to be a regular file. ``FLX-2117`` otherwise. The caller closes the stream.
    """
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    if not _NOFOLLOW and _lstat_is_link(target):
        raise _refusal(target, "is a link")
    flags = os.O_WRONLY | os.O_APPEND | os.O_CREAT | _NOFOLLOW | _NONBLOCK
    try:
        descriptor = os.open(target, flags, 0o666)
    except OSError as error:
        # A link fails the open with ELOOP; a pipe with no reader fails it with
        # ENXIO; a directory with EISDIR. Name each by what it is.
        try:
            mode = os.lstat(target).st_mode
        except OSError:
            raise error from None
        if stat.S_ISLNK(mode) or _is_junction(target):
            raise _refusal(target, "is a link") from error
        if not stat.S_ISREG(mode):
            raise _refusal(target, "is not a regular file") from error
        raise
    try:
        if not stat.S_ISREG(os.fstat(descriptor).st_mode):
            raise _refusal(target, "is not a regular file")
    except BaseException:
        os.close(descriptor)
        raise
    return os.fdopen(descriptor, "ab")


def append_text(path: PathLike, text: str) -> None:
    """Append *text* (UTF-8) to *path* through :func:`open_append`."""
    with open_append(path) as stream:
        stream.write(text.encode("utf-8"))


def read_bytes_nofollow(path: PathLike, limit: Optional[int] = None) -> bytes:
    """The bytes of the regular file at *path*, read from the file that was opened.

    ``FLX-2117`` (an :class:`UnsafeFileError`, which is also an ``OSError``) for a
    name that is a link, a directory, a pipe or a device; a plain ``OSError`` for
    a name that is missing or unreadable. The type is checked on the descriptor,
    after the open, and the open does not block, so a name that is swapped for a
    pipe between a check and a read cannot hang the stage, and a link to
    ``/dev/zero`` cannot be read without end. With *limit*, at most that many bytes are read,
    so a file that grows after its size was checked is not read whole; they are read in pieces,
    so a large *limit* reserves no memory the file does not fill.
    """
    target = Path(path)
    if not _NOFOLLOW and _lstat_is_link(target):
        raise _refusal(target, "is a link")
    try:
        descriptor = os.open(target, os.O_RDONLY | _NOFOLLOW | _NONBLOCK)
    except OSError as error:
        if _lstat_is_link(target):
            raise _refusal(target, "is a link") from error
        raise
    try:
        if not stat.S_ISREG(os.fstat(descriptor).st_mode):
            raise _refusal(target, "is not a regular file")
    except BaseException:
        os.close(descriptor)
        raise
    with os.fdopen(descriptor, "rb") as stream:
        if limit is None:
            return stream.read()
        pieces: List[bytes] = []
        remaining = limit
        while remaining > 0:
            piece = stream.read(min(remaining, _READ_PIECE))
            if not piece:
                break
            pieces.append(piece)
            remaining -= len(piece)
        return b"".join(pieces)


def read_text_nofollow(path: PathLike) -> str:
    """:func:`read_bytes_nofollow` decoded as UTF-8."""
    return read_bytes_nofollow(path).decode("utf-8")


def json_lines(text: str) -> List[str]:
    """*text* split into the lines of a JSON-lines file: at ``"\\n"`` and nowhere else.

    :meth:`str.splitlines` ends a line at ``\\v``, ``\\f``, ``\\x1c`` to ``\\x1e``, ``\\x85``,
    ``\\u2028`` and ``\\u2029`` too, and the engine's writers emit the last three raw inside a
    string (canonical JSON does not escape them), so a level holding one is one line of the
    file and many for ``splitlines``. A blank line stays a blank line, so a line's place is its
    number; the empty piece after a final newline is not a line.
    """
    lines = text.split("\n")
    if lines[-1] == "":
        lines.pop()
    return lines


def _shown(path: PathLike) -> str:
    """*path* as a refusal prints it: quoted when it is not plain text, so that it stays on one line."""
    text = str(path)
    return text if text.isprintable() else repr(text)


def require_real_directory(path: PathLike, *, create: bool = False) -> Path:
    """*path* as a directory that is itself a directory, not a link to one.

    ``FLX-2118`` for a link, or for a name that exists and is not a directory.
    With *create*, a missing directory is made first (with its parents).
    """
    target = Path(path)
    if create:
        try:
            target.mkdir(parents=True, exist_ok=True)
        except FileExistsError:
            pass  # a file or a dangling link is here; the check below names it
    try:
        mode = os.lstat(target).st_mode
    except FileNotFoundError:
        return target
    if stat.S_ISLNK(mode) or _is_junction(target):
        raise FluxError(FLX_2118, f"{_shown(target)} is a link")
    if not stat.S_ISDIR(mode):
        raise FluxError(FLX_2118, f"{_shown(target)} is not a directory")
    return target


def refuse_links_within(directory: PathLike) -> None:
    """``FLX-2118`` when anything under *directory* is a link. Nothing is followed."""
    pending = [Path(directory)]
    while pending:
        current = pending.pop()
        try:
            entries = list(os.scandir(current))
        except FileNotFoundError:
            continue
        for entry in entries:
            if entry.is_symlink() or _is_junction(entry.path):
                raise FluxError(FLX_2118, f"{_shown(entry.path)} is a link")
            if entry.is_dir(follow_symlinks=False):
                pending.append(Path(entry.path))


def is_inside(path: PathLike, root: PathLike) -> bool:
    """Whether *path* is *root* or lies under it, by the file system's own identity of a directory.

    *path* and each of its ancestors are compared with *root* by ``samefile``, so a spelling the
    file system folds (letter case on macOS) names the same directory, and so does a link that
    leads into it. A name that is not there yet is judged by the ancestors it would sit under.
    """
    here = Path(path)
    for candidate in (here, *here.parents):
        try:
            if candidate == Path(root) or os.path.samefile(candidate, root):
                return True
        except OSError:
            continue
    return False


def is_regular_file(path: PathLike) -> bool:
    """Whether *path* names a regular file itself, not a link to one.

    ``Path.is_file`` follows a link, so it answers "yes" for a name that a
    read through :func:`read_bytes_nofollow` is about to refuse. A stage that
    asks whether a run file is there asks this instead.
    """
    try:
        return stat.S_ISREG(os.lstat(path).st_mode) and not _is_junction(path)
    except OSError:
        return False
