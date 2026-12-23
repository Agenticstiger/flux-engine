# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The control file of a running clone (ADR 0045 section 4).

Pause, resume, a new pace and stop reach a running clone through one file in its directory.
There is no socket. Three files, all outside every leaf, manifest, checkpoint and receipt, so a
pause and a resume give the same bytes as a run without them, and ``replay`` and ``verify`` read
none of them:

``control.json``
    The request: RFC 8785 JSON with a format name, a sequence number, the writer it is for (the
    identity the requester read in ``live.json``), the state asked for (``run``, ``pause`` or
    ``stop``) or ``null`` to keep it, a pace or ``null`` to keep it, and the surface that asked
    (``cli``, ``api``, ``tui`` or ``mcp``).
``control.lock``
    The requesters' lock. A requester holds it from before it writes until the writer has
    acknowledged its request or a bounded wait ends, so no request overwrites one the writer has
    not seen.
``live.json``
    The writer's acknowledgement: the sequence number it last acted on and the surface that asked,
    the state, pace, ticks per second and lag the writer last reported, and the writer's own
    identity (16 hex characters drawn at each start) and process id. The writer publishes it as soon
    as it holds the directory, before its first tick. A request for another identity is
    acknowledged as ignored and changes nothing, so a request read before a restart never acts on
    the clone that started after it.

**One requester function.** :func:`request_control` is the only way a surface writes
``control.json``. It writes only when the last request written is the last one acknowledged.

**The writer reads strictly.** :class:`ControlChannel` opens the file without following a link,
checks that it is a regular file of at most 4 KiB with one name, owned by the user running the
clone, with no group or other permission, and parses it by name: an unknown member,
a sequence number other than the last one plus one and a pace that does not parse are each
refused. A refused file is logged by its refusal's name and the writer runs on. A file that is
replaced between its open and its check is opened again, five times at most, and judged anew.

**Whose directory.** The trusted owner is the user running the process (``os.geteuid()``), never
whoever owns the directory: a directory owned by another user, or one that grants a group or other
write permission, is refused by a requester, by the writer's channel and by a resume, with a usage
error (:func:`require_private_directory`). A clone directory is made ``0700``.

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
import re
import secrets
import stat
import sys
import time
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path
from typing import Any, Callable, Dict, Optional, Set, Tuple, Union

from flux_engine.api.clone import CloneControlResult
from flux_engine.clone.directory import CONTROL_FILES, writer_lock_held
from flux_engine.clone.run import (
    POLL_SECONDS,
    CloneError,
    CloneUsageError,
    WallClock,
    parse_pace,
)
from flux_engine.core.canonical import canonical_bytes

