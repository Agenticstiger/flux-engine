# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The clone directory: a living clone's reference record on disk (ADR 0043 section 5).

::

    source.json                                     where the clone came from, written first
    clone.json                                      the clone manifest, written once, last
    leaves.ndjson                                   one canonical leaf per line, genesis first
    segments/streams/<exposeId>/<tick:012d>.ndjson  one stream's rows for one tick
    segments/<tick:012d>.manifest.json              the tick's commit: streams, entries, leaf
    entries.ndjson                                  the entries log, present once an entry is given
    checkpoints/                                    the checkpoints' store (ADR 0040)
    checkpoints.json                                the checkpoints kept, written after their blobs
    control.json, control.lock, live.json           how a running clone is steered (not bound by anything)

``clone.json`` holds the clone's identity (``cloneId`` and the preimage it is the digest of, with
a 32-byte random nonce), ``g`` and ``tickMs`` as decimal strings, the bundle's ``inputDigest``, the
``genesis`` run digest, the ``kernel`` and the ``streams`` the clone writes. The tree head never
reads the identity, so two clones of the same world share a head and differ in ``cloneId``.

A clone made by ``clone fork`` also holds a ``fork`` member, ``{parent, tick, head, expires}``: the
parent's ``cloneId``, the tick it was forked at and the head through it (a decimal string and a
digest), and the instant after which ``clone gc`` may collect it, in decimal milliseconds, or
``null`` for a clone that is never collected. Nothing the head, a leaf or a checkpoint binds reads
the member.

**The stream namespace.** Stream files live one level down, under ``segments/streams/``, so no
exposeId can collide with a tick manifest's name. An exposeId is the engine's identifier shape
(``IDENTIFIER_PATTERN``) and two streams equal once case is folded are refused, because on a
case-insensitive filesystem they would share one directory.

**Commit order, and what a crash leaves.** One tick is written in three steps: each stream file
(staged, synced, renamed, directory synced), then the segment manifest the same way, then the leaf
line appended to ``leaves.ndjson`` and synced. A tick is committed when its manifest exists. A
crash before the manifest leaves stream files and maybe nothing else; a crash between the manifest
and the leaf line leaves a committed tick with no leaf line. :meth:`CloneDirectory.repair` runs on
every writer open, under the lock: it removes the files of an uncommitted tick, cuts a leaf line
or part of one beyond the last manifest, and writes back a committed tick's missing leaf line from
its manifest (the leaf is a pure function of the manifest, and its digest is checked). This is
threat row C10 of ADR 0043: a torn tick never reaches the head. A fork makes a tick the same way
(:meth:`CloneDirectory.adopt_tick`), but flushes the drive's cache once at its end, not once a tick.

**A start that fails leaves nothing.** :meth:`CloneDirectory.create` checks and encodes the manifest,
the source and the genesis leaf before its first write, and if a write fails it removes the files and
directories it made itself, without following a link, so the path is as it was and a retry works. A
directory with no ``clone.json`` is not a clone, or a clone whose start was cut off by a crash; ``open``
says so (``FLX-3408``) and the directory can be removed. Any ``OSError`` the directory's own I/O raises is
``FLX-3408``, naming the errno.

**One writer.** A writer handle holds an exclusive, non-blocking ``flock`` on the directory for as
long as it lives; a second writer is refused once its retries, for up to a second, end (a liveness
probe holds the lock for an instant). A reader takes no lock and sees the committed
ticks only; a committed tick whose leaf line is not written yet is rebuilt from its manifest in
the reader's memory, never written.

**Nothing is followed.** Every read goes through ``safeio.read_bytes_nofollow``, every write
through ``safeio``'s atomic and append helpers, and the whole tree is walked on open: a link, a
pipe, a device or anything else that is not a plain file or directory is refused (threat row C9).
A manifest above ``MAX_FILE_BYTES`` is refused before it is read; ``leaves.ndjson`` is read
line by line with each line capped, so a long clone never outgrows the reader. Before each tick's
writes the root, ``segments/``, ``segments/streams/`` and each stream directory are checked to be
real directories, not links, so a link planted between two ticks is refused.
"""

from __future__ import annotations

import contextlib
import errno
import functools
import json
import os
import re
import secrets
import stat
import sys
import time
from pathlib import Path
from typing import (
    Any,
    BinaryIO,
    Callable,
    Dict,
    Iterator,
    List,
    Mapping,
    Optional,
    Sequence,
    Tuple,
    TypeVar,
)

from flux_engine import safeio
from flux_engine.api.accuracy import IDENTIFIER_PATTERN
from flux_engine.clone import cow
from flux_engine.clone import leaf as leaf_mod
from flux_engine.clone.calls import OUTCOMES_DIR, OUTCOMES_INDEX
from flux_engine.clone.leaf import LeafError, StreamTick
from flux_engine.core.canonical import canonical_bytes, sha256_hex, sha256_hex_chunks
from flux_engine.core.clonecodes import FLX_3408
from flux_engine.core.errors import FluxError

__all__ = [
    "DIRECTORY_FORMAT",
    "MAX_FILE_BYTES",
    "CloneDirectory",
    "CONTROL_FILES",
    "CloneDirectoryError",
    "clone_id_of",
    "committed_head_through",
    "committed_tick_from",
    "new_manifest",
    "read_source_file",
    "writer_lock_held",
]

#: The ``format`` member of ``clone.json``.
DIRECTORY_FORMAT = "flux-clone-directory/1"

#: The most bytes read from ``clone.json``, ``leaves.ndjson`` or a segment manifest.
MAX_FILE_BYTES = 64 * 1024 * 1024

#: The most bytes in one line of ``leaves.ndjson`` (a leaf is a few hundred bytes).
_MAX_LINE_BYTES = 1024 * 1024

#: The read size for ``leaves.ndjson`` and for a stream file.
_CHUNK = 1024 * 1024

_SOURCE_NAME = "source.json"
#: The checkpoints' store and their receipt (:mod:`flux_engine.clone.checkpoint` names the same).
CHECKPOINT_STORE = "checkpoints"
CHECKPOINT_RECEIPT = "checkpoints.json"
_STREAMS_DIR = "streams"
#: The files steering a running clone (ADR 0045 section 4): the request, the requesters' lock and
#: the writer's acknowledgement. The layout admits them; nothing the directory binds reads them.
CONTROL_FILES = ("control.json", "control.lock", "live.json")
#: How long a writer that starts keeps trying the lock a liveness probe may hold for an instant.
_LOCK_RETRY_SECONDS = 1.0
_LOCK_RETRY_STEP = 0.01

_MANIFEST_KEYS = frozenset(
    {"cloneId", "format", "g", "genesis", "inputDigest", "kernel", "preimage", "streams", "tickMs"}
)
#: The optional ``fork`` member of a manifest, which only a forked clone holds.
_FORK_KEY = "fork"
_FORK_KEYS = frozenset({"expires", "head", "parent", "tick"})
_PREIMAGE_KEYS = frozenset({"clone", "nonce", "planDigest"})
_SEGMENT_KEYS = frozenset({"entries", "format", "leaf", "streams", "tick"})
#: A model-assisted clone's segment manifest also holds the calls its leaf binds.
_SEGMENT_CALL_KEYS = _SEGMENT_KEYS | {"calls", "decisions"}
_SEGMENT_FORMAT = "flux-clone-segment/1"
_DIGEST = re.compile(r"\Asha256:[0-9a-f]{64}\Z")
_NONCE = re.compile(r"\A[0-9a-f]{64}\Z")
_POSITIVE = re.compile(r"\A[1-9][0-9]*\Z")
_WHOLE = re.compile(r"\A(?:0|[1-9][0-9]*)\Z")
#: A count of milliseconds in a manifest: whole, and short enough to read without a cost.
_MILLISECONDS = re.compile(r"\A(?:0|[1-9][0-9]{0,19})\Z")
_DECIMAL = re.compile(r"\A(?:0|-?[1-9][0-9]*)\Z")
_MANIFEST_NAME = re.compile(r"\A([0-9]{12})\.manifest\.json\Z")
_SEGMENT_NAME = re.compile(r"\A([0-9]{12})\.ndjson\Z")
_RUN_ID = re.compile(r"\A[0-9a-f]{16}\Z")
_SOURCE_KEYS = frozenset({"bundle", "reach", "runId", "simulationId", "stateDir", "zone"})
_REACH_KEYS = frozenset({"column", "emit", "until"})


class CloneDirectoryError(FluxError, ValueError):
    """A clone directory that is not whole, not ours or not safe to use (``FLX-3408``)."""

    def __init__(self, detail: str) -> None:
        super().__init__(FLX_3408, detail)


@contextlib.contextmanager
def _no_links() -> Iterator[None]:
    """A link ``safeio`` refuses (``FLX-2118``) is a directory that cannot be used (``FLX-3408``)."""
    try:
        yield
    except FluxError as error:
        if error.code.code == "FLX-2118":
            raise CloneDirectoryError(error.detail) from error
        raise


@contextlib.contextmanager
def _io() -> Iterator[None]:
    """An ``OSError`` from the directory's own I/O is ``FLX-3408``, naming the errno and the path."""
    try:
        yield
    except OSError as error:
        name = errno.errorcode.get(error.errno or 0, "OSError")
        where = f": {os.fsdecode(error.filename)}" if error.filename else ""
        raise CloneDirectoryError(
            f"the clone directory cannot be read or written ({name}){where}"
        ) from error


