# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""A copy of one file that shares its blocks with the source where the filesystem can (the fork paragraph of ADR 0043's amendment of 2026-12-03).

A fork holds the bytes of the ticks it takes from its parent. Reading and writing them again costs
time that grows with the size of the clone; asking the filesystem for a copy-on-write clone costs
the same however large the file is, and the two files stay apart: a write to one never shows in the
other.

* **macOS (APFS):** ``clonefile(2)``, through :mod:`ctypes`, since CPython's own copy does not clone
  there (python/cpython#140489).
* **Linux (btrfs, XFS with reflinks, bcachefs, and the like):** ``ioctl(FICLONE)``, with the request number of
  the machine's architecture. A machine whose number is not known gets a plain copy.
* **Anywhere else, or when the clone is refused:** a plain copy. Only the errors that say a filesystem or a
  pair of files cannot be cloned fall back (:data:`_CANNOT_CLONE`); any other error, such as a short disk or a
  name that is taken, is the caller's. That list is shorter than the ones the tools this follows fall back on:
  coreutils 9.3 to 9.11 copy on every errno but ``EIO``, ``ENOMEM``, ``ENOSPC`` and ``EDQUOT`` for
  ``cp --reflink=auto``, and the Rust ``reflink-copy`` crate's ``reflink_or_copy`` copies on every error but
  ``NotFound``, ``PermissionDenied`` and ``AlreadyExists``. An error nobody listed stops the fork here, where
  those would copy.

The source is opened with no link followed and must be a regular file; the target is made new (it
must not exist) and is a regular file when the call returns. A target this call made and could not
finish is removed. The result is byte for byte what a plain copy makes, with the read, write and execute bits of
the source, less what the process's umask removes, and no setuid, setgid or sticky bit (a macOS clone keeps the
source's mode, and its extended attributes and access list, which a plain copy leaves behind: the engine writes
none).
"""

from __future__ import annotations

import errno
import os
import platform
import shutil
import stat
import sys
from pathlib import Path
from typing import Iterator, Optional, Tuple

from flux_engine.core.canonical import sha256_hex_chunks

__all__ = ["CopyResult", "copy_file", "identity", "supported"]

#: ``<sys/clonefile.h>``: do not follow a link at the source; do not copy the owner to the clone.
_CLONE_NOFOLLOW = 0x0001
_CLONE_NOOWNERCOPY = 0x0002
#: ``<linux/fs.h>``: ``FICLONE`` is ``_IOW(0x94, 9, int)``, and the request number depends on the machine. Most
#: architectures use the generic layout of ``<asm-generic/ioctl.h>`` (two direction bits at shift 30, "write" is 1);
#: alpha, mips, powerpc and sparc put three direction bits at shift 29 and "write" is 4.
_GENERIC_IOCTL_MACHINES = (
    "x86_64",
    "amd64",
    "i386",
    "i486",
    "i586",
    "i686",
    "aarch64",
    "arm",
    "s390",
    "riscv",
    "loongarch",
)
_OTHER_IOCTL_MACHINES = ("ppc", "powerpc", "mips", "alpha", "sparc")
_FICLONE_ARGUMENT = (4 << 16) | (0x94 << 8) | 9  # size of an int, type, number


def _ficlone_request(machine: str) -> Optional[int]:
    """The ``FICLONE`` request number of an architecture, or ``None`` for one not known: it gets a plain copy."""
    name = machine.lower()
    if name.startswith(_GENERIC_IOCTL_MACHINES):
        return (1 << 30) | _FICLONE_ARGUMENT
    if name.startswith(_OTHER_IOCTL_MACHINES):
        return (4 << 29) | _FICLONE_ARGUMENT
    return None


#: Errors that mean "this filesystem or this pair of files cannot be cloned"; the file is copied instead.
_CANNOT_CLONE = frozenset(
    code
    for code in (
        getattr(errno, name, None)
        for name in (
            "ENOTSUP",
            "EOPNOTSUPP",
            "EXDEV",
            "EINVAL",
            "ENOTTY",
            "ENOSYS",
            "EPERM",
            "EACCES",
            "EBADF",
            "ETXTBSY",
            "EMLINK",
            "EFBIG",
        )
    )
    if code is not None
)

_CHUNK = 1024 * 1024


class CopyResult:
    """How a file was copied and, when its bytes were read to copy it, their SHA-256."""

    __slots__ = ("cloned", "sha256")

    def __init__(self, cloned: bool, sha256: Optional[str]) -> None:
        #: ``True`` when the target shares the source's blocks; ``False`` for a plain copy.
        self.cloned = cloned
        #: Hex digest of the bytes read for a plain copy; ``None`` for a clone, which reads none.
        self.sha256 = sha256


#: ``(device, inode, size, modification time in ns, status change time in ns)``.
Identity = Tuple[int, int, int, int, int]


def identity(found: os.stat_result) -> Identity:
    """What names a file as the one that was checked.

    The device and inode, the size, and the modification and status-change times in ns. The status
    change time moves with any write and cannot be set back by the file's owner, as the modification
    time can.
    """
    return (found.st_dev, found.st_ino, found.st_size, found.st_mtime_ns, found.st_ctime_ns)


def supported() -> bool:
    """Whether :func:`copy_file` can be used here: a POSIX system (a plain copy is the floor)."""
    return os.name == "posix" and sys.platform != "win32"


def _libc_fclonefileat():  # type: ignore[no-untyped-def]
    """``fclonefileat`` from the libraries the process has loaded; no library is looked up by name."""
    import ctypes

    try:
        function = ctypes.CDLL(None, use_errno=True).fclonefileat
    except AttributeError:  # a system without fclonefileat: the file is copied
        raise OSError(errno.ENOSYS, "no fclonefileat in this system") from None
    function.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint32]
    function.restype = ctypes.c_int
    return function


_clonefile = None
#: ``AT_FDCWD`` on macOS: the target is named from the working folder (or by its full path).
_AT_FDCWD = -2


def _clone_macos(source_fd: int, target: Path) -> None:
    """``fclonefileat``: make *target* (new) a clone of the file open on *source_fd*; ``OSError`` on failure.

    The clone is made from the descriptor, not from the source's name, so it is the file that
    was opened and checked, whatever the name is made to mean meanwhile.
    """
    import ctypes

    global _clonefile
    if _clonefile is None:
        _clonefile = _libc_fclonefileat()
    flags = _CLONE_NOFOLLOW | _CLONE_NOOWNERCOPY
    while True:
        if _clonefile(source_fd, _AT_FDCWD, os.fsencode(target), flags) == 0:
            return
        code = ctypes.get_errno()
        if code != errno.EINTR:
            raise OSError(code, os.strerror(code), str(target))


def _mode_of(source_fd: int) -> int:
    """The permission bits of the file open on *source_fd*, without setuid, setgid or sticky."""
    return os.fstat(source_fd).st_mode & 0o777


def _clone_linux(source_fd: int, target: Path) -> None:
    """Make *target* (new) share the blocks of the file open on *source_fd*; ``OSError`` on failure."""
    import fcntl

    request = _ficlone_request(platform.machine())
    if request is None:  # nothing is made yet: the caller copies the file
        raise OSError(
            errno.ENOTSUP, "the clone request number of this machine is not known", str(target)
        )
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
    descriptor = os.open(target, flags, _mode_of(source_fd))
    try:
        fcntl.ioctl(descriptor, request, source_fd)
        os.fsync(descriptor)
    except BaseException:
        os.close(descriptor)
        target.unlink(missing_ok=True)
        raise
    os.close(descriptor)


def _copy_plain(source_fd: int, target: Path) -> str:
    """Copy the file open on *source_fd* to *target* (new), flushed; the SHA-256 of what was read."""
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
    descriptor = os.open(target, flags, _mode_of(source_fd))

    def written() -> Iterator[bytes]:
        while True:
            chunk = os.read(source_fd, _CHUNK)
            if not chunk:
                return
            view = memoryview(chunk)
            while view:
                view = view[os.write(descriptor, view) :]
            yield chunk

    try:
        digest = sha256_hex_chunks(written())
        os.fsync(descriptor)
    except BaseException:
        os.close(descriptor)
        target.unlink(missing_ok=True)
        raise
    os.close(descriptor)
    return digest


def _open_source(source: Path) -> int:
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    descriptor = os.open(source, flags)
    try:
        if not stat.S_ISREG(os.fstat(descriptor).st_mode):
            raise OSError(errno.EINVAL, "not a regular file", str(source))
    except BaseException:
        os.close(descriptor)
        raise
    return descriptor


def copy_file(source: Path, target: Path, *, expect: Optional[Identity] = None) -> CopyResult:
    """Copy the regular file *source* to the new file *target*, as a clone where it can be made.

    *target* must not exist (``FileExistsError``). A source that is a link or is not a regular file is
    refused (``OSError``). A clone that the filesystem cannot make falls back to a plain copy;
    any other error, and a plain copy that fails, leaves no *target* and raises.

    *expect* is the :func:`identity` of the file the caller has checked: a source that is another
    file, or has changed since, is refused (``EIO``), before anything is made and again once the clone
    is, so a clone is the file that was checked.
    """
    source_fd = _open_source(source)
    try:
        if expect is not None and identity(os.fstat(source_fd)) != expect:
            raise OSError(errno.EIO, "the source changed since it was checked", str(source))
        try:
            if sys.platform == "darwin":
                _clone_macos(source_fd, target)
            elif sys.platform.startswith("linux"):
                _clone_linux(source_fd, target)
            else:
                return CopyResult(False, _copy_plain(source_fd, target))
        except FileExistsError:
            raise
        except OSError as error:
            if error.errno not in _CANNOT_CLONE:
                raise
            return CopyResult(False, _copy_plain(source_fd, target))
        try:
            if expect is not None and identity(os.fstat(source_fd)) != expect:
                raise OSError(errno.EIO, "the source changed while it was cloned", str(source))
            _check_clone(source, source_fd, target)
            if sys.platform == "darwin":
                _flush(target)
        except BaseException:
            _discard(target)
            raise
        return CopyResult(True, None)
    finally:
        os.close(source_fd)


def _check_clone(source: Path, source_fd: int, target: Path) -> None:
    """The clone is a plain file of the source's size, made from the file that was opened.

    The source's name must still be the file the descriptor is open on (a name swapped for another
    file or a link while the clone was made is refused), and the clone is a regular file, not a link
    or a folder.
    """
    opened = os.fstat(source_fd)
    named = os.lstat(source)
    if (named.st_dev, named.st_ino) != (opened.st_dev, opened.st_ino):
        raise OSError(errno.EIO, "the source was replaced while it was cloned", str(source))
    found = os.lstat(target)
    if not stat.S_ISREG(found.st_mode) or found.st_size != opened.st_size:
        raise OSError(errno.EIO, "the clone is not a plain file of the source's size", str(target))


def _discard(target: Path) -> None:
    """Remove what a failed clone left at *target*: a file, a link, or a folder made from a swapped source."""
    try:
        found = os.lstat(target)
    except FileNotFoundError:
        return
    if stat.S_ISDIR(found.st_mode):
        shutil.rmtree(target, ignore_errors=True)
    else:
        target.unlink(missing_ok=True)


def _flush(target: Path) -> None:
    """Make the new file's entry durable as a plain flush does (the file's own ``fsync``)."""
    descriptor = os.open(target, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)
