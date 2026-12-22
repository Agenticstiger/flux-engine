# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""``flux_engine.clone.cow``: a copy that shares its blocks where it can, and is a copy where it cannot."""

from __future__ import annotations

import errno
import hashlib
import os
import platform
import sys
from pathlib import Path
from typing import Any

import pytest

from flux_engine.clone import cow

pytestmark = pytest.mark.unit

posix = pytest.mark.skipif(not cow.supported(), reason="needs a POSIX system")

DATA = bytes(range(256)) * 4096  # 1 MiB: a plain copy takes it in more than one read


def _source(tmp_path: Path, data: bytes = DATA) -> Path:
    source = tmp_path / "source.ndjson"
    source.write_bytes(data)
    return source


def _refuse_clone(monkeypatch: pytest.MonkeyPatch, code: int) -> None:
    """Make the platform's clone call fail with *code*, as a filesystem that cannot clone does."""

    def refuse(*_: Any) -> None:
        raise OSError(code, os.strerror(code))

    monkeypatch.setattr(cow, "_clone_macos", refuse)
    monkeypatch.setattr(cow, "_clone_linux", refuse)


@posix
def test_a_copy_is_the_bytes_of_the_source_whether_or_not_it_is_cloned(tmp_path: Path) -> None:
    source = _source(tmp_path)
    result = cow.copy_file(source, tmp_path / "copy")
    assert (tmp_path / "copy").read_bytes() == DATA
    assert source.read_bytes() == DATA
    if result.cloned:
        assert result.sha256 is None  # a clone reads none of the bytes
    else:
        assert result.sha256 == hashlib.sha256(DATA).hexdigest()


@posix
def test_a_write_to_the_copy_never_shows_in_the_source(tmp_path: Path) -> None:
    source = _source(tmp_path)
    cow.copy_file(source, tmp_path / "copy")
    with open(tmp_path / "copy", "r+b") as stream:
        stream.write(b"changed")
    assert source.read_bytes() == DATA
    assert (tmp_path / "copy").read_bytes() == b"changed" + DATA[len(b"changed") :]


@posix
@pytest.mark.skipif(sys.platform != "darwin", reason="needs APFS")
def test_on_apfs_a_large_copy_is_a_clone_that_takes_no_space(tmp_path: Path) -> None:
    source = tmp_path / "big"
    with open(source, "wb") as stream:
        stream.truncate(0)
        for _ in range(64):  # 64 MiB of bytes that do not compress to nothing
            stream.write(os.urandom(1 << 20))
    free = os.statvfs(tmp_path)
    before = free.f_bavail * free.f_frsize
    result = cow.copy_file(source, tmp_path / "copy")
    free = os.statvfs(tmp_path)
    after = free.f_bavail * free.f_frsize
    if not result.cloned:
        pytest.skip("this volume does not clone files")
    assert before - after < 8 << 20, "a clone of 64 MiB takes a few blocks, not 64 MiB"
    assert (tmp_path / "copy").read_bytes() == source.read_bytes()


@posix
@pytest.mark.parametrize(
    "code", [errno.ENOTSUP, errno.EXDEV, errno.EINVAL, errno.ENOTTY, errno.EPERM, errno.EACCES]
)
def test_a_clone_the_filesystem_refuses_is_copied_plain(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, code: int
) -> None:
    _refuse_clone(monkeypatch, code)
    result = cow.copy_file(_source(tmp_path), tmp_path / "copy")
    assert not result.cloned and result.sha256 == hashlib.sha256(DATA).hexdigest()
    assert (tmp_path / "copy").read_bytes() == DATA
    assert sorted(path.name for path in tmp_path.iterdir()) == ["copy", "source.ndjson"]


