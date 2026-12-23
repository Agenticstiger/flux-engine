# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""Reading and writing the blobs of an artefact store (ADR 0040 sections 4 and 6).

A store is an OCI image layout: ``oci-layout``, ``index.json`` and
``blobs/sha256/<64 hex digits>``. :func:`read_blob` is the one function that
reads a blob. It checks the descriptor, opens the root, ``blobs``, ``sha256``
and the blob each relative to the one before with ``O_NOFOLLOW`` (the blob with
``O_NONBLOCK`` as well), checks the open blob is a regular file with one link
and the descriptor's size, reads exactly that many bytes while hashing them, and
checks the digest. The bytes handed back are the bytes that were hashed; the file
is never opened a second time. :func:`write_blob` is its counterpart.

Where the system cannot open relative to a directory descriptor or has no
``O_NOFOLLOW`` (Windows), each name is checked with ``lstat`` before it is used,
as :mod:`flux_engine.safeio` does, and a race can still beat that check.

Every refusal names the store, the digest and the check, and never a byte of a
blob. ``index.json`` is written for the standard tools only: nothing here reads
it to decide what a blob is or whether it may be read.
"""

from __future__ import annotations

import errno
import json
import os
import secrets
import stat
import tempfile
from pathlib import Path
from typing import Any, Dict, Iterable, List, Mapping, Optional, Union

from flux_engine.core.canonical import sha256_hex, sha256_hex_chunks
from flux_engine.core.errors import FluxError
from flux_engine.store.descriptor import Descriptor, parse_descriptor
from flux_engine.store.errors import FLX_3801, FLX_3802, FLX_3803
from flux_engine.store.media import MEDIA_TYPES

__all__ = [
    "CHUNK_BYTES",
    "layout_files",
    "prune_blobs",
    "read_blob",
    "read_blob_buffer",
    "read_document",
    "write_blob",
]

#: Bytes read or hashed at a time.
CHUNK_BYTES = 1024 * 1024

_NOFOLLOW = getattr(os, "O_NOFOLLOW", 0)
_NONBLOCK = getattr(os, "O_NONBLOCK", 0)
_DIRECTORY = getattr(os, "O_DIRECTORY", 0)
_BINARY = getattr(os, "O_BINARY", 0)

#: Whether names can be opened relative to a directory descriptor and refuse a link.
_RELATIVE = bool(_NOFOLLOW) and os.open in os.supports_dir_fd and os.stat in os.supports_dir_fd

_OCI_LAYOUT = b'{"imageLayoutVersion":"1.0.0"}'
_INDEX_MEDIA_TYPE = "application/vnd.oci.image.index.v1+json"
_MAX_INDEX_BYTES = 16 * 1024 * 1024
#: A blob is written readable by its owner only; a person who shares a bundle grants more.
_FILE_MODE = 0o600
_DIRECTORY_MODE = 0o755

PathLike = Union[str, "os.PathLike[str]"]


def _read_chunk(descriptor: int, count: int) -> bytes:
    """One bounded read from an open blob."""
    return os.read(descriptor, count)


def _temporary_name() -> str:
    return f".{secrets.token_hex(8)}.tmp"


class _Refusal(Exception):
    """A failed layout or read check, carrying only the name of the check."""


def _is_link(path: Path) -> bool:
    isjunction = getattr(os.path, "isjunction", None)
    try:
        return stat.S_ISLNK(os.lstat(path).st_mode) or bool(
            isjunction is not None and isjunction(path)
        )
    except OSError:
        return False


class _Directory:
    """An open directory of the layout, by descriptor where the system allows it, else by path."""

    def __init__(self, descriptor: Optional[int], path: Path) -> None:
        self.descriptor = descriptor
        self.path = path

    @classmethod
    def root(cls, root: Path) -> "_Directory":
        if _RELATIVE:
            try:
                return cls(os.open(root, os.O_RDONLY | _DIRECTORY | _NOFOLLOW), root)
            except OSError as error:
                raise _Refusal(f"the root is {_describe(error)} as a directory") from None
        cls._check_plain_directory(root, "the root")
        return cls(None, root)

    @staticmethod
    def _check_plain_directory(path: Path, label: str) -> None:
        if _is_link(path):
            raise _Refusal(f"{label} is a link")
        try:
            mode = os.lstat(path).st_mode
        except OSError as error:
            raise _Refusal(f"{label} is {_describe(error)} as a directory") from None
        if not stat.S_ISDIR(mode):
            raise _Refusal(f"{label} is not a directory")

    def child(self, name: str, *, create: bool = False) -> "_Directory":
        path = self.path / name
        if create:
            try:
                if self.descriptor is not None:
                    os.mkdir(name, _DIRECTORY_MODE, dir_fd=self.descriptor)
                else:
                    os.mkdir(path, _DIRECTORY_MODE)
            except FileExistsError:
                pass
            except OSError as error:
                raise _Refusal(f"{name} cannot be created ({_describe(error)})") from None
        if self.descriptor is not None:
            try:
                flags = os.O_RDONLY | _DIRECTORY | _NOFOLLOW
                return _Directory(os.open(name, flags, dir_fd=self.descriptor), path)
            except OSError as error:
                raise _Refusal(f"{name} is {_describe(error)} as a directory") from None
        self._check_plain_directory(path, name)
        return _Directory(None, path)

    def open_file(self, name: str, flags: int, mode: int = _FILE_MODE) -> int:
        flags |= _NOFOLLOW | _BINARY
        if self.descriptor is not None:
            return os.open(name, flags, mode, dir_fd=self.descriptor)
        if _is_link(self.path / name):
            raise OSError(errno.ELOOP, "is a link")
        return os.open(self.path / name, flags, mode)

    def exists(self, name: str) -> bool:
        try:
            if self.descriptor is not None:
                os.stat(name, dir_fd=self.descriptor, follow_symlinks=False)
            else:
                os.lstat(self.path / name)
        except FileNotFoundError:
            return False
        return True

    def replace(self, source: str, target: str) -> None:
        if self.descriptor is not None:
            os.replace(source, target, src_dir_fd=self.descriptor, dst_dir_fd=self.descriptor)
        else:
            os.replace(self.path / source, self.path / target)

    def unlink(self, name: str) -> None:
        try:
            if self.descriptor is not None:
                os.unlink(name, dir_fd=self.descriptor)
            else:
                os.unlink(self.path / name)
        except OSError:
            pass

    def listing(self) -> List[str]:
        if self.descriptor is not None:
            return os.listdir(self.descriptor)
        return os.listdir(self.path)

    def is_directory(self, name: str) -> bool:
        try:
            if self.descriptor is not None:
                mode = os.stat(name, dir_fd=self.descriptor, follow_symlinks=False).st_mode
            else:
                mode = os.lstat(self.path / name).st_mode
        except FileNotFoundError:
            return False
        return stat.S_ISDIR(mode)

    def remove(self, name: str) -> None:
        """Unlink *name*; one already gone is not an error, any other failure is."""
        try:
            if self.descriptor is not None:
                os.unlink(name, dir_fd=self.descriptor)
            else:
                os.unlink(self.path / name)
        except FileNotFoundError:
            pass

    def sync(self) -> None:
        if self.descriptor is not None:
            try:
                os.fsync(self.descriptor)
            except OSError:
                pass

    def close(self) -> None:
        if self.descriptor is not None:
            os.close(self.descriptor)
            self.descriptor = None


def _describe(error: OSError) -> str:
    if isinstance(error, FileNotFoundError):
        return "missing and cannot be opened"
    return "a link or not openable"


def _shown(root: Path) -> str:
    """The store's path as it is written into a diagnostic: quoted when it is not plain text."""
    text = str(root)
    return text if text.isprintable() else repr(text)


