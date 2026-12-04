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


def _in_state_directory(name: str, children: List["os.DirEntry[str]"]) -> List["os.DirEntry[str]"]:
    """*children* of the directory *name*, narrowed to ``clones`` when it is a state directory.

    A state directory is where ``clone up`` keeps what it makes: one named ``.flux``, or one that
    holds both a ``runs`` and a ``clones`` directory. Its runs are run files and nothing in them is
    a clone, so they are not walked and cannot use up the entry cap. A project directory that
    happens to hold a ``runs`` directory of its own is walked as any other.
    """
    names = {entry.name for entry in children if _is_directory(entry)}
    if "runs" in names and (name == ".flux" or "clones" in names):
        return [entry for entry in children if entry.name == "clones"]
    return children


@dataclass(frozen=True)
class Bounds:
    """What a walk may spend: the limits :func:`find_clones` takes as keywords."""

    max_depth: int = LIST_MAX_DEPTH
    max_entries: int = LIST_MAX_ENTRIES
    max_clones: int = LIST_MAX_CLONES
    seconds: float = LIST_SECONDS
    clock: Callable[[], float] = time.monotonic


class _Walk:
    """One walk of a root for clone directories, within its bounds."""

    def __init__(self, base: Path, bounds: Bounds) -> None:
        self.base = base
        self.bounds = bounds
        self.budget = _Budget(bounds.max_entries, bounds.seconds, bounds.clock)
        self.found: List[Path] = []

    def run(self) -> Found:
        if self.bounds.max_depth < 1:
            return Found(clones=(), truncated=False)
        pending: List[Tuple[Path, int]] = [(self.base, 0)]
        stopped = False
        while pending and not stopped:
            current, depth = pending.pop()
            if self.budget.out_of_time():
                break
            subdirectories, stopped = self._visit(current, depth)
            pending.extend(reversed(subdirectories))
            if pending and self.budget.entries <= 0:
                self.budget.note(f"the entry limit ({self.bounds.max_entries}) was reached")
                break
        self.found.sort()
        reasons = self.budget.reasons
        return Found(clones=tuple(self.found), truncated=bool(reasons), reasons=tuple(reasons))

    def _visit(self, current: Path, depth: int) -> Tuple[List[Tuple[Path, int]], bool]:
        """Look at the children of *current*; the directories to walk next and whether the walk is over."""
        children, _ = self.budget.take(current)
        children = _in_state_directory(current.name, children)
        children.sort(key=lambda entry: entry.name)
        subdirectories: List[Tuple[Path, int]] = []
        for entry in children:
            if self.budget.out_of_time():
                return subdirectories, True
            if not _is_directory(entry):
                continue
            if self._consider(Path(entry.path), depth, subdirectories):
                return subdirectories, True
        return subdirectories, False

    def _consider(self, path: Path, depth: int, subdirectories: List[Tuple[Path, int]]) -> bool:
        """Take *path* as a clone, or queue it, or note what the depth limit hides; true at the clone limit."""
        if looks_like_clone(path):
            if len(self.found) >= self.bounds.max_clones:
                self.budget.note(f"the clone limit ({self.bounds.max_clones}) was reached")
                return True
            self.found.append(path.relative_to(self.base))
        elif depth + 1 < self.bounds.max_depth:
            subdirectories.append((path, depth + 1))
        elif _hides_directory(path, self.budget):
            self.budget.note(
                f"the depth limit ({self.bounds.max_depth}) kept the directories below it unread"
            )
        return False