_F = TypeVar("_F", bound=Callable[..., Any])


def _guarded_io(function: _F) -> _F:
    """*function* run under :func:`_io`, so no bare ``OSError`` leaves a directory method."""

    @functools.wraps(function)
    def wrapper(*args: Any, **kwargs: Any) -> Any:
        with _io():
            return function(*args, **kwargs)

    return wrapper  # type: ignore[return-value]


def _digest(data: bytes) -> str:
    return "sha256:" + sha256_hex(data)


def clone_id_of(preimage: Mapping[str, str]) -> str:
    """``cloneId``: ``sha256:`` of the canonical preimage ``{"clone", "nonce", "planDigest"}``."""
    return _digest(canonical_bytes(dict(preimage)))


def new_manifest(
    *,
    clone: str,
    plan_digest: str,
    g_ms: int,
    tick_ms: int,
    input_digest: str,
    genesis: str,
    kernel: str,
    streams: Sequence[str],
    fork: Optional[Mapping[str, Any]] = None,
) -> Dict[str, Any]:
    """A clone manifest with a fresh identity: a new 32-byte nonce from ``os.urandom``.

    *clone* is the digest of the clone block, *plan_digest* the plan's, *genesis* the run digest.
    *fork*, for a clone made by ``clone fork``, is the ``fork`` member (see the module docstring).
    """
    preimage = {"clone": clone, "nonce": os.urandom(32).hex(), "planDigest": plan_digest}
    manifest: Dict[str, Any] = {
        "cloneId": clone_id_of(preimage),
        "format": DIRECTORY_FORMAT,
        "g": str(g_ms),
        "genesis": genesis,
        "inputDigest": input_digest,
        "kernel": kernel,
        "preimage": preimage,
        "streams": sorted(streams),
        "tickMs": str(tick_ms),
    }
    if fork is not None:
        manifest[_FORK_KEY] = dict(fork) if isinstance(fork, Mapping) else fork
    _check_manifest(manifest)
    return manifest


def _check_expose_id(expose_id: object) -> str:
    if not isinstance(expose_id, str) or IDENTIFIER_PATTERN.fullmatch(expose_id) is None:
        raise CloneDirectoryError(
            f"an exposeId is an identifier (letters, digits, _ . -), one directory: {expose_id!r}"
        )
    return expose_id


def _check_fork(fork: object) -> None:
    """Refuse a ``fork`` member that is not the closed shape."""
    if not isinstance(fork, Mapping) or frozenset(fork) != _FORK_KEYS:
        raise CloneDirectoryError(f"fork holds exactly {sorted(_FORK_KEYS)}")
    for key in ("parent", "head"):
        if not isinstance(fork[key], str) or not _DIGEST.match(fork[key]):
            raise CloneDirectoryError(f"fork.{key} is sha256: and 64 lowercase hex digits")
    if not isinstance(fork["tick"], str) or not _POSITIVE.match(fork["tick"]):
        raise CloneDirectoryError("fork.tick is a decimal string above zero")
    expires = fork["expires"]
    if expires is not None and not (isinstance(expires, str) and _MILLISECONDS.match(expires)):
        raise CloneDirectoryError(
            "fork.expires is a decimal string of milliseconds of at most 20 digits, or null"
        )


def _check_manifest(manifest: Mapping[str, Any]) -> None:
    """Refuse a manifest that is not the closed shape, or whose ``cloneId`` is not its preimage's."""
    if not isinstance(manifest, Mapping) or frozenset(manifest) - {_FORK_KEY} != _MANIFEST_KEYS:
        raise CloneDirectoryError("clone.json holds exactly the clone manifest's keys")
    if _FORK_KEY in manifest:
        _check_fork(manifest[_FORK_KEY])
    if manifest["format"] != DIRECTORY_FORMAT:
        raise CloneDirectoryError(f"clone.json says format {DIRECTORY_FORMAT!r}")
    for key in ("cloneId", "genesis", "inputDigest"):
        if not isinstance(manifest[key], str) or not _DIGEST.match(manifest[key]):
            raise CloneDirectoryError(f"{key} is sha256: and 64 lowercase hex digits")
    for key in ("g", "tickMs"):
        if not isinstance(manifest[key], str) or not _DECIMAL.match(manifest[key]):
            raise CloneDirectoryError(f"{key} is a decimal string")
    if int(manifest["tickMs"]) <= 0:
        raise CloneDirectoryError("tickMs is above zero")
    if not isinstance(manifest["kernel"], str) or not manifest["kernel"]:
        raise CloneDirectoryError("kernel is a version string")
    streams = manifest["streams"]
    if not isinstance(streams, list) or len(set(streams)) != len(streams):
        raise CloneDirectoryError("streams is a list of distinct exposeIds")
    for expose_id in streams:
        _check_expose_id(expose_id)
    if len({name.casefold() for name in streams}) != len(streams):
        raise CloneDirectoryError(
            "two streams are the same once case is folded, and would share one directory"
        )
    preimage = manifest["preimage"]
    if not isinstance(preimage, dict) or frozenset(preimage) != _PREIMAGE_KEYS:
        raise CloneDirectoryError("preimage holds exactly clone, nonce and planDigest")
    if not (isinstance(preimage["clone"], str) and _DIGEST.match(preimage["clone"])):
        raise CloneDirectoryError("preimage.clone is sha256: and 64 lowercase hex digits")
    if not (isinstance(preimage["planDigest"], str) and _DIGEST.match(preimage["planDigest"])):
        raise CloneDirectoryError("preimage.planDigest is sha256: and 64 lowercase hex digits")
    if not (isinstance(preimage["nonce"], str) and _NONCE.match(preimage["nonce"])):
        raise CloneDirectoryError("preimage.nonce is 32 bytes in hex")
    if clone_id_of(preimage) != manifest["cloneId"]:
        raise CloneDirectoryError("cloneId is not the digest of its preimage")


def _missing_ancestors(path: Path) -> List[Path]:
    """The directories ``mkdir(parents=True)`` would make for *path*, deepest first."""
    missing: List[Path] = []
    current = path
    while not os.path.lexists(current):
        missing.append(current)
        if current.parent == current:
            break
        current = current.parent
    return missing


def make_private_folder(path: Path) -> bool:
    """Make the folder *path* for its owner alone, whatever the umask; ``False`` when it was already there.

    It is made with ``mkdir`` that fails on a name that exists, so a folder another user made
    first is never taken as this one, and set to ``0700`` on the way.
    """
    try:
        os.mkdir(path, 0o700)
    except FileExistsError:
        return False
    if not hasattr(os, "O_DIRECTORY"):  # pragma: no cover - Windows opens no directory to change
        os.chmod(path, stat.S_IRWXU)
        return True
    # Set on the descriptor of the folder just made, never on whatever the name is by now: a
    # link put there in between is refused, not followed.
    flags = os.O_RDONLY | os.O_DIRECTORY | getattr(os, "O_NOFOLLOW", 0)
    descriptor = os.open(path, flags)
    try:
        os.fchmod(descriptor, stat.S_IRWXU)
    finally:
        os.close(descriptor)
    return True