def _refuse_read(root: Path, digest: str, check: str) -> FluxError:
    return FluxError(FLX_3801, f"store {_shown(root)}, blob {digest}: {check}")


def _refuse_write(root: Path, digest: str, check: str) -> FluxError:
    return FluxError(FLX_3802, f"store {root}, blob {digest}: {check}")


def read_blob(root: PathLike, descriptor: Union[Descriptor, Mapping[str, Any]]) -> bytes:
    """The bytes of the blob *descriptor* cites in the store at *root*, checked as ADR 0040 section 4 says.

    A copy of what :func:`read_blob_buffer` returns, so for a blob of the size cap the call holds
    twice that size for a moment; a caller that can take a buffer should call that instead.
    """
    return bytes(read_blob_buffer(root, descriptor))


def read_blob_buffer(root: PathLike, descriptor: Union[Descriptor, Mapping[str, Any]]) -> bytearray:
    """The blob *descriptor* cites in the store at *root*, in one buffer, checked as :func:`read_blob`.

    *descriptor* is a :class:`Descriptor` or the mapping a bound document holds,
    which is parsed first: a refusal of it (``FLX-3800``) comes before the store
    is touched. ``FLX-3801`` for any failed read check.
    """
    parsed = descriptor if isinstance(descriptor, Descriptor) else parse_descriptor(descriptor)
    store = Path(root)
    opened: List[_Directory] = []
    blob_descriptor: Optional[int] = None
    try:
        try:
            top = _Directory.root(store)
            opened.append(top)
            blobs = top.child("blobs")
            opened.append(blobs)
            algorithm = blobs.child("sha256")
            opened.append(algorithm)
            try:
                blob_descriptor = algorithm.open_file(parsed.hex, os.O_RDONLY | _NONBLOCK)
            except OSError as error:
                if isinstance(error, FileNotFoundError):
                    raise _Refusal("the blob is missing") from None
                raise _Refusal("the blob is a link or cannot be opened") from None
        except _Refusal as refusal:
            raise _refuse_read(store, parsed.digest, str(refusal)) from None
        return _read_open_blob(store, parsed, blob_descriptor)
    finally:
        if blob_descriptor is not None:
            os.close(blob_descriptor)
        for directory in reversed(opened):
            directory.close()