@posix
@pytest.mark.parametrize("code", [errno.ENOSPC, errno.EIO, errno.ENOMEM, errno.EDQUOT])
def test_a_short_disk_or_a_failing_one_is_not_papered_over_by_a_copy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, code: int
) -> None:
    _refuse_clone(monkeypatch, code)
    with pytest.raises(OSError) as refused:
        cow.copy_file(_source(tmp_path), tmp_path / "copy")
    assert refused.value.errno == code
    assert not (tmp_path / "copy").exists()


@posix
def test_a_target_that_is_there_is_refused_and_left_as_it_was(tmp_path: Path) -> None:
    source = _source(tmp_path)
    (tmp_path / "copy").write_bytes(b"mine")
    with pytest.raises(FileExistsError):
        cow.copy_file(source, tmp_path / "copy")
    assert (tmp_path / "copy").read_bytes() == b"mine"


@posix
def test_a_target_that_is_there_is_left_as_it_was_when_the_clone_is_refused_too(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _refuse_clone(monkeypatch, errno.ENOTSUP)
    source = _source(tmp_path)
    (tmp_path / "copy").write_bytes(b"mine")
    with pytest.raises(FileExistsError):
        cow.copy_file(source, tmp_path / "copy")
    assert (tmp_path / "copy").read_bytes() == b"mine"


@posix
def test_a_link_is_not_followed_and_a_folder_is_not_copied(tmp_path: Path) -> None:
    source = _source(tmp_path)
    (tmp_path / "link").symlink_to(source)
    with pytest.raises(OSError):
        cow.copy_file(tmp_path / "link", tmp_path / "copy")
    (tmp_path / "folder").mkdir()
    with pytest.raises(OSError):
        cow.copy_file(tmp_path / "folder", tmp_path / "copy")
    assert not (tmp_path / "copy").exists()


@posix
def test_a_plain_copy_that_fails_part_way_leaves_no_target(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _refuse_clone(monkeypatch, errno.ENOTSUP)
    real = os.write

    def full(descriptor: int, data: Any) -> int:
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr(os, "write", full)
    with pytest.raises(OSError) as refused:
        cow.copy_file(_source(tmp_path), tmp_path / "copy")
    monkeypatch.setattr(os, "write", real)
    assert refused.value.errno == errno.ENOSPC
    assert not (tmp_path / "copy").exists()


@posix
@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="Linux only")
def test_a_refused_ficlone_removes_the_file_it_made_before_the_plain_copy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import fcntl

    def refuse(*_: Any) -> None:
        raise OSError(errno.EOPNOTSUPP, "Operation not supported")

    monkeypatch.setattr(fcntl, "ioctl", refuse)
    result = cow.copy_file(_source(tmp_path), tmp_path / "copy")
    assert not result.cloned and (tmp_path / "copy").read_bytes() == DATA


@posix
def test_the_linux_path_asks_ficlone_for_the_source_and_keeps_the_target_it_makes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Whatever the host: the Linux branch, with an ``ioctl`` that makes the clone as a reflink would."""
    import fcntl
    import types

    asked: "list[int]" = []

    def ficlone(target_fd: int, request: int, source_fd: int) -> None:
        asked.append(request)
        os.write(target_fd, os.pread(source_fd, 1 << 30, 0))

    monkeypatch.setattr(cow, "sys", types.SimpleNamespace(platform="linux"))
    monkeypatch.setattr(platform, "machine", lambda: "x86_64")
    monkeypatch.setattr(fcntl, "ioctl", ficlone)
    result = cow.copy_file(_source(tmp_path), tmp_path / "copy")
    assert result.cloned and result.sha256 is None
    assert asked == [0x40049409]
    assert (tmp_path / "copy").read_bytes() == DATA


@pytest.mark.parametrize(
    ("machine", "request_number"),
    [
        ("x86_64", 0x40049409),
        ("AMD64", 0x40049409),
        ("i686", 0x40049409),
        ("aarch64", 0x40049409),
        ("armv7l", 0x40049409),
        ("s390x", 0x40049409),
        ("riscv64", 0x40049409),
        ("loongarch64", 0x40049409),
        ("ppc64le", 0x80049409),
        ("ppc", 0x80049409),
        ("mips64", 0x80049409),
        ("alpha", 0x80049409),
        ("sparc64", 0x80049409),
    ],
)
def test_the_ficlone_request_number_is_the_one_of_the_architecture(
    machine: str, request_number: int
) -> None:
    """``_IOW(0x94, 9, int)``: the direction bits differ on powerpc, mips, alpha and sparc."""
    assert cow._ficlone_request(machine) == request_number


@pytest.mark.parametrize("machine", ["", "e2k", "hppa", "unknown"])
def test_an_architecture_whose_number_is_not_known_has_no_request(machine: str) -> None:
    assert cow._ficlone_request(machine) is None


@posix
def test_the_request_number_of_a_powerpc_machine_is_the_one_asked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import fcntl
    import types

    asked: "list[int]" = []

    def ficlone(target_fd: int, request: int, source_fd: int) -> None:
        asked.append(request)
        os.write(target_fd, os.pread(source_fd, 1 << 30, 0))

    monkeypatch.setattr(cow, "sys", types.SimpleNamespace(platform="linux"))
    monkeypatch.setattr(platform, "machine", lambda: "ppc64le")
    monkeypatch.setattr(fcntl, "ioctl", ficlone)
    assert cow.copy_file(_source(tmp_path), tmp_path / "copy").cloned
    assert asked == [0x80049409]


@posix
def test_a_machine_with_no_known_number_gets_a_plain_copy_and_no_ioctl(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import fcntl
    import types

    def never(*_: Any) -> None:
        raise AssertionError("an unknown request number must not be sent")

    monkeypatch.setattr(cow, "sys", types.SimpleNamespace(platform="linux"))
    monkeypatch.setattr(platform, "machine", lambda: "e2k")
    monkeypatch.setattr(fcntl, "ioctl", never)
    result = cow.copy_file(_source(tmp_path), tmp_path / "copy")
    assert not result.cloned and (tmp_path / "copy").read_bytes() == DATA
    assert sorted(path.name for path in tmp_path.iterdir()) == ["copy", "source.ndjson"]


@posix
@pytest.mark.skipif(sys.platform != "darwin", reason="clonefile")
def test_no_library_is_looked_up_by_name_so_one_in_the_working_folder_is_not_loaded(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import ctypes.util

    def lookup(name: str) -> str:
        raise AssertionError("a library was looked up by name")

    monkeypatch.setattr(ctypes.util, "find_library", lookup)
    monkeypatch.setattr(cow, "_clonefile", None)
    (tmp_path / "libc.dylib").write_bytes(b"not a library")
    monkeypatch.chdir(tmp_path)
    result = cow.copy_file(_source(tmp_path), tmp_path / "copy")
    assert (tmp_path / "copy").read_bytes() == DATA and result.cloned in (True, False)


@posix
def test_a_source_swapped_for_another_file_while_it_is_cloned_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = _source(tmp_path)
    other = tmp_path / "other"
    other.write_bytes(DATA)  # the same size, another file
    real = cow._check_clone

    def swapped(path: Path, descriptor: int, target: Path) -> None:
        os.replace(other, path)  # the name now holds another file
        real(path, descriptor, target)

    monkeypatch.setattr(cow, "_check_clone", swapped)
    try:
        result = cow.copy_file(source, tmp_path / "copy")
    except OSError as refused:
        assert refused.errno == errno.EIO
        assert not (tmp_path / "copy").exists()
    else:
        assert (
            not result.cloned
        ), "only a clone is checked against the name; a plain copy reads the file"
        pytest.skip("this volume does not clone files")


@posix
def test_a_source_that_is_not_the_file_that_was_checked_is_refused_before_anything_is_made(
    tmp_path: Path,
) -> None:
    source = _source(tmp_path)
    checked = cow.identity(os.stat(source))
    assert cow.copy_file(source, tmp_path / "ok", expect=checked).cloned in (True, False)
    os.utime(source, ns=(1, checked[2] + 1_000_000_000))  # touched since it was checked
    with pytest.raises(OSError) as refused:
        cow.copy_file(source, tmp_path / "copy", expect=checked)
    assert refused.value.errno == errno.EIO and not (tmp_path / "copy").exists()


@posix
@pytest.mark.parametrize(
    ("mode", "expected"), [(0o600, 0o600), (0o640, 0o640), (0o644, 0o644), (0o4755, 0o755)]
)
def test_a_plain_copy_has_the_mode_of_its_source_whatever_the_umask(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: int, expected: int
) -> None:
    _refuse_clone(monkeypatch, errno.ENOTSUP)
    source = _source(tmp_path)
    source.chmod(mode)
    previous = os.umask(0)
    try:
        cow.copy_file(source, tmp_path / "copy")
    finally:
        os.umask(previous)
    assert (tmp_path / "copy").stat().st_mode & 0o7777 == expected


@posix
@pytest.mark.parametrize(
    ("mode", "expected"), [(0o600, 0o600), (0o640, 0o640), (0o644, 0o644), (0o4755, 0o755)]
)
def test_the_file_a_linux_clone_creates_has_the_mode_of_its_source(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: int, expected: int
) -> None:
    import fcntl

    monkeypatch.setattr(
        fcntl, "ioctl", lambda *_: 0
    )  # the call itself needs a filesystem with reflinks
    source = _source(tmp_path)
    source.chmod(mode)
    descriptor = os.open(source, os.O_RDONLY)
    previous = os.umask(0)
    try:
        cow._clone_linux(descriptor, tmp_path / "copy")
    finally:
        os.umask(previous)
        os.close(descriptor)
    assert (tmp_path / "copy").stat().st_mode & 0o7777 == expected


@posix
def test_a_copy_never_asks_for_the_special_bits_of_its_source(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Setuid, setgid and sticky are not carried: the new file is asked for with permission bits only."""
    import fcntl

    monkeypatch.setattr(fcntl, "ioctl", lambda *_: 0)
    asked: list[int] = []
    real_open = os.open

    def open_recording(path: Any, flags: int, mode: int = 0o600, **kwargs: Any) -> int:
        if flags & os.O_CREAT:
            asked.append(mode)
        return real_open(path, flags, mode, **kwargs)

    monkeypatch.setattr(os, "open", open_recording)
    source = _source(tmp_path)
    source.chmod(0o7755)
    descriptor = real_open(source, os.O_RDONLY)
    try:
        cow._clone_linux(descriptor, tmp_path / "linux")
        _refuse_clone(monkeypatch, errno.ENOTSUP)
        cow.copy_file(source, tmp_path / "plain")
    finally:
        os.close(descriptor)
    assert asked and all(mode == 0o755 for mode in asked)


@posix
def test_a_source_rewritten_in_place_with_its_times_put_back_is_still_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The owner can set the modification time back; the status change time moves with the write."""
    source = _source(tmp_path)
    checked = cow.identity(os.stat(source))
    real_mac, real_linux = cow._clone_macos, cow._clone_linux

    def rewrite_after(real: Any) -> Any:
        def clone(source_fd: int, target: Path) -> None:
            real(source_fd, target)
            with open(source, "r+b") as stream:  # the same size, other bytes
                stream.write(b"\xff" * 16)
            os.utime(source, ns=(checked[3], checked[3]))  # the modification time put back

        return clone

    monkeypatch.setattr(cow, "_clone_macos", rewrite_after(real_mac))
    monkeypatch.setattr(cow, "_clone_linux", rewrite_after(real_linux))
    try:
        result = cow.copy_file(source, tmp_path / "copy", expect=checked)
    except OSError as refused:
        assert refused.errno == errno.EIO and not (tmp_path / "copy").exists()
    else:
        assert not result.cloned
        pytest.skip("this volume does not clone files")