def is_same_or_inside(target: Path, base: Path) -> bool:
    """Whether *target* is the directory *base*, or lies under it, whatever the spelling of either.

    Resolved paths are compared, and so is the identity (device and inode) of *base* with that
    of *target* and each of its existing ancestors: a volume that keeps letter case but does not
    tell cases apart names one directory by more than one spelling.
    """
    resolved, held = target.resolve(), base.resolve()
    if resolved == held or held in resolved.parents:
        return True
    try:
        base_info = os.stat(base)
    except OSError:
        return False
    for current in (resolved, *resolved.parents):
        try:
            info = os.stat(current)
        except OSError:
            continue
        if (info.st_dev, info.st_ino) == (base_info.st_dev, base_info.st_ino):
            return True
    return False


def _remove_file(path: Path) -> None:
    """Unlink the plain file at *path*, if one is there; never a link target, never a directory."""
    try:
        if stat.S_ISREG(os.lstat(path).st_mode):
            os.unlink(path)
    except OSError:
        pass


def _remove_empty_dir(path: Path) -> None:
    """Remove the directory at *path* if it is a real, empty one."""
    try:
        if stat.S_ISDIR(os.lstat(path).st_mode):
            os.rmdir(path)
    except OSError:
        pass


def _unmake(root: Path) -> None:
    """Remove what :meth:`CloneDirectory.create` writes under the empty *root*, and nothing else.

    *root* was empty when the write began, so the three files this call writes, and a staged file
    a cut write left in the root or in ``segments/``, are all this call's. Each name is looked at
    without following a link, and only plain files and empty directories are removed.
    """
    segments = root / "segments"
    for name in ("clone.json", _SOURCE_NAME, "leaves.ndjson"):
        _remove_file(root / name)
    for directory in (root, segments):
        with contextlib.suppress(OSError):
            for name in os.listdir(directory):
                if _is_staged(name):
                    _remove_file(directory / name)
    _remove_empty_dir(segments / _STREAMS_DIR)
    _remove_empty_dir(segments)
    if sys.platform == "win32":  # pragma: no cover - the lock file is Windows only
        _remove_file(root / ".lock")


def _remove_made(missing: Sequence[Path]) -> None:
    """Remove the directories a failed create made above its root, deepest first, if empty."""
    for path in missing:
        _remove_empty_dir(path)


def _read(path: Path, what: str) -> bytes:
    """The bytes of a plain file, refused above ``MAX_FILE_BYTES`` before and after the read."""
    try:
        status = os.lstat(path)
    except FileNotFoundError:
        raise CloneDirectoryError(f"{what} is missing: {path}") from None
    if stat.S_ISREG(status.st_mode) and status.st_size > MAX_FILE_BYTES:
        raise CloneDirectoryError(f"{what} is above {MAX_FILE_BYTES} bytes: {path}")
    with _no_links():
        data = safeio.read_bytes_nofollow(path)
    if len(data) > MAX_FILE_BYTES:
        raise CloneDirectoryError(f"{what} is above {MAX_FILE_BYTES} bytes: {path}")
    return data


def _is_staged(name: str) -> bool:
    """Whether *name* is a staged file ``safeio`` leaves when a write is cut short."""
    return name.startswith(".") and name.endswith(".tmp")


def _open_plain(path: Path, what: str) -> int:
    """A read-only descriptor on the plain file at *path*; a link or any other type is refused."""
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        descriptor = os.open(path, flags)
    except FileNotFoundError:
        raise CloneDirectoryError(f"{what} is missing: {path}") from None
    except OSError as error:
        raise CloneDirectoryError(f"{what} cannot be read: {path} ({error.strerror})") from None
    if not stat.S_ISREG(os.fstat(descriptor).st_mode):
        os.close(descriptor)
        raise CloneDirectoryError(f"{what} is not a plain file: {path}")
    return descriptor


def _scan_leaves(path: Path) -> Tuple[List[bytes], int, int]:
    """The whole lines of ``leaves.ndjson``, the bytes they take and the file's size.

    Read a chunk at a time with each line capped at ``_MAX_LINE_BYTES``, so the file has no size
    ceiling and no read holds more than a chunk and a line. A part of a line at the end is not a
    line: it is in the size and not in the bytes of the whole lines.
    """
    descriptor = _open_plain(path, "leaves.ndjson")
    lines: List[bytes] = []
    pending = bytearray()
    whole = total = 0
    try:
        while True:
            chunk = os.read(descriptor, _CHUNK)
            if not chunk:
                break
            total += len(chunk)
            start = 0
            while True:
                end = chunk.find(b"\n", start)
                if end < 0:
                    pending += chunk[start:]
                    break
                pending += chunk[start:end]
                if len(pending) > _MAX_LINE_BYTES:
                    break
                lines.append(bytes(pending))
                whole += len(pending) + 1
                pending = bytearray()
                start = end + 1
            if len(pending) > _MAX_LINE_BYTES:
                raise CloneDirectoryError(
                    f"a line of leaves.ndjson is above {_MAX_LINE_BYTES} bytes: {path}"
                )
    finally:
        os.close(descriptor)
    return lines, whole, total


def _stream_tick_of_file(path: Path, what: str) -> StreamTick:
    """:meth:`StreamTick.of` of a stream file, read a chunk at a time."""
    descriptor = _open_plain(path, what)
    rows = 0
    last = b""

    def chunks() -> Iterator[bytes]:
        nonlocal rows, last
        while True:
            chunk = os.read(descriptor, _CHUNK)
            if not chunk:
                return
            rows += chunk.count(b"\n")
            last = chunk[-1:]
            yield chunk

    try:
        digest = sha256_hex_chunks(chunks())
    finally:
        os.close(descriptor)
    if last and last != b"\n":
        raise CloneDirectoryError(f"{what}: a stream's tick bytes do not end in a line feed")
    return StreamTick("sha256:" + digest, rows)


def _real_dir(path: Path, *, create: bool) -> None:
    """*path* is a real directory (not a link), made when it is missing and *create* says so."""
    with _no_links():
        safeio.require_real_directory(path)
    if not os.path.lexists(path):
        if not create:
            raise CloneDirectoryError(f"{path} is missing")
        os.mkdir(path)


def _refuse_untrusted(root: Path, info: os.stat_result, *, empty: bool) -> None:
    """Refuse a directory a clone cannot start in: another user's, or a used one others can write to.

    An empty directory the user owns is taken whatever its mode (:func:`_make_private` sets it to
    ``0700``); one that holds anything is refused for its mode here and for its content when the
    clone is created.
    """
    if info.st_uid != os.geteuid():
        raise CloneDirectoryError(
            f"{root} is not owned by you; a clone starts in a directory its user owns"
        )
    if not empty and info.st_mode & 0o022:
        raise CloneDirectoryError(
            f"{root} grants group or other write permission; remove it (chmod go-w) or "
            "give a new directory"
        )


def check_start_directory(path: "os.PathLike[str] | str") -> None:
    """Refuse, before anything is written, a directory :meth:`CloneDirectory.create` would refuse for its owner or mode.

    A path that does not exist, or is not a directory, passes here: the first is made by ``create``
    and the second is refused for what it is. Nothing is changed.
    """
    if not hasattr(os, "geteuid"):  # pragma: no cover - the CI matrix runs Linux and macOS
        return
    try:
        info = os.lstat(path)
        if not stat.S_ISDIR(info.st_mode):
            return
        empty = not os.listdir(path)
    except OSError:
        return
    _refuse_untrusted(Path(path), info, empty=empty)