def _read_open_blob(store: Path, parsed: Descriptor, descriptor: int) -> bytearray:
    try:
        return _read_checked_blob(store, parsed, descriptor)
    except OSError:
        raise _refuse_read(store, parsed.digest, "the blob cannot be read") from None


def _read_checked_blob(store: Path, parsed: Descriptor, descriptor: int) -> bytearray:
    status = os.fstat(descriptor)
    if not stat.S_ISREG(status.st_mode):
        raise _refuse_read(store, parsed.digest, "the blob is not a regular file")
    if status.st_nlink != 1:
        raise _refuse_read(store, parsed.digest, "the blob has more than one link")
    if status.st_size != parsed.size:
        raise _refuse_read(store, parsed.digest, "the size on disk differs from the descriptor's")
    buffer = bytearray(parsed.size)
    view = memoryview(buffer)
    try:
        filled = 0
        while filled < parsed.size:
            piece = _read_chunk(descriptor, min(CHUNK_BYTES, parsed.size - filled))
            if not piece:
                raise _refuse_read(store, parsed.digest, "the blob is shorter than its size")
            view[filled : filled + len(piece)] = piece
            filled += len(piece)
        if _read_chunk(descriptor, 1):
            raise _refuse_read(store, parsed.digest, "the blob is longer than its size")
        chunks = (view[start : start + CHUNK_BYTES] for start in range(0, parsed.size, CHUNK_BYTES))
        if "sha256:" + sha256_hex_chunks(chunks) != parsed.digest:
            raise _refuse_read(
                store, parsed.digest, "the digest of the bytes differs from the descriptor's"
            )
    finally:
        view.release()
    return buffer


def read_document(root: PathLike, descriptor: Union[Descriptor, Mapping[str, Any]]) -> Any:
    """:func:`read_blob`, then the media type's own reader of the body (``FLX-3803`` when it refuses)."""
    parsed = descriptor if isinstance(descriptor, Descriptor) else parse_descriptor(descriptor)
    data = read_blob(root, parsed)
    try:
        return MEDIA_TYPES[parsed.media_type].reader(data)
    except FluxError as error:
        if error.code is FLX_3803:
            raise FluxError(
                FLX_3803, f"store {Path(root)}, blob {parsed.digest}: {error.detail}"
            ) from None
        raise


# --------------------------------------------------------------------------- writing


def _write_all(descriptor: int, data: bytes) -> None:
    view = memoryview(data)
    while view:
        view = view[os.write(descriptor, view[:CHUNK_BYTES]) :]
    os.fsync(descriptor)


