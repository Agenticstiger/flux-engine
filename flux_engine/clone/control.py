# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The control file of a running clone (ADR 0045 section 4).

Pause, resume, a new pace and stop reach a running clone through one file in its directory.
There is no socket. Three files, all outside every leaf, manifest, checkpoint and receipt, so a
pause and a resume give the same bytes as a run without them, and ``replay`` and ``verify`` read
none of them:

``control.json``
    The request: RFC 8785 JSON with a format name, a sequence number, the state asked for
    (``run``, ``pause`` or ``stop``) or ``null`` to keep it, a pace or ``null`` to keep it, and the
    surface that asked (``cli``, ``api``, ``tui`` or ``mcp``).
``control.lock``
    The requesters' lock. A requester holds it from before it writes until the writer has
    acknowledged its request or a bounded wait ends, so no request overwrites one the writer has
    not seen.
``live.json``
    The writer's acknowledgement: the sequence number it last acted on and the surface that asked,
    and the state, pace, ticks per second and lag the writer last reported.

**One requester function.** :func:`request_control` is the only way a surface writes
``control.json``. It writes only when the last request written is the last one acknowledged.

**The writer reads strictly.** :class:`ControlChannel` opens the file without following a link,
checks that it is a regular file of at most 4 KiB owned by the clone's owner (the user that owns
the clone directory) with no group or other permission, and parses it by name: an unknown member,
a sequence number other than the last one plus one and a pace that does not parse are each
refused. A refused file is logged by its refusal's name and the writer runs on.

**Alive or not** is told by the directory's writer lock alone (:func:`liveness`), never by what
``live.json`` says: a clone whose process died reads as stopped.

These checks are POSIX ones. Where there is no ``fcntl`` (Windows), a request is refused with a
usage error.
"""

from __future__ import annotations

import errno
import json
import logging
import os
import secrets
import stat
import sys
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path
from typing import Any, Callable, Dict, Optional, Set, Union

from flux_engine.api.clone import CloneControlResult
from flux_engine.clone.directory import CONTROL_FILES, writer_lock_held
from flux_engine.clone.run import POLL_SECONDS, CloneUsageError, WallClock, parse_pace
from flux_engine.core.canonical import canonical_bytes

__all__ = [
    "CONTROL_FORMAT",
    "LIVE_FORMAT",
    "LIVE_STATES",
    "MAX_BYTES",
    "POLL_SECONDS",
    "REQUEST_STATES",
    "SURFACES",
    "ControlChannel",
    "ControlRefused",
    "ControlRequest",
    "LiveRecord",
    "liveness",
    "open_channel",
    "parse_live",
    "parse_request",
    "rate_text",
    "read_live",
    "request_control",
]

CONTROL_FORMAT = "flux-clone-control/1"
LIVE_FORMAT = "flux-clone-live/1"
CONTROL_NAME, LOCK_NAME, LIVE_NAME = CONTROL_FILES

#: The most bytes either file may hold. A request is a few hundred.
MAX_BYTES = 4096
#: The surfaces a request can name.
SURFACES = ("cli", "api", "tui", "mcp")
#: The states a request can ask for; ``None`` keeps the state.
REQUEST_STATES = ("run", "pause", "stop")
#: The states the writer reports in ``live.json``.
LIVE_STATES = ("running", "paused", "stopped")
#: How long a requester waits for the writer's acknowledgement, and for the requesters' lock.
DEFAULT_WAIT_SECONDS = 5.0
#: How often a requester looks at ``live.json`` while it waits.
_LOOK_SECONDS = 0.02
#: The most characters of a pace a request may carry.
_MOST_PACE_CHARS = 40
#: The largest sequence number: the top of the integers RFC 8785 writes exactly.
_MOST_SEQUENCE = 2**53 - 1

_LOG = logging.getLogger(__name__)

_REQUEST_KEYS = frozenset({"format", "pace", "sequence", "state", "surface"})
_LIVE_KEYS = frozenset(
    {"format", "lagMs", "pace", "sequence", "state", "surface", "ticksPerSecond"}
)


class ControlRefused(ValueError):
    """A control or live file that is not acceptable; :attr:`name` says why, in a word or two.

    The detail never holds a byte of the file, so a log line cannot be filled by whoever wrote it.
    """

    def __init__(self, name: str, detail: str) -> None:
        super().__init__(f"{name}: {detail}")
        self.name = name
        self.detail = detail


@dataclass(frozen=True)
class ControlRequest:
    """One request, as the file holds it."""

    sequence: int
    surface: str
    state: Optional[str] = None
    pace: Optional[str] = None

    def to_bytes(self) -> bytes:
        document: Dict[str, Any] = {
            "format": CONTROL_FORMAT,
            "pace": self.pace,
            "sequence": self.sequence,
            "state": self.state,
            "surface": self.surface,
        }
        return canonical_bytes(document) + b"\n"


@dataclass(frozen=True)
class LiveRecord:
    """The writer's last report, as ``live.json`` holds it."""

    sequence: int
    surface: Optional[str]
    state: str
    pace: str
    ticks_per_second: str
    lag_ms: int

    def to_bytes(self) -> bytes:
        document: Dict[str, Any] = {
            "format": LIVE_FORMAT,
            "lagMs": self.lag_ms,
            "pace": self.pace,
            "sequence": self.sequence,
            "state": self.state,
            "surface": self.surface,
            "ticksPerSecond": self.ticks_per_second,
        }
        return canonical_bytes(document) + b"\n"