def _make_private(root: Path, *, made: bool) -> None:
    """Make *root*, a directory a clone is about to start in, the running user's alone.

    A directory that already exists must be owned by the user running the process, and an empty
    one is taken: like one this call made, it is set to ``0700`` on its descriptor, whatever the
    umask. One that holds anything and grants a group or other write permission is refused. The
    files inside keep their own modes: the directory keeps others out of them.
    """
    if not hasattr(os, "geteuid"):  # pragma: no cover - the CI matrix runs Linux and macOS
        return
    flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)
    descriptor = os.open(root, flags)
    try:
        info = os.fstat(descriptor)
        empty = made or not os.listdir(root)
        _refuse_untrusted(root, info, empty=empty)
        if empty:
            os.fchmod(descriptor, 0o700)
    finally:
        os.close(descriptor)


def _audit(root: Path) -> None:
    """Refuse a link, a pipe, a device or any other non-plain entry under *root* (row C9).

    A name that is gone by the time it is looked at (a writer renamed a staged file) is skipped.
    """
    with _no_links():
        safeio.refuse_links_within(root)
    pending = [root]
    while pending:
        current = pending.pop()
        try:
            entries = list(os.scandir(current))
        except FileNotFoundError:
            continue
        for entry in entries:
            try:
                mode = os.lstat(entry.path).st_mode
            except FileNotFoundError:
                continue
            if stat.S_ISDIR(mode):
                pending.append(Path(entry.path))
            elif not stat.S_ISREG(mode):
                raise CloneDirectoryError(f"{entry.path} is not a plain file or directory")


def _text_or_none(value: object, what: str) -> None:
    if value is not None and not isinstance(value, str):
        raise CloneDirectoryError(f"{_SOURCE_NAME}: {what} is a string or null")


def _check_source(source: object) -> Dict[str, Any]:
    """Refuse a ``source.json`` that is not the closed, typed shape; the document otherwise."""
    if not isinstance(source, Mapping) or frozenset(source) != _SOURCE_KEYS:
        raise CloneDirectoryError(f"{_SOURCE_NAME} holds exactly {sorted(_SOURCE_KEYS)}")
    if not isinstance(source["bundle"], str):
        raise CloneDirectoryError(f"{_SOURCE_NAME}: bundle is a string")
    if not (isinstance(source["runId"], str) and _RUN_ID.match(source["runId"])):
        raise CloneDirectoryError(f"{_SOURCE_NAME}: runId is 16 lowercase hex digits")
    for key in ("stateDir", "simulationId", "zone"):
        _text_or_none(source[key], key)
    reach = source["reach"]
    if reach is not None:
        if not isinstance(reach, Mapping) or frozenset(reach) != _REACH_KEYS:
            raise CloneDirectoryError(f"{_SOURCE_NAME}: reach is null or {sorted(_REACH_KEYS)}")
        if not all(isinstance(reach[key], str) for key in _REACH_KEYS):
            raise CloneDirectoryError(f"{_SOURCE_NAME}: reach holds strings")
    return json.loads(json.dumps(dict(source)))


def _read_source(root: Path) -> Dict[str, Any]:
    data = _read(root / _SOURCE_NAME, _SOURCE_NAME)
    try:
        document = json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as error:
        raise CloneDirectoryError(f"{_SOURCE_NAME} is JSON: {error}") from error
    return _check_source(document)


@_guarded_io
def read_source_file(path: "os.PathLike[str] | str") -> Dict[str, Any]:
    """``source.json`` of the clone directory at *path*, as :meth:`CloneDirectory.read_source` reads it.

    It opens nothing else and audits nothing: a reader that already read the clone in full uses it
    for the one file it still needs.
    """
    with _no_links():
        root = safeio.require_real_directory(path)
    return _read_source(root)


def _segment_manifest_bytes(tick: int, streams: Mapping[str, StreamTick], leaf: bytes) -> bytes:
    """The canonical segment manifest of a tick whose leaf is *leaf*."""
    document = leaf_mod.read_leaf(leaf)
    manifest: Dict[str, Any] = {
        "entries": document["entries"],
        "format": _SEGMENT_FORMAT,
        "leaf": _digest(leaf),
        "streams": {name: part.as_document() for name, part in streams.items()},
        "tick": tick,
    }
    if "calls" in document:
        manifest["calls"] = document["calls"]
        manifest["decisions"] = document["decisions"]
    return canonical_bytes(manifest)


def _read_segment_manifest(
    data: bytes, tick: int, names: Optional[Sequence[str]] = None
) -> Dict[str, Any]:
    """A segment manifest as a closed document; with *names*, its streams must be exactly those."""
    try:
        document = json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as error:
        raise CloneDirectoryError(f"segment manifest {tick} is JSON: {error}") from error
    if not isinstance(document, dict) or frozenset(document) not in (
        _SEGMENT_KEYS,
        _SEGMENT_CALL_KEYS,
    ):
        raise CloneDirectoryError(f"segment manifest {tick} holds exactly its closed key set")
    if document["format"] != _SEGMENT_FORMAT or document["tick"] != tick:
        raise CloneDirectoryError(f"segment manifest {tick} is not for tick {tick}")
    if not isinstance(document["leaf"], str) or not _DIGEST.match(document["leaf"]):
        raise CloneDirectoryError(f"segment manifest {tick}: leaf is a digest")
    streams = document["streams"]
    if not isinstance(streams, dict):
        raise CloneDirectoryError(f"segment manifest {tick}: streams is an object")
    try:
        document["streams"] = {
            name: StreamTick(part["digest"], part["rows"]) for name, part in streams.items()
        }
    except (KeyError, TypeError, LeafError) as error:
        raise CloneDirectoryError(f"segment manifest {tick}: {error}") from error
    if "calls" in document:
        try:
            leaf_mod.tick_calls_of(document)
        except LeafError as error:
            raise CloneDirectoryError(f"segment manifest {tick}: {error}") from error
    if names is not None and sorted(document["streams"]) != sorted(names):
        raise CloneDirectoryError(
            f"segment manifest {tick} names streams {sorted(document['streams'])}, "
            f"not the clone's {sorted(names)}"
        )
    return document


def _rebuild_leaf(document: Mapping[str, Any]) -> bytes:
    """A committed tick's leaf, rebuilt from its segment manifest and checked against its digest."""
    rebuilt = leaf_mod.tick_leaf(
        document["tick"],
        document["streams"],
        document["entries"],
        leaf_mod.tick_calls_of(document),
    )
    if _digest(rebuilt) != document["leaf"]:
        raise CloneDirectoryError(f"segment manifest {document['tick']} does not give its leaf")
    return rebuilt


#: The errnos that mean another process holds the lock; any other lock failure is its own error.
_HELD_ERRNOS = frozenset({errno.EWOULDBLOCK, errno.EAGAIN})
if sys.platform == "win32":  # pragma: no cover - the CI matrix runs Linux and macOS
    _HELD_ERRNOS = _HELD_ERRNOS | {errno.EACCES, errno.EDEADLK}


class _LockHeld(CloneDirectoryError):
    """Another process holds the directory's lock (``FLX-3408``): the one lock failure worth retrying."""


class _Lock:
    """An exclusive, non-blocking advisory lock on the clone directory, held until released."""

    def __init__(self, root: Path, *, retry_seconds: float = 0.0) -> None:
        self._descriptor: Optional[int] = None
        deadline = time.monotonic() + retry_seconds
        while True:
            try:
                self._take(root)
                return
            except _LockHeld:
                if time.monotonic() >= deadline:
                    raise
                time.sleep(_LOCK_RETRY_STEP)

    def _take(self, root: Path) -> None:
        descriptor = -1
        try:
            if sys.platform == "win32":  # pragma: no cover - the CI matrix runs Linux and macOS
                import msvcrt

                descriptor = os.open(root / ".lock", os.O_RDWR | os.O_CREAT, 0o600)
                msvcrt.locking(descriptor, msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)
                descriptor = os.open(root, flags)
                fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as error:
            if descriptor >= 0:
                os.close(descriptor)
            raise self._refusal(root, error) from None
        self._descriptor = descriptor

    @staticmethod
    def _refusal(root: Path, error: OSError) -> CloneDirectoryError:
        if error.errno in _HELD_ERRNOS:
            return _LockHeld(f"another writer holds the clone directory {root}")
        name = errno.errorcode.get(error.errno or 0, str(error.errno))
        return CloneDirectoryError(f"the clone directory cannot be locked ({name}): {root}")

    def release(self) -> None:
        descriptor, self._descriptor = self._descriptor, None
        if descriptor is None:
            return
        if sys.platform == "win32":  # pragma: no cover
            import msvcrt

            os.lseek(descriptor, 0, os.SEEK_SET)
            msvcrt.locking(descriptor, msvcrt.LK_UNLCK, 1)
        os.close(descriptor)  # closing the descriptor drops a flock