def find_clones(root: Union[str, Path], *, include_root: bool = False, **limits: Any) -> Found:
    """The directories under *root* that look like clones (:func:`looks_like_clone`), by name order.

    No link is followed and a clone directory is not entered. The walk is bounded in what it
    does, not only in what it returns, by the keywords of :class:`Bounds`: at most *max_depth*
    levels below *root*, *max_entries* directory entries in all (counted as they are read, so a
    directory is stopped at the cap rather than read whole), *max_clones* clones and *seconds*
    seconds on *clock*. The children of a state directory other than ``clones`` are not walked.
    When any bound, or the depth limit, kept something unread, the result is ``truncated`` and
    says which in ``reasons``. With *include_root*, the root itself counts when it is a clone.
    """
    bounds = Bounds(**limits)
    base = Path(root)
    if include_root and looks_like_clone(base):
        return Found(clones=(Path("."),), truncated=False)
    return _Walk(base, bounds).run()


def list_clones(root: Union[str, Path], *, include_root: bool = False, **limits: Any) -> Listing:
    """The clones under *root*, each read once (:func:`read_clone`): what every surface lists.

    It is :func:`find_clones` (which takes the same keywords) and one full open per clone it found,
    inside the same time budget. A clone that looks like one and cannot be read just now is left
    out, and a clone the budget left no time to read is too, with the reason in ``reasons``.
    """
    bounds = Bounds(**limits)
    start = bounds.clock()
    found = find_clones(root, include_root=include_root, **limits)
    reasons = list(found.reasons)
    listed: List[Listed] = []
    for relative in found.clones:
        if bounds.clock() - start >= bounds.seconds:
            reason = f"the time budget ({bounds.seconds:g} s) ran out"
            if reason not in reasons:
                reasons.append(reason)
            break
        try:
            listed.append(Listed(path=relative, reading=read_clone(Path(root) / relative)))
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


#: Why a peek names no column: the run the columns come from cannot be read.
_NO_COLUMNS = (
    "the run the clone was made from is not there, so its columns are not named and a row is a "
    "list of values in the stream's order"
)


def _columns_of(
    directory: CloneDirectory, streams: List[str]
) -> Tuple[Optional[Dict[str, List[str]]], Optional[str]]:
    """The columns of each of *streams*, in order, and why there are none when they cannot be had.

    It is the source ``clone up --to`` names a row's values with
    (:func:`~flux_engine.clone.targets.stream_columns`, the run's seam attestation). The state
    directory is the one the clone's ``source.json`` names, so each attestation is read as a file a
    clone points to is: no link, and no more than a cap. A run that is gone (or that the clone does
    not name) gives ``None`` and the reason, and the peek's rows are lists of values; an
    attestation above its cap is refused.
    """
    from flux_engine.clone.targets import stream_columns

    source = directory.read_source()
    state, run_id = source.get("stateDir"), source.get("runId")
    if not isinstance(state, str) or not isinstance(run_id, str):
        return None, _NO_COLUMNS
    named: Dict[str, List[str]] = {}
    for name in streams:
        try:
            named[name] = stream_columns(state, run_id, name)
        except TooLarge:
            raise CloneError("the run's record of a stream is too large to read") from None
        except (OSError, ValueError, KeyError, TypeError, FluxError):
            return None, _NO_COLUMNS
    return named, None


class _Spend:
    """The byte budget of one peek, and the reasons any bound gave for keeping something back."""

    def __init__(self, max_bytes: int) -> None:
        self.max_bytes = max_bytes
        self.used = 0
        self.reasons: List[str] = []

    def cut(self, reason: str) -> None:
        if reason not in self.reasons:
            self.reasons.append(reason)

    def fits(self, size: int) -> bool:
        """Whether *size* more bytes fit; the byte limit is a reason when they do not."""
        if self.used + size > self.max_bytes:
            self.cut(f"the byte limit ({self.max_bytes}) was reached")
            return False
        return True

    def spend(self, size: int) -> bool:
        """Take *size* bytes of the budget if they fit."""
        if not self.fits(size):
            return False
        self.used += size
        return True