__all__ = [
    "CONTROL_FORMAT",
    "LIVE_FORMAT",
    "LIVE_STALE_SECONDS",
    "LIVE_STATES",
    "MAX_BYTES",
    "MAX_WAIT_SECONDS",
    "POLL_SECONDS",
    "REQUEST_STATES",
    "SURFACES",
    "ControlChannel",
    "ControlRefused",
    "ControlRequest",
    "IGNORED_FOR_OTHER_WRITER",
    "LiveRecord",
    "liveness",
    "observed_liveness",
    "open_channel",
    "parse_live",
    "parse_request",
    "check_wait",
    "rate_text",
    "read_live",
    "request_control",
    "require_private_directory",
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
#: The longest wait a surface may ask for: a request is acknowledged within a poll, not minutes.
MAX_WAIT_SECONDS = 600.0
#: How often a requester looks at ``live.json`` while it waits.
_LOOK_SECONDS = 0.02
#: The most characters of a pace a request may carry.
_MOST_PACE_CHARS = 40
#: The largest sequence number: the top of the integers RFC 8785 writes exactly.
_MOST_SEQUENCE = 2**53 - 1

#: How many times a file that is replaced while it is being read is opened before it is refused.
_MOST_OPENS = 5
#: The name of the refusal of a file that lost its name between its open and its check.
_REPLACED = "replaced"

_LOG = logging.getLogger(__name__)

#: What ``live.json`` says of a request that was written for another writer.
IGNORED_FOR_OTHER_WRITER = "for another writer"

_REQUEST_KEYS = frozenset({"format", "pace", "sequence", "state", "surface", "writer"})
_LIVE_KEYS = frozenset(
    {
        "format",
        "ignored",
        "lagMs",
        "pace",
        "pid",
        "sequence",
        "state",
        "surface",
        "ticksPerSecond",
        "writer",
    }
)
_WRITER = re.compile(r"[0-9a-f]{16}\Z")
_RATE = re.compile(r"[0-9]{1,15}\.[0-9]{3}\Z")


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
    writer: str
    state: Optional[str] = None
    pace: Optional[str] = None

    def to_bytes(self) -> bytes:
        document: Dict[str, Any] = {
            "format": CONTROL_FORMAT,
            "pace": self.pace,
            "sequence": self.sequence,
            "state": self.state,
            "surface": self.surface,
            "writer": self.writer,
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
    writer: str
    pid: int
    ignored: Optional[str] = None

    def to_bytes(self) -> bytes:
        document: Dict[str, Any] = {
            "format": LIVE_FORMAT,
            "ignored": self.ignored,
            "lagMs": self.lag_ms,
            "pace": self.pace,
            "pid": self.pid,
            "sequence": self.sequence,
            "state": self.state,
            "surface": self.surface,
            "ticksPerSecond": self.ticks_per_second,
            "writer": self.writer,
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
    writer = document["writer"]
    if not isinstance(writer, str) or not _WRITER.match(writer):
        raise ControlRefused("bad-writer", "the writer is 16 lower-case hex characters")
    if state is not None and state not in REQUEST_STATES:
        raise ControlRefused("bad-state", "the state is run, pause, stop or null")
    if surface not in SURFACES:
        raise ControlRefused("bad-surface", "the surface is cli, api, tui or mcp")
    if pace is not None:
        pace = _checked_pace(pace)
    if state is None and pace is None:
        raise ControlRefused("empty-request", "a request asks for a state or a pace")
    return ControlRequest(sequence=sequence, surface=surface, writer=writer, state=state, pace=pace)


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
    pace = _checked_pace(document["pace"])
    rate = document["ticksPerSecond"]
    if not isinstance(rate, str) or not _RATE.match(rate):
        raise ControlRefused("bad-rate", "the rate is a decimal with three places")
    writer = document["writer"]
    if not isinstance(writer, str) or not _WRITER.match(writer):
        raise ControlRefused("bad-writer", "the writer is 16 lower-case hex characters")
    ignored = document["ignored"]
    if ignored is not None and ignored != IGNORED_FOR_OTHER_WRITER:
        raise ControlRefused("bad-ignored", "the ignored note is not one this format has")
    return LiveRecord(
        sequence=_whole(document["sequence"], "the sequence number"),
        surface=surface,
        state=document["state"],
        pace=pace,
        ticks_per_second=rate,
        lag_ms=_whole(document["lagMs"], "the lag"),
        writer=writer,
        pid=_whole(document["pid"], "the process id"),
        ignored=ignored,
    )


# -- the files ------------------------------------------------------------------------------------


def _user() -> int:
    """The user running this process: the only one whose files a clone reads.

    Windows has no user ids (every file reads as user 0), so it is 0 there.
    """
    return os.geteuid() if hasattr(os, "geteuid") else 0


def require_private_directory(clone_dir: Union[str, Path]) -> None:
    """Refuse (a usage error) a clone directory this process cannot trust to steer a clone in.

    The directory must be a real directory owned by the user running the process, and must grant
    no group or other write permission. The owner is the process's own user (``os.geteuid()``),
    never the directory's: a directory another user made and owns is not one to steer a clone in.
    Checked on POSIX; where there is no ``geteuid`` (Windows) nothing is steered and nothing is
    checked.
    """
    if not hasattr(os, "geteuid"):  # pragma: no cover - the CI matrix runs Linux and macOS
        return
    try:
        info = os.lstat(clone_dir)
    except OSError as error:
        name = errno.errorcode.get(error.errno or 0, "OSError")
        raise CloneUsageError(f"the clone directory cannot be looked at ({name})") from None
    if not stat.S_ISDIR(info.st_mode):
        raise CloneUsageError("the clone directory is not a directory of its own: it is a link")
    if info.st_uid != _user():
        raise CloneUsageError(
            "the clone directory is not owned by you: a clone is steered only in a directory "
            "the user running it owns"
        )
    if info.st_mode & 0o022:
        raise CloneUsageError(
            "the clone directory grants group or other write permission; "
            "remove it (chmod go-w) before steering the clone"
        )


def _read_owned(path: Path, owner: int) -> Optional[bytes]:
    """The bytes of the control or live file at *path*, or ``None`` when there is no such file.

    Both files are replaced by a rename, so a file can lose its name between its open and its check.
    It is then opened again by name and judged from the start, :data:`_MOST_OPENS` times at most
    and without a wait. Every other refusal of :func:`_read_once` stands at once.
    """
    for _ in range(_MOST_OPENS - 1):
        try:
            return _read_once(path, owner)
        except ControlRefused as refusal:
            if refusal.name != _REPLACED:
                raise
    return _read_once(path, owner)


def _read_once(path: Path, owner: int) -> Optional[bytes]:
    """One open of the file at *path*: its bytes, or ``None`` when there is no such file.

    Opened without following a link and without blocking, and judged on the descriptor: a regular
    file with one name, at most :data:`MAX_BYTES`, owned by *owner*, with no group or other
    permission. Anything else is a :class:`ControlRefused`, named.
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
        if info.st_nlink == 0:
            raise ControlRefused(_REPLACED, f"{path.name} was replaced each time it was opened")
        if info.st_nlink != 1:
            raise ControlRefused(
                "more-than-one-name", f"{path.name} has more than one name (a hard link)"
            )
        if info.st_size > MAX_BYTES:
            raise ControlRefused("too-large", f"{path.name} is above {MAX_BYTES} bytes")
        if info.st_uid != owner:
            raise ControlRefused("other-owner", f"{path.name} is not owned by you")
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

    A reader gets the same judgement the writer gives a request: the running user's, owner-only, a
    plain file of at most 4 KiB with one name.
    """
    directory = Path(clone_dir)
    try:
        data = _read_owned(directory / LIVE_NAME, _user())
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


#: What a read surface says when the writer lock is not probed.
NOT_PROBED = (
    "the writer lock is not probed on this platform, so the state is the one the writer last "
    "reported (live.json)"
)


#: How long, in seconds, a ``live.json`` may stay as it is before a reader that cannot probe the
#: lock takes its writer for gone. A writer refreshes it every second it lives (ADR 0045 section 4).
LIVE_STALE_SECONDS = 10.0


def _pid_running(pid: int) -> bool:
    """Whether a process with the id *pid* is running; a process this user may not look at counts."""
    if pid <= 0:
        return False
    if os.name == "nt":  # pragma: no cover - the CI matrix runs Linux and macOS
        import ctypes

        kernel = ctypes.windll.kernel32  # type: ignore[attr-defined]
        handle = kernel.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            return bool(kernel.GetLastError() == 5)  # ERROR_ACCESS_DENIED: there, not ours
        try:
            code = ctypes.c_ulong()
            return bool(kernel.GetExitCodeProcess(handle, ctypes.byref(code)) and code.value == 259)
        finally:
            kernel.CloseHandle(handle)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except OSError:
        return True
    return True


def _writer_seems_alive(clone_dir: Union[str, Path], held: LiveRecord) -> bool:
    """Whether the writer of *held* may still be running: its process is, and it refreshed lately."""
    if not _pid_running(held.pid):
        return False
    try:
        age = time.time() - os.stat(Path(clone_dir) / LIVE_NAME).st_mtime
    except OSError:
        return False
    return age <= LIVE_STALE_SECONDS


def observed_liveness(clone_dir: Union[str, Path]) -> Tuple[str, Optional[str]]:
    """The state a surface that only reads reports, and a note when it was not told by the lock.

    :func:`liveness` asks for the writer lock, and on Windows the lock is a file the probe
    creates (``.lock``). A read tool never creates a file in a clone directory, so there the state
    is told from ``live.json`` alone: ``running`` or ``paused`` as the writer last said while its
    process is running and the file was refreshed within :data:`LIVE_STALE_SECONDS`, and
    ``stopped`` when it reported nothing, said it stopped, or left a file whose process is gone or
    that stopped being refreshed. The note says the probe was not run. Elsewhere the lock is taken
    on the directory itself and the note is ``None``.
    """
    if sys.platform != "win32":
        return liveness(clone_dir), None
    held = read_live(clone_dir)
    running = (
        held is not None
        and held.state in ("running", "paused")
        and _writer_seems_alive(clone_dir, held)
    )
    return (held.state if running and held is not None else "stopped"), NOT_PROBED


# -- the writer's side ----------------------------------------------------------------------------


class ControlChannel:
    """The writer's end: reads requests and writes ``live.json``, never fails the run.

    A request that cannot be read is logged by the refusal's name (once until a good read) and the
    run goes on; a ``live.json`` that cannot be written is logged and the run goes on too.
    """

    def __init__(self, directory: Union[str, Path]) -> None:
        self.directory = Path(directory)
        require_private_directory(self.directory)
        #: This writer start's identity, told to every requester through ``live.json``.
        self.writer = secrets.token_hex(8)
        self.pid = os.getpid()
        self.surface: Optional[str] = None
        #: The note of the last acknowledgement, kept in ``live.json`` until the next one.
        self.ignored: Optional[str] = None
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
            data = _read_owned(self.directory / name, _user())
            if data is None:
                return 0
            return _whole(_object(data, name).get("sequence"), "the sequence number")
        except (ControlRefused, OSError):
            return 0

    def poll(self) -> Optional[ControlRequest]:
        """The next request, or ``None``: nothing new, or a file this writer refused."""
        self.polls += 1
        try:
            data = _read_owned(self.directory / CONTROL_NAME, _user())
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

    def publish(
        self,
        *,
        state: str,
        pace: str,
        ticks_per_second: str,
        lag_ms: int,
    ) -> None:
        """Write ``live.json`` at the sequence last acknowledged, under this writer's identity."""
        record = LiveRecord(
            sequence=self.sequence,
            surface=self.surface,
            state=state,
            pace=pace,
            ticks_per_second=ticks_per_second,
            lag_ms=lag_ms,
            writer=self.writer,
            pid=self.pid,
            ignored=self.ignored,
        )
        try:
            _write_owner_only(self.directory / LIVE_NAME, record.to_bytes())
        except OSError as error:
            name = errno.errorcode.get(error.errno or 0, "OSError")
            _LOG.warning("live.json is not written (%s)", name)

    def acknowledge(
        self,
        request: ControlRequest,
        *,
        state: str,
        pace: str,
        ticks_per_second: str,
        lag_ms: int,
        ignored: Optional[str] = None,
    ) -> None:
        """Take *request* as read and say so in ``live.json``; *ignored* says it was not acted on."""
        self.sequence = request.sequence
        self.surface = request.surface
        self.ignored = ignored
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


def check_wait(wait: object) -> float:
    """*wait* as seconds: a finite number above 0 and at most :data:`MAX_WAIT_SECONDS`, or a usage error.

    Every surface checks its ``--wait`` here, so a wait that is not a number, is not finite, is not
    above 0 or is longer than ten minutes is refused the same way on each.
    """
    ok = isinstance(wait, (int, float)) and not isinstance(wait, bool)
    if ok and 0 < float(wait) <= MAX_WAIT_SECONDS:  # type: ignore[arg-type]
        return float(wait)  # type: ignore[arg-type]
    raise CloneUsageError(
        f"the wait is a number of seconds above 0 and at most {MAX_WAIT_SECONDS:g}, "
        f"not {wait!r}"
        if ok
        else f"the wait is a number of seconds above 0 and at most {MAX_WAIT_SECONDS:g}"
    )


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


def _writer_report(directory: Path, clock: WallClock, deadline: float) -> Optional[LiveRecord]:
    """The writer's report once ``live.json`` holds one, or ``None`` when the wait ends first."""
    while True:
        held = read_live(directory)
        if held is not None:
            return held
        if clock.monotonic() >= deadline:
            return None
        clock.sleep(_LOOK_SECONDS)


def _await_sequence(
    directory: Path, sequence: int, clock: WallClock, deadline: float
) -> Optional[LiveRecord]:
    """The writer's report once it has reached *sequence*, whoever asked, or ``None`` at the end."""
    while True:
        held = read_live(directory)
        if held is not None and held.sequence >= sequence:
            return held
        if clock.monotonic() >= deadline:
            return None
        clock.sleep(_LOOK_SECONDS)


_RESTARTED = (
    "the clone restarted before it took the request: it was written for a process that is "
    "gone; ask again"
)


def _await(
    directory: Path, request: ControlRequest, clock: WallClock, deadline: float
) -> Optional[LiveRecord]:
    """The writer's acknowledgement of *request*, or ``None`` when the wait ends.

    An acknowledgement is the report of the writer the request names, at a sequence number of at
    least the request's, for the request's own surface. A report of another writer at that
    sequence is a clone that restarted: it read the request and ignored it.
    """
    while True:
        held = read_live(directory)
        if held is not None and held.sequence >= request.sequence:
            if held.writer != request.writer:
                raise CloneError(_RESTARTED)
            if held.surface == request.surface:
                return held
        if clock.monotonic() >= deadline:
            _refuse_a_restart(directory, request)
            return None
        clock.sleep(_LOOK_SECONDS)


def _refuse_a_restart(directory: Path, request: ControlRequest) -> None:
    """At the end of the wait: a writer other than the one the request names is a restart.

    A new writer publishes its own identity at the sequence it adopted, before it reads any
    request, so a request written in that moment is never acknowledged and the sequence check
    alone cannot tell.
    """
    held = read_live(directory)
    if held is not None and held.writer != request.writer:
        raise CloneError(_RESTARTED)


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

    The one function every surface writes a request with. It checks the clone directory is the
    running user's, checks the clone is running (the directory's writer lock is held), takes
    ``control.lock``, reads the writer's identity in ``live.json``, writes only when the last
    request written is the last acknowledged, writes the request for that writer through an
    owner-only staged file, waits at most *wait_seconds* for the writer's acknowledgement and
    releases the lock. A clone that is not running, one whose writer has not yet said who it is, a
    request given neither a state nor a pace and an earlier request the writer has not
    acknowledged by the end of the wait are usage errors. A request the writer does not
    acknowledge in time is a result with ``acknowledged`` false: it was written, and it stands. A
    writer that restarted before it took the request is a refusal (exit code 1).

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
    require_private_directory(directory)
    wall = clock or WallClock()
    deadline = wall.monotonic() + wait_seconds
    if liveness(directory) == "stopped":
        raise CloneUsageError(
            "the clone is not running: no process holds its directory, so nothing would read the request"
        )
    owner = _user()
    descriptor = _lock_requesters(directory, wall, deadline)
    try:
        held = _writer_report(directory, wall, deadline)
        if held is None:
            raise CloneUsageError("the clone is starting; try again")
        if _pending(directory, owner, held.sequence):
            if _await_sequence(directory, held.sequence + 1, wall, deadline) is None:
                raise CloneUsageError(
                    "an earlier request is still waiting for the clone to acknowledge it"
                )
            held = _writer_report(directory, wall, deadline)
            if held is None:  # pragma: no cover - the file was there a moment ago
                raise CloneUsageError("the clone is starting; try again")
        request = ControlRequest(
            sequence=held.sequence + 1,
            surface=surface,
            writer=held.writer,
            state=state,
            pace=pace,
        )
        _write_owner_only(directory / CONTROL_NAME, request.to_bytes())
        if after_write is not None:
            after_write()
        answer = _await(directory, request, wall, deadline)
    finally:
        os.close(descriptor)  # closing the descriptor drops the lock
    return CloneControlResult(
        sequence=request.sequence,
        surface=surface,
        acknowledged=answer is not None,
        state=state,
        pace=pace,
        state_now=None if answer is None else answer.state,
        pace_now=None if answer is None else answer.pace,
    )