@_guarded_io
def writer_lock_held(path: "os.PathLike[str] | str") -> bool:
    """Whether a process holds the writer lock of the clone directory at *path* (ADR 0045 section 4).

    A probe: it asks for the lock without blocking, and a lock it gets is dropped at once. It
    repairs nothing and writes nothing, so it cannot disturb a live writer; the lock is asked for
    shared, so two probes never refuse each other. A clone whose process died holds none, whatever
    its ``live.json`` says.
    """
    with _no_links():
        root = safeio.require_real_directory(path)
    if sys.platform == "win32":  # pragma: no cover - the CI matrix runs Linux and macOS
        try:
            _Lock(root).release()
        except _LockHeld:
            return True
        return False
    import fcntl

    flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)
    descriptor = os.open(root, flags)
    try:
        fcntl.flock(descriptor, fcntl.LOCK_SH | fcntl.LOCK_NB)
    except OSError as error:
        if error.errno in _HELD_ERRNOS:
            return True
        raise
    finally:
        os.close(descriptor)  # closing the descriptor drops the lock
    return False


def _has_manifest(segments: Path, tick: int) -> bool:
    try:
        return stat.S_ISREG(os.lstat(segments / f"{tick:012d}.manifest.json").st_mode)
    except FileNotFoundError:
        return False


@_guarded_io
def committed_tick_from(path: "os.PathLike[str] | str", known: int = 0) -> int:
    """The last tick whose segment manifest is there, looked for from tick *known* on.

    A cheap reading for a watcher that has already read the clone in full (:meth:`CloneDirectory.open`
    audits and checks everything): it takes no lock, follows no link (the ``segments`` directory included) and reads no file, only asks
    whether the manifest of tick ``known + 1``, ``known + 2`` and so on exists, so what it costs is
    the ticks made since *known*. It checks nothing else: the count is a hint, not a verdict. When
    the manifest of *known* itself is gone (a clone that was replaced) it counts from the start.
    """
    with _no_links():
        root = safeio.require_real_directory(path)
        segments = safeio.require_real_directory(root / "segments")
    tick = known if known > 0 and _has_manifest(segments, known) else 0
    while _has_manifest(segments, tick + 1):
        tick += 1
    return tick


@_guarded_io
def committed_head_through(path: "os.PathLike[str] | str", tick: int) -> Optional[str]:
    """The tree head over the leaves of the genesis and ticks ``1`` to *tick*, read from ``leaves.ndjson`` alone.

    The companion of :func:`committed_tick_from` for a watcher: it takes no lock and follows no
    link, reads one file and checks nothing else. A watcher asks only when the tick moved. A
    tick's manifest is committed before its leaf line is appended, so ``None`` while the file
    holds no leaf for *tick* yet: the watcher keeps the tick and head it has.
    """
    with _no_links():
        root = safeio.require_real_directory(path)
    lines = _scan_leaves(root / "leaves.ndjson")[0]
    if len(lines) < tick + 1:
        return None
    return leaf_mod.head(lines[: tick + 1])


def _encode_start(
    manifest: Mapping[str, Any], source: Mapping[str, Any]
) -> Tuple[bytes, bytes, bytes]:
    """Check *manifest* and *source* and encode the genesis leaf, ``clone.json`` and ``source.json``.

    Runs before the first write, so a document that cannot be written leaves the path as it was.
    """
    _check_manifest(manifest)
    checked = _check_source(source)
    try:
        genesis = leaf_mod.genesis_leaf(manifest["genesis"])
        manifest_bytes = canonical_bytes(dict(manifest)) + b"\n"
        source_bytes = canonical_bytes(checked) + b"\n"
    except CloneDirectoryError:
        raise
    except (FluxError, LeafError, UnicodeError) as error:
        raise CloneDirectoryError(f"the clone cannot be written: {error}") from error
    return genesis, manifest_bytes, source_bytes


def _make_root(target: Path) -> Tuple[Path, List[Path]]:
    """Make *target* and its missing folders, owner-only; returns the directory and the folders made.

    The folders above the clone are made for their owner alone and the clone's own directory is set
    private. On a refusal only a folder this call made is removed, so the path is left as it was.
    """
    missing = _missing_ancestors(target)
    made: List[Path] = []
    try:
        with _no_links():
            for ancestor in reversed(missing[1:]):
                if make_private_folder(ancestor):
                    made.append(ancestor)
                safeio.require_real_directory(ancestor)
            if missing and missing[0] == target and make_private_folder(target):
                made.append(target)
            root = safeio.require_real_directory(target, create=True)
        _make_private(root, made=bool(made) and made[-1] == target)
    except BaseException:
        # A refusal after the directories were made (a link planted at the path in between)
        # leaves the path as it was.
        _remove_made(list(reversed(made)))
        raise
    return root, made