def rate_text(ticks: int, seconds: Fraction) -> str:
    """*ticks* over *seconds* as a decimal string with three places, rounded down; no float."""
    if seconds <= 0 or ticks <= 0:
        return "0.000"
    thousandths = int(Fraction(ticks) * 1000 / seconds)
    return f"{thousandths // 1000}.{thousandths % 1000:03d}"


# -- the documents --------------------------------------------------------------------------------


def _object(data: bytes, what: str) -> Dict[str, Any]:
    try:
        document = json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, ValueError, RecursionError):
        raise ControlRefused("not-json", f"{what} is not UTF-8 JSON") from None
    if not isinstance(document, dict):
        raise ControlRefused("not-an-object", f"{what} is not a JSON object")
    return document


def _closed(document: Dict[str, Any], keys: frozenset[str], what: str) -> None:
    unknown = sorted(set(document) - keys)
    if unknown:
        raise ControlRefused(
            "unknown-member", f"{what} has a member this format does not: {len(unknown)} unknown"
        )
    missing = sorted(keys - set(document))
    if missing:
        raise ControlRefused("missing-member", f"{what} lacks {', '.join(missing)}")


def _whole(value: object, what: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= _MOST_SEQUENCE:
        raise ControlRefused("bad-number", f"{what} is a whole number from 0 up")
    return value


def _checked_pace(value: object) -> str:
    if not isinstance(value, str) or len(value) > _MOST_PACE_CHARS:
        raise ControlRefused("bad-pace", "the pace is not one the clone reads")
    try:
        parse_pace(value)
    except CloneUsageError:
        raise ControlRefused("bad-pace", "the pace is not one the clone reads") from None
    return value


def parse_request(data: bytes, *, last: int) -> Optional[ControlRequest]:
    """The request *data* holds, or ``None`` when it is *last*, the one already acknowledged.

    Raises :class:`ControlRefused` for anything else that is not request number ``last + 1`` in
    the closed shape.
    """
    document = _object(data, "control.json")
    _closed(document, _REQUEST_KEYS, "control.json")
    if document["format"] != CONTROL_FORMAT:
        raise ControlRefused(
            "wrong-format", f"control.json says another format than {CONTROL_FORMAT}"
        )
    sequence = _whole(document["sequence"], "the sequence number")
    if sequence == last:
        return None
    if sequence != last + 1:
        raise ControlRefused(
            "wrong-sequence", "the sequence number is not the last acknowledged one plus one"
        )
    state, pace, surface = document["state"], document["pace"], document["surface"]
    if state is not None and state not in REQUEST_STATES:
        raise ControlRefused("bad-state", "the state is run, pause, stop or null")
    if surface not in SURFACES:
        raise ControlRefused("bad-surface", "the surface is cli, api, tui or mcp")
    if pace is not None:
        pace = _checked_pace(pace)
    if state is None and pace is None:
        raise ControlRefused("empty-request", "a request asks for a state or a pace")
    return ControlRequest(sequence=sequence, surface=surface, state=state, pace=pace)


def parse_live(data: bytes) -> LiveRecord:
    """The acknowledgement *data* holds; :class:`ControlRefused` when it is not the closed shape."""
    document = _object(data, "live.json")
    _closed(document, _LIVE_KEYS, "live.json")
    if document["format"] != LIVE_FORMAT:
        raise ControlRefused("wrong-format", f"live.json says another format than {LIVE_FORMAT}")
    surface = document["surface"]
    if surface is not None and surface not in SURFACES:
        raise ControlRefused("bad-surface", "the surface is cli, api, tui, mcp or null")
    if document["state"] not in LIVE_STATES:
        raise ControlRefused("bad-state", "the state is running, paused or stopped")
    if not isinstance(document["pace"], str) or not isinstance(document["ticksPerSecond"], str):
        raise ControlRefused("bad-text", "the pace and the rate are text")
    return LiveRecord(
        sequence=_whole(document["sequence"], "the sequence number"),
        surface=surface,
        state=document["state"],
        pace=document["pace"],
        ticks_per_second=document["ticksPerSecond"],
        lag_ms=_whole(document["lagMs"], "the lag"),
    )


# -- the files ------------------------------------------------------------------------------------


def _owner_of(directory: Path) -> int:
    """The user that owns the clone directory: the one whose files the clone may read.

    The one place the owner is looked up, so a test can name another owner without a ``chown``.
    """
    return os.stat(directory).st_uid


def _read_owned(path: Path, owner: int) -> Optional[bytes]:
    """The bytes of the control or live file at *path*, or ``None`` when there is no such file.

    Opened without following a link and without blocking, and judged on the descriptor: a regular
    file, at most :data:`MAX_BYTES`, owned by *owner*, with no group or other permission. Anything
    else is a :class:`ControlRefused`, named.
    """
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        descriptor = os.open(path, flags)
    except FileNotFoundError:
        return None
    except OSError as error:
        if error.errno in (errno.ELOOP, getattr(errno, "EMLINK", -1)):
            raise ControlRefused("link", f"{path.name} is a link") from None
        raise ControlRefused("unreadable", f"{path.name} cannot be opened") from None
    try:
        info = os.fstat(descriptor)
        if not stat.S_ISREG(info.st_mode):
            raise ControlRefused("not-a-regular-file", f"{path.name} is not a regular file")
        if info.st_size > MAX_BYTES:
            raise ControlRefused("too-large", f"{path.name} is above {MAX_BYTES} bytes")
        if info.st_uid != owner:
            raise ControlRefused("other-owner", f"{path.name} is not owned by the clone's owner")
        if info.st_mode & 0o077:
            raise ControlRefused(
                "group-or-other-permission", f"{path.name} grants a group or other permission"
            )
        data = os.read(descriptor, MAX_BYTES + 1)
    finally:
        os.close(descriptor)
    if len(data) > MAX_BYTES:
        raise ControlRefused("too-large", f"{path.name} is above {MAX_BYTES} bytes")
    return data


def _write_owner_only(path: Path, data: bytes) -> None:
    """*data* at *path* through a staged name set to ``0600`` on its descriptor, then ``os.replace``.

    The staged name is hidden and ends in ``.tmp``, which the clone directory's layout admits. A
    link or a pipe at *path* is replaced, never written through.
    """
    flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY | getattr(os, "O_NOFOLLOW", 0)
    staged = path.parent / f".{path.name}-{secrets.token_hex(8)}.tmp"
    descriptor = os.open(staged, flags, 0o600)
    try:
        if hasattr(os, "fchmod"):
            os.fchmod(descriptor, 0o600)
        view = memoryview(data)
        while view:
            view = view[os.write(descriptor, view) :]
        os.fsync(descriptor)
    except BaseException:
        os.close(descriptor)
        staged.unlink(missing_ok=True)
        raise
    os.close(descriptor)
    try:
        os.replace(staged, path)
    except BaseException:
        staged.unlink(missing_ok=True)
        raise


def read_live(clone_dir: Union[str, Path]) -> Optional[LiveRecord]:
    """The writer's last report, or ``None`` when there is none or the file does not hold.

    A reader gets the same judgement the writer gives a request: the clone's owner, owner-only, a
    plain file of at most 4 KiB.
    """
    directory = Path(clone_dir)
    try:
        data = _read_owned(directory / LIVE_NAME, _owner_of(directory))
        return None if data is None else parse_live(data)
    except (ControlRefused, OSError):
        return None


def liveness(clone_dir: Union[str, Path]) -> str:
    """``running``, ``paused`` or ``stopped``, told by the directory's writer lock alone.

    A probe takes the lock without blocking and drops it at once. If a process holds it, the clone
    is running, or paused when ``live.json`` says so; if not, the clone is stopped, whatever
    ``live.json`` says.
    """
    if not writer_lock_held(clone_dir):
        return "stopped"
    held = read_live(clone_dir)
    return "paused" if held is not None and held.state == "paused" else "running"


# -- the writer's side ----------------------------------------------------------------------------


class ControlChannel:
    """The writer's end: reads requests and writes ``live.json``, never fails the run.

    A request that cannot be read is logged by the refusal's name (once until a good read) and the
    run goes on; a ``live.json`` that cannot be written is logged and the run goes on too.
    """

    def __init__(self, directory: Union[str, Path]) -> None:
        self.directory = Path(directory)
        self.owner = _owner_of(self.directory)
        self.surface: Optional[str] = None
        #: How many times the request file was looked at: a test reads it to bound a flood.
        self.polls = 0
        self._reported: Set[str] = set()
        self.sequence = max(self._adopted(CONTROL_NAME), self._adopted(LIVE_NAME))

    def _adopted(self, name: str) -> int:
        """The sequence number a file of an earlier writer holds, if it holds one this writer trusts.

        A request an earlier writer never acted on is not acted on by this one: the writer takes
        the number as its own, so a stale ``stop`` cannot end a clone that has just started.
        """
        try:
            data = _read_owned(self.directory / name, self.owner)
            if data is None:
                return 0
            return _whole(_object(data, name).get("sequence"), "the sequence number")
        except (ControlRefused, OSError):
            return 0

    def poll(self) -> Optional[ControlRequest]:
        """The next request, or ``None``: nothing new, or a file this writer refused."""
        self.polls += 1
        try:
            data = _read_owned(self.directory / CONTROL_NAME, self.owner)
            request = None if data is None else parse_request(data, last=self.sequence)
        except ControlRefused as refusal:
            if refusal.name not in self._reported:
                self._reported.add(refusal.name)
                _LOG.warning("control.json refused (%s): %s", refusal.name, refusal.detail)
            return None
        except OSError:
            return None
        self._reported.clear()
        return request

    def publish(self, *, state: str, pace: str, ticks_per_second: str, lag_ms: int) -> None:
        """Write ``live.json`` at the sequence last acknowledged."""
        record = LiveRecord(
            sequence=self.sequence,
            surface=self.surface,
            state=state,
            pace=pace,
            ticks_per_second=ticks_per_second,
            lag_ms=lag_ms,
        )
        try:
            _write_owner_only(self.directory / LIVE_NAME, record.to_bytes())
        except OSError as error:
            name = errno.errorcode.get(error.errno or 0, "OSError")
            _LOG.warning("live.json is not written (%s)", name)

    def acknowledge(
        self, request: ControlRequest, *, state: str, pace: str, ticks_per_second: str, lag_ms: int
    ) -> None:
        """Take *request* as acted on and say so in ``live.json``."""
        self.sequence = request.sequence
        self.surface = request.surface
        self.publish(state=state, pace=pace, ticks_per_second=ticks_per_second, lag_ms=lag_ms)


def open_channel(directory: Union[str, Path]) -> Optional[ControlChannel]:
    """The writer's channel on *directory*, or ``None`` where there is none to have.

    Windows has no ``fcntl``, so a clone there is not steered, and a directory the writer cannot
    look at leaves the run as it was: a clone is never refused for want of a control file.
    """
    if sys.platform == "win32":  # pragma: no cover - the CI matrix runs Linux and macOS
        return None
    try:
        return ControlChannel(directory)
    except OSError:
        _LOG.warning("the control file is not read: the clone directory cannot be looked at")
        return None


# -- the requesters' side -------------------------------------------------------------------------


def _require_posix() -> None:
    if sys.platform == "win32":  # pragma: no cover - the CI matrix runs Linux and macOS
        raise CloneUsageError(
            "a running clone is steered through a file lock that Windows does not give; stop it "
            "with Ctrl-C there"
        )


def _lock_requesters(directory: Path, clock: WallClock, deadline: float) -> int:
    """Take ``control.lock`` (blocking only until *deadline*); its descriptor, locked."""
    import fcntl

    flags = os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        descriptor = os.open(directory / LOCK_NAME, flags, 0o600)
    except OSError as error:
        name = errno.errorcode.get(error.errno or 0, "OSError")
        raise CloneUsageError(f"control.lock cannot be opened ({name})") from None
    try:
        if not stat.S_ISREG(os.fstat(descriptor).st_mode):
            raise CloneUsageError("control.lock is not a regular file")
        while True:
            try:
                fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
                return descriptor
            except OSError as error:
                if error.errno not in (errno.EWOULDBLOCK, errno.EAGAIN):
                    raise
            if clock.monotonic() >= deadline:
                raise CloneUsageError("another request is being made to this clone; try again")
            clock.sleep(_LOOK_SECONDS)
    except BaseException:
        os.close(descriptor)
        raise


def _pending(directory: Path, owner: int, acknowledged: int) -> bool:
    """Whether ``control.json`` holds a request the writer has not acknowledged yet.

    A file the writer would refuse is not a request: the requester may replace it.
    """
    try:
        data = _read_owned(directory / CONTROL_NAME, owner)
        return data is not None and parse_request(data, last=acknowledged) is not None
    except ControlRefused:
        return False


def _await(
    directory: Path, sequence: int, clock: WallClock, deadline: float
) -> Optional[LiveRecord]:
    """The writer's report once it has acknowledged *sequence*, or ``None`` when the wait ends."""
    while True:
        held = read_live(directory)
        if held is not None and held.sequence >= sequence:
            return held
        if clock.monotonic() >= deadline:
            return None
        clock.sleep(_LOOK_SECONDS)


def request_control(
    clone_dir: Union[str, Path],
    *,
    surface: str,
    state: Optional[str] = None,
    pace: Optional[str] = None,
    wait_seconds: float = DEFAULT_WAIT_SECONDS,
    clock: Optional[WallClock] = None,
    after_write: Optional[Callable[[], None]] = None,
) -> CloneControlResult:
    """Ask the running clone in *clone_dir* for a *state* (``run``, ``pause`` or ``stop``) or a *pace*.

    The one function every surface writes a request with. It checks the clone is running (the
    directory's writer lock is held), takes ``control.lock``, writes only when the last request
    written is the last acknowledged, writes the request through an owner-only staged file, waits
    at most *wait_seconds* for the acknowledgement and releases the lock. A clone that is not
    running, a request given neither a state nor a pace and an earlier request the writer has not
    acknowledged by the end of the wait are usage errors. A request the writer does not
    acknowledge in time is a result with ``acknowledged`` false: it was written, and it stands.

    *after_write* is called once the request is written and before the wait, for a test that has
    to run the writer from the same thread.
    """
    _require_posix()
    if surface not in SURFACES:
        raise CloneUsageError(f"the surface is one of {', '.join(SURFACES)}, not {surface!r}")
    if state is not None and state not in REQUEST_STATES:
        raise CloneUsageError(f"the state to ask for is one of {', '.join(REQUEST_STATES)}")
    if pace is not None:
        parse_pace(pace)
    if state is None and pace is None:
        raise CloneUsageError("a control request asks for a state or a pace")
    directory = Path(clone_dir)
    wall = clock or WallClock()
    deadline = wall.monotonic() + wait_seconds
    if liveness(directory) == "stopped":
        raise CloneUsageError(
            "the clone is not running: no process holds its directory, so nothing would read the request"
        )
    owner = _owner_of(directory)
    descriptor = _lock_requesters(directory, wall, deadline)
    try:
        held = read_live(directory)
        acknowledged = 0 if held is None else held.sequence
        if _pending(directory, owner, acknowledged):
            if _await(directory, acknowledged + 1, wall, deadline) is None:
                raise CloneUsageError(
                    "an earlier request is still waiting for the clone to acknowledge it"
                )
            held = read_live(directory)
            acknowledged = 0 if held is None else held.sequence
        sequence = acknowledged + 1
        request = ControlRequest(sequence=sequence, surface=surface, state=state, pace=pace)
        _write_owner_only(directory / CONTROL_NAME, request.to_bytes())
        if after_write is not None:
            after_write()
        answer = _await(directory, sequence, wall, deadline)
    finally:
        os.close(descriptor)  # closing the descriptor drops the lock
    return CloneControlResult(
        sequence=sequence,
        surface=surface,
        acknowledged=answer is not None,
        state=state,
        pace=pace,
        state_now=None if answer is None else answer.state,
        pace_now=None if answer is None else answer.pace,
    )