def _write_new(directory: _Directory, name: str, data: bytes) -> None:
    """Write *data* to the new name *name*; a name already there, a link included, is an ``OSError``."""
    descriptor = directory.open_file(name, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    try:
        _write_all(descriptor, data)
    except BaseException:
        os.close(descriptor)
        directory.unlink(name)
        raise
    os.close(descriptor)


def _stage(directory: _Directory, target: str, data: bytes) -> None:
    """Write *data* under a new temporary name and move it to *target* in the same directory."""
    for _ in range(100):
        staged = _temporary_name()
        try:
            _write_new(directory, staged, data)
        except FileExistsError:
            continue
        try:
            directory.replace(staged, target)
        except BaseException:
            directory.unlink(staged)
            raise
        directory.sync()
        return
    raise OSError(errno.EEXIST, "no unused temporary name")


def _canonical(document: Dict[str, Any]) -> bytes:
    return (
        json.dumps(document, sort_keys=True, separators=(",", ":"), ensure_ascii=True) + "\n"
    ).encode("ascii")


def _known_manifests(top: _Directory) -> Dict[str, Descriptor]:
    """The descriptors the existing ``index.json`` lists, for the writer's own list; never trusted by a reader."""
    known: Dict[str, Descriptor] = {}
    try:
        descriptor = top.open_file("index.json", os.O_RDONLY | _NONBLOCK)
    except OSError:
        return known
    try:
        status = os.fstat(descriptor)
        if not stat.S_ISREG(status.st_mode) or status.st_size > _MAX_INDEX_BYTES:
            return known
        raw = os.read(descriptor, _MAX_INDEX_BYTES + 1)
    finally:
        os.close(descriptor)
    try:
        listed = json.loads(raw.decode("utf-8")).get("manifests", [])
        for entry in listed:
            parsed = parse_descriptor(entry)
            known[parsed.digest] = parsed
    except (ValueError, AttributeError, TypeError, RecursionError, FluxError):
        pass
    return known


def _index_bytes(descriptors: Iterable[Descriptor]) -> bytes:
    listed = {item.digest: item for item in descriptors}
    document = {
        "schemaVersion": 2,
        "mediaType": _INDEX_MEDIA_TYPE,
        "manifests": [listed[digest].as_document() for digest in sorted(listed)],
    }
    return _canonical(document)


def layout_files(descriptors: Iterable[Descriptor]) -> Dict[str, bytes]:
    """The files beside the blobs of a store that holds exactly *descriptors*, by name, as this writer writes them."""
    return {"index.json": _index_bytes(descriptors), "oci-layout": _OCI_LAYOUT}


def _write_index(top: _Directory, added: Descriptor) -> None:
    known = _known_manifests(top)
    known[added.digest] = added
    _stage(top, "index.json", _index_bytes(known.values()))


def _write_layout_marker(top: _Directory) -> None:
    try:
        _write_new(top, "oci-layout", _OCI_LAYOUT)
    except FileExistsError:
        pass


def write_blob(
    root: PathLike,
    media_type: str,
    data: bytes,
    annotations: Optional[Mapping[str, str]] = None,
) -> Descriptor:
    """Store *data* under its digest in the store at *root* and return its descriptor.

    Directories of the layout are created when missing and opened as a reader
    opens them. The bytes go to a new temporary name (``O_EXCL`` and
    ``O_NOFOLLOW``), are synced, and move to the digest's name with one
    ``os.replace``. A blob already under that name is read back with
    :func:`read_blob`: the same bytes are kept, and anything else is refused as
    a damaged store (``FLX-3802``) rather than replaced. Nothing is deleted.
    """
    if not isinstance(data, (bytes, bytearray, memoryview)):
        raise FluxError(FLX_3802, "the body to store is not bytes")
    body = bytes(data)
    document: Dict[str, Any] = {
        "mediaType": media_type,
        "digest": "sha256:" + sha256_hex(body),
        "size": len(body),
    }
    if annotations:
        document["annotations"] = dict(annotations)
    descriptor = parse_descriptor(document)
    store = Path(root)
    opened: List[_Directory] = []
    try:
        try:
            store.mkdir(parents=True, exist_ok=True)
        except FileExistsError:
            pass  # a file or a link is here; the open below names it
        except OSError as error:
            raise _refuse_write(
                store, descriptor.digest, f"the store cannot be created ({_describe(error)})"
            ) from None
        try:
            top = _Directory.root(store)
            opened.append(top)
            blobs = top.child("blobs", create=True)
            opened.append(blobs)
            algorithm = blobs.child("sha256", create=True)
            opened.append(algorithm)
        except _Refusal as refusal:
            raise _refuse_write(store, descriptor.digest, str(refusal)) from None
        if algorithm.exists(descriptor.hex):
            try:
                existing = read_blob(store, descriptor)
            except FluxError as error:
                if error.code is FLX_3801:
                    raise _refuse_write(
                        store,
                        descriptor.digest,
                        f"a blob already under this name fails the read check: {error.detail}",
                    ) from None
                raise
            if existing != body:  # pragma: no cover - the digest matched, so the bytes did
                raise _refuse_write(store, descriptor.digest, "a different blob is under this name")
        else:
            try:
                _stage(algorithm, descriptor.hex, body)
            except OSError:
                raise _refuse_write(
                    store, descriptor.digest, "the blob cannot be written in the layout"
                ) from None
        try:
            _write_layout_marker(top)
            _write_index(top, descriptor)
        except OSError:
            raise _refuse_write(
                store, descriptor.digest, "the layout files cannot be written"
            ) from None
        return descriptor
    finally:
        for directory in reversed(opened):
            directory.close()


def store_files(
    root: PathLike, descriptors: Iterable[Union[Descriptor, Mapping[str, Any]]]
) -> Dict[str, bytes]:
    """The files of a store that holds the blobs *descriptors* cite, by their names in the store.

    Each blob is read from the store at *root* with :func:`read_blob`, so a link, a file that is
    not regular or a blob that is not what its descriptor says is refused as it is on any read,
    and written with :func:`write_blob` to a new store in a scratch directory, whose
    ``oci-layout``, ``index.json`` and blobs are returned. Nothing else under *root* is read, so a
    copy of a bundle made from these files holds only what its documents cite.
    """
    parsed = sorted({parse_descriptor(item) for item in descriptors}, key=lambda item: item.digest)
    if not parsed:
        return {}
    with tempfile.TemporaryDirectory(prefix="fluxsim-store-") as scratch:
        target = Path(scratch) / "store"
        for descriptor in parsed:
            write_blob(
                target,
                descriptor.media_type,
                read_blob(root, descriptor),
                dict(descriptor.annotations) or None,
            )
        files: Dict[str, bytes] = {}
        for here, _, names in os.walk(target):
            for name in names:
                path = Path(here) / name
                files[path.relative_to(target).as_posix()] = path.read_bytes()
    return dict(sorted(files.items()))


def prune_blobs(
    root: PathLike, keep: Iterable[Union[Descriptor, Mapping[str, Any]]], *, dry_run: bool = False
) -> List[str]:
    """Delete every entry of the store at *root*'s ``blobs/sha256/`` that no descriptor in *keep* cites.

    The one deletion the engine makes in a store (ADR 0040's amendment of 2026-11-29): a living
    clone prunes its checkpoints, and *keep* is the root set its receipt still cites, as a mark and
    sweep from a set of references does (umoci's ``gc``). The layout is opened as :func:`read_blob`
    opens it, so a link at the root, ``blobs`` or ``sha256`` is refused and nothing outside the
    store is reached. A blob's name is unlinked without following it: a staged temporary name a
    crash left, a link, a pipe or a file whose name is not a digest are all removed with the blobs
    nobody cites. A directory in ``sha256/`` is refused as a damaged store (``FLX-3802``), and so is
    a failure to remove an entry. ``index.json`` is then rewritten to list the kept blobs alone.
    Returns the removed names, sorted. The kept blobs are not read here: their reader checks them.
    With *dry_run*, every check runs and nothing is removed or rewritten: the names come back as
    the ones a prune would remove, so a caller learns that a store would be refused before it
    changes anything else.
    """
    parsed = {item if isinstance(item, Descriptor) else parse_descriptor(item) for item in keep}
    kept = sorted(parsed, key=lambda item: item.digest)
    names = {item.hex for item in kept}
    store = Path(root)
    opened: List[_Directory] = []
    removed: List[str] = []
    try:
        try:
            top = _Directory.root(store)
            opened.append(top)
            # A layout a writer had not finished (a crash between its directories) holds no blob:
            # there is nothing to prune. A link in its place is refused by the open below.
            if not top.exists("blobs"):
                return removed
            blobs = top.child("blobs")
            opened.append(blobs)
            if not blobs.exists("sha256"):
                return removed
            algorithm = blobs.child("sha256")
            opened.append(algorithm)
        except _Refusal as refusal:
            raise FluxError(FLX_3802, f"store {store}: {refusal}") from None
        try:
            doomed = [name for name in sorted(algorithm.listing()) if name not in names]
            # Every entry is looked at before one is removed: a store the prune refuses keeps
            # all it holds.
            for name in doomed:
                if algorithm.is_directory(name):
                    raise FluxError(FLX_3802, f"store {store}: a directory stands in blobs/sha256")
            if dry_run:
                return doomed
            for name in doomed:
                algorithm.remove(name)
                removed.append(name)
            algorithm.sync()
            _stage(top, "index.json", _index_bytes(kept))
        except OSError as error:
            raise FluxError(
                FLX_3802, f"store {store}: the store cannot be pruned ({_describe(error)})"
            ) from None
        return removed
    finally:
        for directory in reversed(opened):
            directory.close()