class CloneDirectory:
    """A clone directory, open for reading, or for writing when it holds the lock.

    Use :meth:`create` to start a clone and :meth:`open` to read or continue one. A writer closes
    its handle (or uses it as a context manager) to release the lock.
    """

    def __init__(
        self,
        root: Path,
        manifest: Dict[str, Any],
        leaves: List[bytes],
        lock: Optional[_Lock],
    ) -> None:
        self._root = root
        self._manifest = manifest
        self._leaves = leaves
        self._lock = lock
        self._broken = False
        self._made: Tuple[Path, ...] = ()

    # -- opening --------------------------------------------------------------------------

    @classmethod
    @_guarded_io
    def create(
        cls,
        path: "os.PathLike[str] | str",
        manifest: Mapping[str, Any],
        source: Mapping[str, Any],
    ) -> "CloneDirectory":
        """Start a clone at *path*, which is missing or an empty directory; returns the writer.

        The manifest, *source* and genesis leaf are checked and encoded before the first write,
        so a document that cannot be written leaves *path* as it was. The lock is then taken and
        the directory checked empty under it, so two creates cannot both pass. Writes leaf 0
        (genesis, from the manifest's run digest), then *source* as ``source.json`` (see
        :meth:`read_source`), and last ``clone.json``, the manifest, which is never written again:
        the clone exists from that write. A failure after the first write removes what this call
        made, files and directories it created itself under *path*, and nothing else; a link is
        never followed.
        """
        genesis, manifest_bytes, source_bytes = _encode_start(manifest, source)
        root, made = _make_root(Path(path))
        lock: Optional[_Lock] = None
        started = False
        try:
            lock = _Lock(root)
            leftovers = [
                name
                for name in os.listdir(root)
                if not (sys.platform == "win32" and name == ".lock")
            ]
            if leftovers:
                raise CloneDirectoryError(f"{root} is not empty; a clone starts in a new directory")
            started = True
            (root / "segments").mkdir()
            (root / "segments" / _STREAMS_DIR).mkdir()
            safeio.write_bytes_atomic(root / "leaves.ndjson", genesis + b"\n")
            safeio.write_bytes_atomic(root / _SOURCE_NAME, source_bytes)
            safeio.write_bytes_atomic(root / "clone.json", manifest_bytes)
        except BaseException:
            # What this create made is removed while it still holds the lock, so no writer that
            # opens the path meanwhile can lose a file to it; the lock goes last.
            try:
                if started:
                    _unmake(root)
                _remove_made(list(reversed(made)))
            finally:
                if lock is not None:
                    lock.release()
            raise
        created = cls(root, dict(manifest), [genesis], lock)
        created._made = tuple(made)
        return created

    @property
    def made_folders(self) -> Tuple[Path, ...]:
        """The folders :meth:`create` made for this clone, shallowest first (its own last when it made it)."""
        return self._made

    @classmethod
    @_guarded_io
    def open(cls, path: "os.PathLike[str] | str", *, writer: bool = False) -> "CloneDirectory":
        """Open the clone at *path*; with *writer*, take the lock and :meth:`repair` first.

        A reader takes no lock and sees only the ticks whose manifest exists. A clone with no
        ``source.json``, or one that is not the closed shape, is refused.
        """
        with _no_links():
            root = safeio.require_real_directory(path)
        if not root.is_dir():
            raise CloneDirectoryError(f"{root} is not a clone directory")
        # A writer that starts retries for a second: a liveness probe holds the lock for an instant.
        lock = _Lock(root, retry_seconds=_LOCK_RETRY_SECONDS) if writer else None
        try:
            _audit(root)
            manifest = cls._read_manifest(root)
            _read_source(root)
            directory = cls(root, manifest, [], lock)
            if writer:
                directory.repair()
            directory._load()
        except BaseException:
            if lock is not None:
                lock.release()
            raise
        return directory

    @staticmethod
    def _read_manifest(root: Path) -> Dict[str, Any]:
        if not os.path.lexists(root / "clone.json"):
            raise CloneDirectoryError(
                f"{root} has no clone.json: it is not a clone, or it is a clone whose start "
                "did not finish and can be removed"
            )
        data = _read(root / "clone.json", "clone.json")
        try:
            manifest = json.loads(data.decode("utf-8"))
        except (UnicodeDecodeError, ValueError) as error:
            raise CloneDirectoryError(f"clone.json is JSON: {error}") from error
        _check_manifest(manifest)
        return dict(manifest)

    def lock_descriptor(self) -> Optional[int]:
        """The descriptor of the directory the writer lock is held on; ``None`` for a reader (or on Windows, where the lock is a file)."""
        if self._lock is None or sys.platform == "win32":
            return None
        return self._lock._descriptor

    def close(self) -> None:
        """Release the writer lock; a reader has none."""
        if self._lock is not None:
            self._lock.release()
            self._lock = None

    def __enter__(self) -> "CloneDirectory":
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    # -- reading --------------------------------------------------------------------------

    @property
    def path(self) -> Path:
        return self._root

    @property
    def manifest(self) -> Dict[str, Any]:
        """The clone manifest (a copy)."""
        return json.loads(json.dumps(self._manifest))

    @property
    def clone_id(self) -> str:
        return str(self._manifest["cloneId"])

    @property
    def is_writer(self) -> bool:
        return self._lock is not None

    @_guarded_io
    def read_source(self) -> Dict[str, Any]:
        """``source.json`` as a closed, typed document, read through the size cap.

        ``bundle`` (string), ``stateDir`` (string or null), ``runId`` (16 hex digits),
        ``simulationId`` and ``zone`` (string or null) and ``reach`` (null, or ``until``,
        ``emit`` and ``column``, all strings). Anything else is ``FLX-3408``.
        """
        return _read_source(self._root)

    def _segments(self) -> Path:
        return self._root / "segments"

    def _manifest_path(self, tick: int) -> Path:
        return self._segments() / f"{tick:012d}.manifest.json"

    def _stream_dir(self, expose_id: str) -> Path:
        return self._segments() / _STREAMS_DIR / _check_expose_id(expose_id)

    def _stream_path(self, expose_id: str, tick: int) -> Path:
        return self._stream_dir(expose_id) / f"{tick:012d}.ndjson"

    def _committed_ticks(self) -> int:
        """The count of contiguous segment manifests from tick 1; a gap beyond it is refused.

        Only a regular file counts as a manifest.
        """
        seen = set()
        segments = self._segments()
        if segments.exists():
            for entry in os.scandir(segments):
                match = _MANIFEST_NAME.match(entry.name)
                if match and entry.is_file(follow_symlinks=False):
                    seen.add(int(match.group(1)))
        committed = 0
        while committed + 1 in seen:
            committed += 1
        stray = sorted(tick for tick in seen if tick > committed)
        if stray:
            raise CloneDirectoryError(
                f"segment manifest {stray[0]} has no manifest for tick {committed + 1} before it"
            )
        return committed

    def _segment(self, tick: int) -> Dict[str, Any]:
        """Segment manifest *tick*, read through the size cap; its streams are the clone's."""
        return _read_segment_manifest(
            _read(self._manifest_path(tick), f"segment manifest {tick}"),
            tick,
            self._manifest["streams"],
        )

    def _leaf_lines(self) -> List[bytes]:
        """The whole lines of ``leaves.ndjson``; a part of a line at the end is left out."""
        return _scan_leaves(self._root / "leaves.ndjson")[0]

    @_guarded_io
    def _load(self) -> None:
        committed = self._committed_ticks()
        lines = self._leaf_lines()
        if len(lines) < committed + 1:
            if self._lock is not None or not lines:
                raise CloneDirectoryError(
                    f"leaves.ndjson holds {len(lines)} leaves for {committed} committed ticks; "
                    "open the clone as its writer to repair it"
                )
            # A reader beside a live writer can see a manifest before its leaf line: the leaf is
            # a pure function of the manifest, so it is rebuilt here, in memory, as repair does.
            for tick in range(len(lines), committed + 1):
                lines.append(_rebuild_leaf(self._segment(tick)))
        leaves = lines[: committed + 1]
        try:
            genesis = leaf_mod.read_leaf(leaves[0])
            if genesis["tick"] != 0 or genesis["genesis"] != self._manifest["genesis"]:
                raise CloneDirectoryError("leaf 0 is not the genesis leaf of clone.json")
            for tick in range(1, committed + 1):
                if leaf_mod.read_leaf(leaves[tick])["tick"] != tick:
                    raise CloneDirectoryError(f"leaf line {tick} is not the leaf of tick {tick}")
        except LeafError as error:
            raise CloneDirectoryError(str(error)) from error
        self._leaves = leaves

    def committed_tick(self) -> int:
        """The last committed tick (0 when only genesis is)."""
        return len(self._leaves) - 1

    def leaves(self) -> List[bytes]:
        """The canonical bytes of leaves 0 through the committed tick."""
        return list(self._leaves)

    def head(self) -> str:
        """The tree head over every committed leaf; it never reads the clone's identity."""
        return leaf_mod.head(self._leaves)

    @_guarded_io
    def segment_manifest(self, tick: int) -> Dict[str, Any]:
        """The segment manifest of committed tick *tick*, its streams as :class:`StreamTick`."""
        if not 1 <= tick <= self.committed_tick():
            raise CloneDirectoryError(f"tick {tick} is not committed")
        return self._segment(tick)

    @_guarded_io
    def read_stream_tick(self, expose_id: str, tick: int, *, limit: int) -> Optional[bytes]:
        """The bytes of stream *expose_id* for committed tick *tick*, as stored; ``None`` above *limit*.

        Read with no link followed and never more than *limit* + 1 bytes: a file whose size is
        above *limit* (looked at before the read, and by the bytes read after it) is ``None``
        and is not read. Nothing is checked against the tick's manifest here; :meth:`check` does
        that, and a verifier compares the bytes with what the bundle gives.
        """
        if not 1 <= tick <= self.committed_tick():
            raise CloneDirectoryError(f"tick {tick} is not committed")
        if expose_id not in self._manifest["streams"]:
            raise CloneDirectoryError("the clone has no such stream")
        what = f"{expose_id} tick {tick}"
        descriptor = _open_plain(self._stream_path(expose_id, tick), what)
        try:
            if os.fstat(descriptor).st_size > limit:
                return None
            parts: List[bytes] = []
            held = 0
            while held <= limit:
                chunk = os.read(descriptor, min(_CHUNK, limit + 1 - held))
                if not chunk:
                    break
                parts.append(chunk)
                held += len(chunk)
        finally:
            os.close(descriptor)
        return None if held > limit else b"".join(parts)

    # -- writing --------------------------------------------------------------------------

    def _require_writer(self) -> _Lock:
        if self._lock is None:
            raise CloneDirectoryError("this handle is a reader; open the clone with writer=True")
        if self._broken:
            raise CloneDirectoryError(
                "an earlier write through this handle failed, so what is on disk is not known to "
                "it; open the clone again as its writer, which repairs it"
            )
        return self._lock

    def _require_real_layout(self, names: Sequence[str]) -> None:
        """The root, ``segments/``, ``segments/streams/`` and each stream directory are real.

        Checked parent first, with ``lstat``, before each tick's writes: a directory swapped for a
        link since the last tick is refused instead of being written through (threat row C9).
        """
        _real_dir(self._root, create=False)
        _real_dir(self._segments(), create=False)
        _real_dir(self._segments() / _STREAMS_DIR, create=True)
        for name in names:
            _real_dir(self._stream_dir(name), create=True)

    @_guarded_io
    def write_tick(
        self, k: int, streams: Mapping[str, bytes], leaf: bytes, *, durable: bool = True
    ) -> None:
        """Commit tick *k*, which must be the committed tick plus one.

        *streams* holds every stream's NDJSON bytes for the tick (empty bytes for a stream with
        no row) and *leaf* is the tick's leaf, which must say exactly what *streams* digest to.
        Order: each stream file, then the segment manifest (the commit), then the leaf line.
        The manifest is flushed through the drive's cache (:func:`flux_engine.safeio.sync_file`)
        unless *durable* is ``False``: a writer of many ticks at once says so and ends with
        :meth:`flush_to_drive`.
        """
        self._require_writer()
        if k != self.committed_tick() + 1:
            raise CloneDirectoryError(
                f"tick {k} is out of order: the next tick is {self.committed_tick() + 1}"
            )
        names = list(self._manifest["streams"])
        if sorted(streams) != sorted(names):
            raise CloneDirectoryError(f"a tick holds exactly the streams {names}")
        try:
            document = leaf_mod.read_leaf(leaf)
            parts = {name: StreamTick.of(streams[name]) for name in names}
        except LeafError as error:
            raise CloneDirectoryError(str(error)) from error
        if document["tick"] != k:
            raise CloneDirectoryError(f"the leaf is for tick {document['tick']}, not {k}")
        if document["streams"] != {name: part.as_document() for name, part in parts.items()}:
            raise CloneDirectoryError("the leaf does not say what the stream bytes digest to")
        self._require_real_layout(names)
        try:
            for name in names:
                safeio.write_bytes_atomic(self._stream_path(name, k), streams[name])
            # The manifest is the commit, and the flush that makes it durable takes the stream
            # files before it along; the leaf line is plain, as repair writes it back from the manifest.
            safeio.write_bytes_atomic(
                self._manifest_path(k),
                _segment_manifest_bytes(k, parts, leaf) + b"\n",
                to_drive=durable,
            )
            self._append_leaf(leaf)
        except BaseException:
            # A write that fails part way leaves files this handle cannot account for: the
            # handle takes no further write, and the next writer open repairs the directory.
            self._broken = True
            raise
        self._leaves.append(leaf)

    @_guarded_io
    def adopt_tick(
        self,
        source: "CloneDirectory",
        k: int,
        leaf: bytes,
        *,
        checked: Optional[Mapping[Tuple[str, int], cow.Identity]] = None,
    ) -> int:
        """Commit tick *k* as a copy of *source*'s tick *k*, whose leaf is *leaf*; the stream files cloned.

        The same commit as :meth:`write_tick`, with each stream file made by :func:`flux_engine.clone.cow.copy_file`:
        a clone that shares the source's blocks where the filesystem has them, a plain copy otherwise,
        so the time it takes does not grow with the size of the file. The bytes of a clone are not read
        again: the caller has verified that the source holds (``fork`` regenerates the ticks it takes),
        and a plain copy is checked against the digest the source's segment manifest names. *checked* maps
        ``(stream, tick)`` to :func:`flux_engine.clone.cow.identity` of the file as it was when the caller
        checked it; a source file that is not that file any more is refused. The leaf
        and the segment manifest are the source's. Nothing is flushed through the drive's cache tick by
        tick; end with :meth:`flush_to_drive`. Returns how many stream files were cloned.
        """
        self._require_writer()
        if k != self.committed_tick() + 1:
            raise CloneDirectoryError(
                f"tick {k} is out of order: the next tick is {self.committed_tick() + 1}"
            )
        names = list(self._manifest["streams"])
        if sorted(source._manifest["streams"]) != sorted(names):
            raise CloneDirectoryError("a tick is adopted from a clone with the same streams")
        segment = source._segment(k)
        if segment["leaf"] != _digest(leaf):
            raise CloneDirectoryError(f"leaf {k} is not the one segment manifest {k} names")
        parts: Dict[str, StreamTick] = segment["streams"]
        try:
            document = leaf_mod.read_leaf(leaf)
        except LeafError as error:
            raise CloneDirectoryError(str(error)) from error
        if document["tick"] != k or document["streams"] != {
            name: part.as_document() for name, part in parts.items()
        }:
            raise CloneDirectoryError(f"leaf {k} does not say what its segment manifest says")
        self._require_real_layout(names)
        cloned = 0
        try:
            for name in names:
                cloned += self._adopt_stream(
                    source,
                    name,
                    k,
                    parts[name],
                    None if checked is None else checked.get((name, k)),
                )
            safeio.write_bytes_atomic(
                self._manifest_path(k), _segment_manifest_bytes(k, parts, leaf) + b"\n"
            )
            self._append_leaf(leaf)
        except BaseException:
            self._broken = True
            raise
        self._leaves.append(leaf)
        return cloned

    def _adopt_stream(
        self,
        source: "CloneDirectory",
        name: str,
        k: int,
        part: StreamTick,
        expect: Optional[cow.Identity],
    ) -> int:
        """One stream file of tick *k*, copied from *source* to a staged name and renamed; 1 when cloned."""
        target = self._stream_path(name, k)
        staged = target.parent / f".{target.name}-{secrets.token_hex(8)}.tmp"
        try:
            result = cow.copy_file(source._stream_path(name, k), staged, expect=expect)
            if result.sha256 is not None and "sha256:" + result.sha256 != part.digest:
                raise CloneDirectoryError(
                    f"stream file {name} of tick {k} is not what its segment manifest names"
                )
            os.replace(staged, target)
            safeio._fsync_directory(target.parent)
        except BaseException:
            staged.unlink(missing_ok=True)
            raise
        return 1 if result.cloned else 0

    @_guarded_io
    def stream_identity(self, expose_id: str, tick: int) -> cow.Identity:
        """:func:`flux_engine.clone.cow.identity` of the plain file that holds stream *expose_id* for tick *tick*."""
        if not 1 <= tick <= self.committed_tick():
            raise CloneDirectoryError(f"tick {tick} is not committed")
        path = self._stream_path(expose_id, tick)
        found = os.lstat(path)
        if not stat.S_ISREG(found.st_mode):
            raise CloneDirectoryError(f"stream {expose_id} tick {tick} is not a plain file: {path}")
        return cow.identity(found)

    @_guarded_io
    def flush_to_drive(self) -> None:
        """Make what was written without :meth:`write_tick`'s own flush durable: the folders, then the drive's cache.

        The folders that hold the renames are flushed, and the leaves file is flushed through the
        drive's cache, which on macOS takes everything the drive has been given before it.
        """
        self._require_writer()
        folders = [self._segments(), self._segments() / _STREAMS_DIR]
        folders += [self._stream_dir(name) for name in self._manifest["streams"]]
        for folder in folders:
            safeio._fsync_directory(folder)
        safeio._fsync_directory(self._root)
        descriptor = os.open(
            self._root / "leaves.ndjson", os.O_WRONLY | getattr(os, "O_NOFOLLOW", 0)
        )
        try:
            safeio.sync_file(descriptor, to_drive=True)
        finally:
            os.close(descriptor)

    # -- checkpoints ----------------------------------------------------------------------

    @property
    def checkpoint_store(self) -> Path:
        """The root of the checkpoints' store; read and written only through ADR 0040's functions."""
        return self._root / CHECKPOINT_STORE

    @_guarded_io
    def read_receipt(self) -> Optional[bytes]:
        """The bytes of ``checkpoints.json``, read without following a link; ``None`` when there is none."""
        if not os.path.lexists(self._root / CHECKPOINT_RECEIPT):
            return None
        return _read(self._root / CHECKPOINT_RECEIPT, CHECKPOINT_RECEIPT)

    @_guarded_io
    def remove_receipt(self) -> None:
        """Remove ``checkpoints.json``, a plain file, if there is one; a link there is refused."""
        self._require_writer()
        path = self._root / CHECKPOINT_RECEIPT
        if not os.path.lexists(path):
            return
        if not stat.S_ISREG(os.lstat(path).st_mode):
            raise CloneDirectoryError(f"{CHECKPOINT_RECEIPT} is not a plain file")
        os.unlink(path)
        safeio._fsync_directory(self._root, to_drive=True)

    @_guarded_io
    def write_receipt(self, data: bytes) -> None:
        """Replace ``checkpoints.json`` with *data* (staged, synced, renamed): a checkpoint's commit."""
        self._require_writer()
        _real_dir(self._root, create=False)
        try:
            safeio.write_bytes_atomic(self._root / CHECKPOINT_RECEIPT, data, to_drive=True)
        except BaseException:
            self._broken = True
            raise

    @_guarded_io
    def _append_leaf(self, leaf: bytes) -> None:
        stream: BinaryIO = safeio.open_append(self._root / "leaves.ndjson")
        with stream:
            stream.write(leaf + b"\n")
            stream.flush()
            safeio.sync_file(stream.fileno())

    @_guarded_io
    def repair(self) -> None:
        """Undo what a crash left (threat row C10), under the lock. Safe to run again.

        A tick is committed when its segment manifest exists. Files of a tick without one are
        removed, staged files left by a crash are removed (in the root, in ``segments/`` and in
        each stream directory), ``leaves.ndjson`` is cut to the whole lines of the committed
        ticks, and a committed tick's missing leaf line is written back from its manifest.
        """
        self._require_writer()
        committed = self._committed_ticks()
        for entry in list(os.scandir(self._root)):
            if _is_staged(entry.name) and entry.is_file(follow_symlinks=False):
                os.unlink(entry.path)
        segments = self._segments()
        if segments.exists():
            for entry in list(os.scandir(segments)):
                if entry.is_dir(follow_symlinks=False):
                    if entry.name == _STREAMS_DIR:
                        for stream in list(os.scandir(entry.path)):
                            if stream.is_dir(follow_symlinks=False):
                                self._sweep(Path(stream.path), committed)
                elif _is_staged(entry.name):
                    os.unlink(entry.path)
        lines, _, total = _scan_leaves(self._root / "leaves.ndjson")
        keep = min(len(lines), committed + 1)
        size = sum(len(line) + 1 for line in lines[:keep])
        if size != total:
            descriptor = os.open(
                self._root / "leaves.ndjson", os.O_WRONLY | getattr(os, "O_NOFOLLOW", 0)
            )
            try:
                os.ftruncate(descriptor, size)
                safeio.sync_file(descriptor, to_drive=True)
            finally:
                os.close(descriptor)
        for tick in range(keep, committed + 1):
            self._append_leaf(_rebuild_leaf(self._segment(tick)))

    def _sweep(self, directory: Path, committed: int) -> None:
        """Remove the stream files of ticks beyond *committed*, and staged files, in one stream."""
        for entry in list(os.scandir(directory)):
            match = _SEGMENT_NAME.match(entry.name)
            if (match and int(match.group(1)) > committed) or _is_staged(entry.name):
                os.unlink(entry.path)

    # -- verifying ------------------------------------------------------------------------

    @_guarded_io
    def check(self, after: int = 0) -> str:
        """Recompute the record and return the head, or raise :class:`CloneDirectoryError`.

        Every committed tick's stream files are read (a chunk at a time) and digested again and
        compared with its segment manifest, its manifest's leaf is rebuilt and compared with the
        leaf line, no file stands outside the layout (the stream directories are scanned too),
        and the head is recomputed over the leaves. A staged file a writer has not yet renamed or
        repair has not yet swept is not a stray. A reader's check also lets the stream files of
        tick ``committed + 1`` stand, which a live writer writes before its manifest; a writer's
        check, which runs after repair, does not.

        With *after* the files, manifests and leaf lines of ticks ``1..after`` are not read again:
        a check from a checkpoint (:func:`~flux_engine.clone.verify.verify_clone`), whose tree edge
        stands for those ticks. The layout and the head are still checked in full.
        """
        _audit(self._root)
        # ``entries.ndjson`` is the entries log (flux_engine.clone.entries): bound by the leaves, not read here.
        # ``outcomes/`` and ``outcomes.ndjson`` are a model-assisted clone's outcome store and its index
        # (flux_engine_agentic.outcomes): each outcome's digest is bound by a leaf, not read here.
        expected = {"clone.json", "leaves.ndjson", "segments", _SOURCE_NAME, "entries.ndjson"}
        expected |= {OUTCOMES_DIR, OUTCOMES_INDEX}
        expected |= {CHECKPOINT_STORE, CHECKPOINT_RECEIPT}
        expected |= set(CONTROL_FILES)
        if sys.platform == "win32":  # pragma: no cover - the lock file is Windows only
            expected.add(".lock")
        for entry in os.scandir(self._root):
            if entry.name not in expected and not _is_staged(entry.name):
                raise CloneDirectoryError(f"{entry.name} is not part of a clone directory")
        names = list(self._manifest["streams"])
        committed = self.committed_tick()
        self._check_segments(names, committed)
        for tick in range(max(after, 0) + 1, committed + 1):
            document = self.segment_manifest(tick)
            for name in names:
                actual = _stream_tick_of_file(self._stream_path(name, tick), f"{name} tick {tick}")
                if actual != document["streams"][name]:
                    raise CloneDirectoryError(f"{name} tick {tick} does not match its manifest")
            if _rebuild_leaf(document) != self._leaves[tick]:
                raise CloneDirectoryError(f"leaf {tick} does not match segment manifest {tick}")
        return self.head()

    def _check_segments(self, names: Sequence[str], committed: int) -> None:
        """Nothing in ``segments/`` or under ``segments/streams/`` but the committed record.

        A reader (no lock) lets stand the manifests a live writer has committed since the reader
        loaded, and the stream files of the tick after the last of them: a writer writes those
        before the manifest that commits the tick. Only the ticks the reader loaded are digested.
        """
        segments = self._segments()
        try:
            entries = list(os.scandir(segments))
        except FileNotFoundError:
            raise CloneDirectoryError(f"segments/ is missing: {segments}") from None
        # A reader may be behind a live writer that has committed ticks since the reader loaded:
        # the manifests on disk now, and the next tick's stream files, are the writer's record.
        last = committed if self._lock is not None else max(committed, self._committed_ticks())
        reach = last if self._lock is not None else last + 1
        manifests = {f"{tick:012d}.manifest.json" for tick in range(1, last + 1)}
        for entry in entries:
            plain = entry.is_file(follow_symlinks=False)
            if entry.name == _STREAMS_DIR and entry.is_dir(follow_symlinks=False):
                continue
            if plain and (entry.name in manifests or _is_staged(entry.name)):
                continue
            raise CloneDirectoryError(f"segments/{entry.name} is not part of the committed record")
        streams = segments / _STREAMS_DIR
        if not streams.exists():
            return
        for entry in os.scandir(streams):
            if entry.name not in names or not entry.is_dir(follow_symlinks=False):
                raise CloneDirectoryError(
                    f"segments/{_STREAMS_DIR}/{entry.name} is not one of the clone's streams"
                )
            for item in os.scandir(entry.path):
                match = _SEGMENT_NAME.match(item.name)
                wanted = match is not None and 1 <= int(match.group(1)) <= reach
                if not item.is_file(follow_symlinks=False) or not (wanted or _is_staged(item.name)):
                    raise CloneDirectoryError(
                        f"segments/{_STREAMS_DIR}/{entry.name}/{item.name} "
                        "is not part of the committed record"
                    )