def _asked_streams(names: List[str], stream: Optional[str], spend: _Spend) -> List[str]:
    """The streams a peek looks at: the one asked for, or the first :data:`PEEK_MAX_STREAMS`."""
    if stream is not None and stream not in names:
        raise CloneUsageError(f"the clone has no stream {stream!r}; its streams are {names}")
    asked = names if stream is None else [stream]
    if len(asked) > PEEK_MAX_STREAMS:
        spend.cut(f"only the first {PEEK_MAX_STREAMS} streams are looked at")
    return asked[:PEEK_MAX_STREAMS]


def _streams_that_fit(
    wanted: List[str], columns: Optional[Dict[str, List[str]]], spend: _Spend
) -> List[str]:
    """The *wanted* streams whose columns fit in the byte budget, in order, until one does not."""
    peeked: List[str] = []
    for name in wanted:
        held = {name: None if columns is None else columns[name]}
        if not spend.spend(_size(held) + 1):
            break
        peeked.append(name)
    return peeked


@dataclass(frozen=True)
class _Look:
    """What a peek reads: the streams, their columns and the most rows of one stream and tick."""

    streams: List[str]
    columns: Optional[Dict[str, List[str]]]
    rows: int

    def names_of(self, stream: str) -> Optional[List[str]]:
        return None if self.columns is None else self.columns[stream]


def _entries_of_tick(
    directory: CloneDirectory, tick: int, look: _Look, spend: _Spend
) -> Tuple[List[Dict[str, Any]], bool]:
    """The entries of one *tick*, one for each stream, and whether the byte budget is spent."""
    segment = directory.segment_manifest(tick)
    entries: List[Dict[str, Any]] = []
    for name in look.streams:
        entry: Dict[str, Any] = {
            "tick": tick,
            "stream": name,
            "rowCount": segment["streams"][name].rows,
            "rows": [],
            "tooLarge": False,
        }
        if not spend.spend(_size(entry) + 1):
            return entries, True
        entries.append(entry)
        if entry["rowCount"] and _fill(directory, entry, look.names_of(name), look.rows, spend):
            return entries, True
    return entries, False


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
    gives a row; ``columns`` holds each stream's columns. When the run the columns come from is
    gone, ``columns`` is ``None``, ``columnsReason`` says why and a row is the list of values as
    stored. The look is bounded: at most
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
        spend = _Spend(max_bytes)
        wanted = _asked_streams(names, stream, spend)
        columns, why = _columns_of(directory, wanted)
        peeked = _streams_that_fit(wanted, columns, spend)
        look = _Look(peeked, columns, rows)
        committed = directory.committed_tick()
        entries: List[Dict[str, Any]] = []
        for tick in range(committed, max(1, committed - ticks + 1) - 1, -1):
            found, spent = _entries_of_tick(directory, tick, look, spend)
            entries.extend(found)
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
            "columns": None if columns is None else {name: columns[name] for name in peeked},
            "columnsReason": why,
            "peek": entries,
            "truncated": bool(spend.reasons),
            "reasons": spend.reasons,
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
    names: Optional[List[str]],
    rows: int,
    spend: _Spend,
) -> bool:
    """Read the first *rows* rows of *entry*'s stream file, named by *names* when there are any.

    Without *names* a row is the list of values as stored. True when the budget is spent.
    """
    data = directory.read_stream_tick(entry["stream"], entry["tick"], limit=_PEEK_FILE_LIMIT)
    if data is None:
        entry["tooLarge"] = True
        return False
    for line in data.split(b"\n"):
        if not line:
            continue
        if len(entry["rows"]) >= rows:
            spend.cut(f"only the first {rows} rows of a stream and tick are returned")
            break
        # A named row is never smaller than the stored row, so a line that cannot fit is not parsed.
        if not spend.fits(len(line) + 1):
            return True
        try:
            values = json.loads(line)
            named = values if names is None else dict(zip(names, values, strict=True))
        except (ValueError, TypeError) as error:
            raise CloneError(
                "a stream file of the clone does not match the run's columns"
            ) from error
        if not spend.spend(_size(named) + 1):
            return True
        entry["rows"].append(named)
    return False
