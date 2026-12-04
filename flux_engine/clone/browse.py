# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""Finding clones under a directory and looking at their last rows (ADR 0045 section 6).

:func:`find_clones` walks a project root for directories that look like clone directories and
:func:`list_clones` reads each one once; every surface that lists clones (the MCP server, the
terminal view) goes through them, and through :func:`read_clone` for one clone. :func:`peek_clone`
returns a bounded look at the rows of a clone's last committed ticks. All of them read lock-free and
write nothing, never move a cursor and follow no link. The MCP server reaches them through the stage
functions :func:`~flux_engine.clone.stages.list_stage` and :func:`~flux_engine.clone.stages.peek_stage`,
which wrap these.

A listing is bounded in the work it does: a cheap check before any open (:func:`looks_like_clone`),
one full open per clone, a count of the entries read, and a time budget. When a bound kept anything
unread the listing says so, with the reason.
"""

from __future__ import annotations

import itertools
import json
import os
import stat
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple, Union

from flux_engine.clone._capped import TooLarge, read_capped
from flux_engine.clone.directory import CloneDirectory
from flux_engine.clone.run import CloneError, CloneUsageError
from flux_engine.core.errors import FluxError

__all__ = [
    "CLONE_JSON_LIMIT",
    "LIST_MAX_CLONES",
    "LIST_MAX_DEPTH",
    "LIST_MAX_ENTRIES",
    "LIST_SECONDS",
    "PEEK_MAX_BYTES",
    "PEEK_MAX_ROWS",
    "PEEK_MAX_STREAMS",
    "PEEK_MAX_TICKS",
    "Found",
    "Listed",
    "Listing",
    "find_clones",
    "list_clones",
    "looks_like_clone",
    "peek_clone",
    "read_clone",
]

#: The most ticks a peek looks back over.
PEEK_MAX_TICKS = 5
#: The most rows a peek returns for one stream and tick.
PEEK_MAX_ROWS = 50
#: The most streams a peek looks at.
PEEK_MAX_STREAMS = 20
#: The most bytes of JSON a peek returns in all: its rows, and the frame around each entry.
PEEK_MAX_BYTES = 64 * 1024
#: The largest stream file of one tick a peek reads; a larger one is reported, not read.
_PEEK_FILE_LIMIT = 1024 * 1024
#: How many directory levels below the root a clone is looked for (``.flux/clones/<name>`` is 3).
LIST_MAX_DEPTH = 4
#: How many directory entries, files included, a listing looks at before it stops and says so.
LIST_MAX_ENTRIES = 5000
#: How many clones a listing returns before it stops and says so.
LIST_MAX_CLONES = 50
#: How long a listing works, in seconds, before it stops and says so.
LIST_SECONDS = 2.0
#: The most bytes of ``clone.json`` read to take a directory for a clone, before any open.
CLONE_JSON_LIMIT = 64 * 1024
#: Directories that hold other things than clones, never entered.
_SKIPPED = frozenset({".git", ".hg", ".svn", "node_modules", "__pycache__", ".venv", "venv"})
#: What a clone that cannot be read just now raises: it is left out of a listing.
_UNREADABLE = (FluxError, CloneError, OSError, ValueError)


@dataclass(frozen=True)
class Found:
    """The directories under a root that look like clones, as paths relative to it.

    *truncated* is true whenever a bound hid anything, and *reasons* says which.
    """

    clones: Tuple[Path, ...]
    truncated: bool
    reasons: Tuple[str, ...] = ()


@dataclass(frozen=True)
class Listed:
    """A clone of a listing: its path relative to the root and the one reading taken of it."""

    path: Path
    reading: Any


@dataclass(frozen=True)
class Listing:
    """The clones under a root, each read once, and whether a bound cut the listing short."""

    clones: Tuple[Listed, ...]
    truncated: bool
    reasons: Tuple[str, ...] = ()


def _is_regular(path: Path) -> bool:
    try:
        return stat.S_ISREG(os.lstat(path).st_mode)
    except OSError:
        return False


def looks_like_clone(path: Union[str, Path]) -> bool:
    """A cheap check before any open: a regular ``clone.json`` that holds a JSON object, and a regular ``source.json``.

    ``clone.json`` is read no-follow and at most :data:`CLONE_JSON_LIMIT` bytes of it; a larger
    one is not a clone's. Nothing is audited and no lock is touched, so it costs two stats and one
    small read, whatever else the directory holds.
    """
    base = Path(path)
    if not (_is_regular(base / "clone.json") and _is_regular(base / "source.json")):
        return False
    try:
        document = json.loads(read_capped(base / "clone.json", CLONE_JSON_LIMIT).decode("utf-8"))
    except (OSError, ValueError, FluxError):
        return False
    return isinstance(document, dict)


def read_clone(clone_dir: Union[str, Path]) -> Any:
    """One reading of the clone in *clone_dir* (:func:`~flux_engine.clone.stages.reading_of`), after the cheap check.

    The one bounded open every surface that lists clones reads one with: a directory that is not
    plausibly a clone is refused before it is opened, and an open is one full open.
    """
    from flux_engine.clone import stages

    if not looks_like_clone(clone_dir):
        raise CloneError("the directory is not a clone directory")
    return stages.reading_of(clone_dir)


class _Budget:
    """What a walk may still spend: entries, and time on an injectable clock."""

    def __init__(self, max_entries: int, seconds: float, clock: Callable[[], float]) -> None:
        self.entries = max_entries
        self.limit = max_entries
        self.seconds = seconds
        self.clock = clock
        self.deadline = clock() + seconds
        self.reasons: List[str] = []

    def note(self, reason: str) -> None:
        if reason not in self.reasons:
            self.reasons.append(reason)

    def out_of_time(self) -> bool:
        if self.clock() >= self.deadline:
            self.note(f"the time budget ({self.seconds:g} s) ran out")
            return True
        return False

    def take(self, entries: "os.PathLike[str] | str") -> Tuple[List["os.DirEntry[str]"], bool]:
        """Up to the entries still allowed of the directory *entries*, and whether any was left out.

        The directory is read through its iterator and stopped at the cap, so a directory of
        millions of names costs the cap, not its size.
        """
        try:
            with os.scandir(entries) as scanned:
                taken = list(itertools.islice(scanned, max(0, self.entries) + 1))
        except OSError:
            return [], False
        cut = len(taken) > self.entries
        if cut:
            taken = taken[: max(0, self.entries)]
            self.note(f"the entry limit ({self.limit}) was reached")
        self.entries -= len(taken)
        return taken, cut


def _is_directory(entry: "os.DirEntry[str]") -> bool:
    try:
        return entry.is_dir(follow_symlinks=False) and entry.name not in _SKIPPED
    except OSError:
        return False


def _hides_directory(path: Path, budget: _Budget) -> bool:
    """Whether the directory *path* holds a directory that the depth limit keeps unread."""
    taken, _ = budget.take(path)
    return any(_is_directory(entry) for entry in taken)


def find_clones(
    root: Union[str, Path],
    *,
    max_depth: int = LIST_MAX_DEPTH,
    max_entries: int = LIST_MAX_ENTRIES,
    max_clones: int = LIST_MAX_CLONES,
    seconds: float = LIST_SECONDS,
    clock: Callable[[], float] = time.monotonic,
    include_root: bool = False,
) -> Found:
    """The directories under *root* that look like clones (:func:`looks_like_clone`), by name order.

    No link is followed and a clone directory is not entered. The walk is bounded in what it
    does, not only in what it returns: at most *max_depth* levels below *root*, *max_entries*
    directory entries in all (counted as they are read, so a directory is stopped at the cap
    rather than read whole), *max_clones* clones and *seconds* seconds on *clock*. When any of them,
    or the depth limit, kept something unread, the result is ``truncated`` and says which in
    ``reasons``. With *include_root*, the root itself counts when it is a clone.
    """
    base = Path(root)
    if include_root and looks_like_clone(base):
        return Found(clones=(Path("."),), truncated=False)
    budget = _Budget(max_entries, seconds, clock)
    found: List[Path] = []
    if max_depth < 1:
        return Found(clones=(), truncated=False)
    pending: List[Tuple[Path, int]] = [(base, 0)]
    stopped = False
    while pending and not stopped:
        current, depth = pending.pop()
        if budget.out_of_time():
            break
        children, _ = budget.take(current)
        children.sort(key=lambda entry: entry.name)
        subdirectories: List[Tuple[Path, int]] = []
        for entry in children:
            if budget.out_of_time():
                stopped = True
                break
            if not _is_directory(entry):
                continue
            path = Path(entry.path)
            if looks_like_clone(path):
                if len(found) >= max_clones:
                    budget.note(f"the clone limit ({max_clones}) was reached")
                    stopped = True
                    break
                found.append(path.relative_to(base))
            elif depth + 1 < max_depth:
                subdirectories.append((path, depth + 1))
            elif _hides_directory(path, budget):
                budget.note(f"the depth limit ({max_depth}) kept the directories below it unread")
        pending.extend(reversed(subdirectories))
        if pending and budget.entries <= 0:
            budget.note(f"the entry limit ({max_entries}) was reached")
            break
    found.sort()
    return Found(clones=tuple(found), truncated=bool(budget.reasons), reasons=tuple(budget.reasons))


def list_clones(
    root: Union[str, Path],
    *,
    max_depth: int = LIST_MAX_DEPTH,
    max_entries: int = LIST_MAX_ENTRIES,
    max_clones: int = LIST_MAX_CLONES,
    seconds: float = LIST_SECONDS,
    clock: Callable[[], float] = time.monotonic,
    include_root: bool = False,
) -> Listing:
    """The clones under *root*, each read once (:func:`read_clone`): what every surface lists.

    It is :func:`find_clones` and one full open per clone it found, inside the same time budget.
    A clone that looks like one and cannot be read just now is left out, and a clone the budget
    left no time to read is too, with the reason in ``reasons``.
    """
    start = clock()
    found = find_clones(
        root,
        max_depth=max_depth,
        max_entries=max_entries,
        max_clones=max_clones,
        seconds=seconds,
        clock=clock,
        include_root=include_root,
    )
    reasons = list(found.reasons)
    listed: List[Listed] = []
    for relative in found.clones:
        if clock() - start >= seconds:
            reason = f"the time budget ({seconds:g} s) ran out"
            if reason not in reasons:
                reasons.append(reason)
            break
        where = Path(root) / relative
        try:
            listed.append(Listed(path=relative, reading=read_clone(where)))
        except _UNREADABLE:
            continue
    return Listing(clones=tuple(listed), truncated=bool(reasons), reasons=tuple(reasons))


def _check_bound(name: str, value: int, most: int) -> None:
    if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= most:
        raise CloneUsageError(f"{name} is a whole number from 1 to {most}")


def _size(value: Any) -> int:
    """The bytes *value* takes as compact JSON with every character past ASCII escaped.

    The unit of a peek's byte budget: what the document costs on the wire, never more.
    """
    return len(json.dumps(value, separators=(",", ":"), ensure_ascii=True).encode("ascii"))


def _columns_of(directory: CloneDirectory, streams: List[str]) -> Dict[str, List[str]]:
    """The columns of each of *streams*, in order, from the run the clone was made from.

    It is the source ``clone up --to`` names a row's values with
    (:func:`~flux_engine.clone.targets.stream_columns`, the run's seam attestation). The state
    directory is the one the clone's ``source.json`` names, so each attestation is read as a file a
    clone points to is: no link, and no more than a cap.
    """
    from flux_engine.clone.targets import stream_columns

    source = directory.read_source()
    state, run_id = source.get("stateDir"), source.get("runId")
    if not isinstance(state, str) or not isinstance(run_id, str):
        raise CloneError("the clone does not name its run, so its columns cannot be named")
    named: Dict[str, List[str]] = {}
    for name in streams:
        try:
            named[name] = stream_columns(state, run_id, name)
        except TooLarge:
            raise CloneError("the run's record of a stream is too large to read") from None
        except (OSError, ValueError, KeyError, TypeError, FluxError):
            raise CloneError(
                "the run the clone was made from is not there, so its columns cannot be named"
            ) from None
    return named


def peek_clone(
    clone_dir: Union[str, Path],
    *,
    ticks: int = 1,
    rows: int = 5,
    stream: Optional[str] = None,
    max_bytes: int = PEEK_MAX_BYTES,
) -> Dict[str, Any]:
    """The first *rows* rows of each stream of the last *ticks* committed ticks of a clone.

    A row is a mapping of column to value, the columns in the stream's order, as ``clone try``
    gives a row; ``columns`` holds each stream's columns. The look is bounded: at most
    :data:`PEEK_MAX_TICKS` ticks, :data:`PEEK_MAX_ROWS` rows per stream and tick,
    :data:`PEEK_MAX_STREAMS` streams, and *max_bytes* (:data:`PEEK_MAX_BYTES` at most) bytes of JSON
    in all, the frame of each entry and the columns included. The budget is spent on the newest
    tick first and the ticks are returned oldest to newest. A stream file of a tick above 1 MiB is
    reported ``tooLarge`` and not read. ``truncated`` is true whenever any bound kept something
    back, and ``reasons`` says which. The clone is opened as a reader: no lock is taken and nothing
    is written.
    """
    _check_bound("ticks", ticks, PEEK_MAX_TICKS)
    _check_bound("rows", rows, PEEK_MAX_ROWS)
    _check_bound("max_bytes", max_bytes, PEEK_MAX_BYTES)
    with CloneDirectory.open(clone_dir) as directory:
        names: List[str] = sorted(directory.manifest["streams"])
        if stream is not None and stream not in names:
            raise CloneUsageError(f"the clone has no stream {stream!r}; its streams are {names}")
        asked = names if stream is None else [stream]
        reasons: List[str] = []

        def cut(reason: str) -> None:
            if reason not in reasons:
                reasons.append(reason)

        wanted = asked[:PEEK_MAX_STREAMS]
        if len(asked) > len(wanted):
            cut(f"only the first {PEEK_MAX_STREAMS} streams are looked at")
        columns = _columns_of(directory, wanted)
        used = 0
        peeked: List[str] = []
        for name in wanted:
            held = _size({name: columns[name]}) + 1
            if used + held > max_bytes:
                cut(f"the byte limit ({max_bytes}) was reached")
                break
            used += held
            peeked.append(name)
        committed = directory.committed_tick()
        first = max(1, committed - ticks + 1)
        entries: List[Dict[str, Any]] = []
        spent = False
        for tick in range(committed, first - 1, -1):
            if spent:
                break
            segment = directory.segment_manifest(tick)
            for name in peeked:
                entry: Dict[str, Any] = {
                    "tick": tick,
                    "stream": name,
                    "rowCount": segment["streams"][name].rows,
                    "rows": [],
                    "tooLarge": False,
                }
                frame = _size(entry) + 1
                if used + frame > max_bytes:
                    cut(f"the byte limit ({max_bytes}) was reached")
                    spent = True
                    break
                used += frame
                entries.append(entry)
                if entry["rowCount"] == 0:
                    continue
                used, spent = _fill(directory, entry, columns[name], rows, used, max_bytes, cut)
                if spent:
                    break
        order = {name: index for index, name in enumerate(peeked)}
        entries.sort(key=lambda item: (item["tick"], order[item["stream"]]))
        return {
            "cloneId": directory.clone_id,
            "tick": committed,
            "head": directory.head(),
            "streams": peeked,
            "streamCount": len(names),
            "columns": {name: columns[name] for name in peeked},
            "peek": entries,
            "truncated": bool(reasons),
            "reasons": reasons,
            "bounds": {
                "ticks": ticks,
                "rows": rows,
                "bytes": max_bytes,
                "streams": PEEK_MAX_STREAMS,
            },
        }


def _fill(
    directory: CloneDirectory,
    entry: Dict[str, Any],
    names: List[str],
    rows: int,
    used: int,
    max_bytes: int,
    cut: Callable[[str], None],
) -> Tuple[int, bool]:
    """Read the first *rows* rows of *entry*'s stream file as named rows; the bytes used and whether the budget is spent."""
    data = directory.read_stream_tick(entry["stream"], entry["tick"], limit=_PEEK_FILE_LIMIT)
    if data is None:
        entry["tooLarge"] = True
        return used, False
    for line in data.split(b"\n"):
        if not line:
            continue
        if len(entry["rows"]) >= rows:
            cut(f"only the first {rows} rows of a stream and tick are returned")
            break
        # A named row is never smaller than the stored row, so a line that cannot fit is not parsed.
        if used + len(line) + 1 > max_bytes:
            cut(f"the byte limit ({max_bytes}) was reached")
            return used, True
        try:
            values = json.loads(line)
            named = dict(zip(names, values, strict=True))
        except (ValueError, TypeError) as error:
            raise CloneError(
                "a stream file of the clone does not match the run's columns"
            ) from error
        held = _size(named) + 1
        if used + held > max_bytes:
            cut(f"the byte limit ({max_bytes}) was reached")
            return used, True
        used += held
        entry["rows"].append(named)
    return used, False
