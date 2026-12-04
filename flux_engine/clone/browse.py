# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""Finding clones under a directory and looking at their last rows (ADR 0045 section 6).

:func:`list_clones` walks a project root for directories that open as clone directories, and
:func:`peek_clone` returns a bounded look at the rows of a clone's last committed ticks. Both
read lock-free and write nothing, never move a cursor and follow no link. A surface that shows
either (the MCP server today, the terminal view later) goes through the stage functions
:func:`~flux_engine.clone.stages.list_stage` and :func:`~flux_engine.clone.stages.peek_stage`,
which wrap these.
"""

from __future__ import annotations

import json
import os
import stat
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple, Union

from flux_engine.clone.directory import CloneDirectory
from flux_engine.clone.run import CloneError, CloneUsageError
from flux_engine.core.errors import FluxError

__all__ = [
    "LIST_MAX_CLONES",
    "LIST_MAX_DEPTH",
    "LIST_MAX_ENTRIES",
    "PEEK_MAX_BYTES",
    "PEEK_MAX_ROWS",
    "PEEK_MAX_TICKS",
    "Listing",
    "list_clones",
    "peek_clone",
]

#: The most ticks a peek looks back over.
PEEK_MAX_TICKS = 5
#: The most rows a peek returns for one stream and tick.
PEEK_MAX_ROWS = 50
#: The most bytes of rows (as stored, one newline each) a peek returns in all.
PEEK_MAX_BYTES = 64 * 1024
#: The largest stream file of one tick a peek reads; a larger one is reported, not read.
_PEEK_FILE_LIMIT = 1024 * 1024
#: How many directory levels below the root a clone is looked for (``.flux/clones/<name>`` is 3).
LIST_MAX_DEPTH = 4
#: How many directory entries a listing reads before it stops and says so.
LIST_MAX_ENTRIES = 5000
#: How many clones a listing returns before it stops and says so.
LIST_MAX_CLONES = 50
#: Directories that hold other things than clones, never entered.
_SKIPPED = frozenset({".git", ".hg", ".svn", "node_modules", "__pycache__", ".venv", "venv"})


@dataclass(frozen=True)
class Listing:
    """The clone directories found under a root, as paths relative to it, and whether the walk stopped early."""

    clones: Tuple[Path, ...]
    truncated: bool


def _is_regular(path: Path) -> bool:
    try:
        return stat.S_ISREG(os.lstat(path).st_mode)
    except OSError:
        return False


def _opens(path: Path) -> bool:
    """Whether *path* opens as a clone directory (read only, no lock, no link followed)."""
    if not (_is_regular(path / "clone.json") and _is_regular(path / "source.json")):
        return False
    try:
        CloneDirectory.open(path).close()
    except (FluxError, CloneError, OSError, ValueError):
        return False
    return True


def list_clones(
    root: Union[str, Path],
    *,
    max_depth: int = LIST_MAX_DEPTH,
    max_entries: int = LIST_MAX_ENTRIES,
    max_clones: int = LIST_MAX_CLONES,
) -> Listing:
    """The directories under *root* that open as clone directories, by name order.

    No link is followed and a clone directory is not entered. At most *max_depth* levels below
    *root* are read, *max_entries* entries are looked at and *max_clones* clones returned; past
    any of them the listing says it is truncated.
    """
    base = Path(root)
    if max_depth < 1:
        return Listing(clones=(), truncated=False)
    found: List[Path] = []
    seen = 0
    truncated = False
    pending: List[Tuple[Path, int]] = [(base, 0)]
    while pending:
        current, depth = pending.pop()
        try:
            with os.scandir(current) as entries:
                children = sorted(entries, key=lambda entry: entry.name)
        except OSError:
            continue
        subdirectories: List[Tuple[Path, int]] = []
        for entry in children:
            seen += 1
            if seen > max_entries:
                truncated = True
                break
            try:
                is_directory = entry.is_dir(follow_symlinks=False)
            except OSError:
                continue
            if not is_directory or entry.name in _SKIPPED:
                continue
            path = Path(entry.path)
            if _opens(path):
                if len(found) >= max_clones:
                    truncated = True
                    break
                found.append(path.relative_to(base))
            elif depth + 1 < max_depth:
                subdirectories.append((path, depth + 1))
        else:
            pending.extend(reversed(subdirectories))
            continue
        break
    found.sort()
    return Listing(clones=tuple(found), truncated=truncated)


def _check_bound(name: str, value: int, most: int) -> None:
    if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= most:
        raise CloneUsageError(f"{name} is a whole number from 1 to {most}")


def peek_clone(
    clone_dir: Union[str, Path],
    *,
    ticks: int = 1,
    rows: int = 5,
    stream: Optional[str] = None,
    max_bytes: int = PEEK_MAX_BYTES,
) -> Dict[str, Any]:
    """The first *rows* rows of each stream of the last *ticks* committed ticks of a clone.

    A tick's rows are those its stream file stores, in order, each as the list of values the
    file holds. At most :data:`PEEK_MAX_TICKS` ticks, :data:`PEEK_MAX_ROWS` rows per stream and
    tick and *max_bytes* bytes (:data:`PEEK_MAX_BYTES` at most) of rows are returned; the document
    says ``truncated`` when the byte bound cut the rows short, and ``tooLarge`` for a stream file
    above the size a peek reads. The clone is opened as a reader: no lock is taken and nothing is
    written.
    """
    _check_bound("ticks", ticks, PEEK_MAX_TICKS)
    _check_bound("rows", rows, PEEK_MAX_ROWS)
    _check_bound("max_bytes", max_bytes, PEEK_MAX_BYTES)
    with CloneDirectory.open(clone_dir) as directory:
        names: List[str] = sorted(directory.manifest["streams"])
        if stream is not None and stream not in names:
            raise CloneUsageError(f"the clone has no stream {stream!r}; its streams are {names}")
        wanted = names if stream is None else [stream]
        committed = directory.committed_tick()
        first = max(1, committed - ticks + 1)
        entries: List[Dict[str, Any]] = []
        used = 0
        truncated = False
        for tick in range(first, committed + 1):
            segment = directory.segment_manifest(tick)
            for name in wanted:
                held = segment["streams"][name].rows
                entry: Dict[str, Any] = {
                    "tick": tick,
                    "stream": name,
                    "rowCount": held,
                    "rows": [],
                    "tooLarge": False,
                }
                entries.append(entry)
                if truncated or held == 0:
                    continue
                data = directory.read_stream_tick(name, tick, limit=_PEEK_FILE_LIMIT)
                if data is None:
                    entry["tooLarge"] = True
                    continue
                for line in data.split(b"\n"):
                    if not line:
                        continue
                    if len(entry["rows"]) >= rows:
                        break
                    if used + len(line) + 1 > max_bytes:
                        truncated = True
                        break
                    try:
                        entry["rows"].append(json.loads(line))
                    except ValueError as error:
                        raise CloneError("a stream file of the clone does not hold rows") from error
                    used += len(line) + 1
        return {
            "cloneId": directory.clone_id,
            "tick": committed,
            "head": directory.head(),
            "streams": names,
            "peek": entries,
            "truncated": truncated,
            "bounds": {"ticks": ticks, "rows": rows, "bytes": max_bytes},
        }
