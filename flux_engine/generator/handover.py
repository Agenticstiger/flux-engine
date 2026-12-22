# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""Tables a run works out once, in the process that starts its pool, and hands to its workers.

A table here is a per-run result that reads a whole emit or all of a parent's rows: a counted
layout, the entities per parent, a period or event layout, the source row of each projected row,
a version view, the thresholds of a weighted pick. Each is a pure function of the run root and
the plan's declarations, so a worker that works it out gets the same table the process that
started the pool got, at the cost of every worker drawing and reading the same rows again.

Each of those tables is kept by :func:`table` under the key everything its build reads makes.
While the pool's process has :func:`recording` open, every table :func:`table` returns, built or
found, is noted under its key. The pool pickles the notes with the run's plans, and a worker holds
them (:func:`seed`), so its own lookup under the same key finds the table before it builds one.

A table that the pool's process did not note, or that cannot be pickled, is worked out by the
worker as it always was: the bytes are the same either way, and only the work repeats. The
counters (:func:`builds`) say how many tables a process worked out itself.

Each memo keeps only a few tables at once, but a recording notes every one it is returned, and a
worker holds what it was handed until its run ends. So a recording notes tables only up to
:data:`MOST_HANDED_BYTES` of pickled size in all: a table that would pass it is not noted, the
process that returned it still keeps it under its memo's own limit, and each worker works it out
itself. The size is the pickled one because that is what every worker is sent and takes in.

The pattern is the one a history's version layout and an association's pairing already take
(ADR 0017 and ADR 0039), taken to the other per-run tables.
"""

from __future__ import annotations

import pickle
import threading
from contextlib import contextmanager
from typing import Any, Callable, Dict, Iterator, Mapping, Optional, Set, Tuple

from flux_engine.generator import memo_check

__all__ = [
    "MOST_HANDED_BYTES",
    "Tables",
    "afford",
    "builds",
    "clear",
    "handed",
    "recording",
    "seed",
    "table",
]

Key = Tuple[Any, ...]

#: Tables by memo name, then by key.
Tables = Dict[str, Dict[Key, Any]]

#: The most pickled bytes of tables one :func:`recording` notes. Every worker is sent them and keeps
#: them until its run ends, so this bounds what each worker holds on top of its own tables.
MOST_HANDED_BYTES = 16 * 1024 * 1024


class _Counter:
    """A file that keeps no bytes, only how many were written to it."""

    def __init__(self) -> None:
        self.size = 0

    def write(self, data: Any) -> int:
        # A large array reaches a pickler's file as a buffer, which has no length of its own.
        size = memoryview(data).nbytes
        self.size += size
        return size


def _pickled_size(value: Any) -> Optional[int]:
    """How many bytes *value* pickles to, counted as they are written and never held.

    ``None`` when it cannot be pickled, whatever the way it fails (a hook, a value that raises,
    one nested past the pickler's depth, one too large to hold): a pool could not send it either,
    so it is not handed and each worker works it out itself. Objects the plans or other tables
    share are counted in each item, as if every item were pickled alone, so the sum errs high.
    """
    sink = _Counter()
    try:
        pickle.Pickler(sink, pickle.HIGHEST_PROTOCOL).dump(value)
    except Exception:  # noqa: BLE001 - whatever the value raises, it is not handed
        return None
    return sink.size


class _Notes:
    """The tables one recording noted, and the pickled bytes they came to."""

    def __init__(self) -> None:
        self.tables: Tables = {}
        self.spent = 0
        self.measured: Set[Tuple[str, Key]] = set()

    def afford(self, value: Any) -> bool:
        """Spend *value*'s pickled size out of the budget if it fits; whether it did."""
        size = _pickled_size(value)
        if size is None or self.spent + size > MOST_HANDED_BYTES:
            return False
        self.spent += size
        return True

    def note(self, memo: str, key: Key, found: Any) -> None:
        """Note *found* under *key* if it fits in what is left of the budget.

        A table is measured once, the first time it is returned, however many times it is found.
        """
        slot = (memo, key)
        if slot in self.measured:
            if key in self.tables.get(memo, ()):
                self.tables[memo][key] = found
            return
        self.measured.add(slot)
        if self.afford(found):
            self.tables.setdefault(memo, {})[key] = found


#: The notes of the :func:`recording` open on this thread, kept per thread: two runs that share a
#: process (an engine run on a worker thread beside another) each note only the tables their own
#: thread returned.
_RECORDING = threading.local()

#: The tables this process was handed (:func:`seed`). A process that starts no pool holds none.
_HANDED: Tables = {}

#: How many tables of each memo this process worked out itself.
_BUILT: Dict[str, int] = {}


def table(
    memo: str,
    held: Dict[Key, Any],
    kept: int,
    key: Key,
    build: Callable[[], Any],
    *,
    once_for: Tuple[Any, ...] = (),
) -> Any:
    """The table under *key*: this process's own, the one it was handed, or the one *build* makes.

    *held* is the memo's own store and *kept* how many tables it keeps; a store that is full is
    emptied before it takes another, as each memo has always done. With the memo check on
    (:mod:`flux_engine.generator.memo_check`), a table found is built again and compared,
    *once_for* being what that check is made once for.
    """
    found = held.get(key)
    if found is not None:
        memo_check.check_hit(memo, found, build, once_for=once_for)
    else:
        found = _HANDED.get(memo, {}).get(key)
        if found is not None:
            memo_check.check_hit(f"handed {memo}", found, build, once_for=once_for)
        else:
            found = build()
            _BUILT[memo] = _BUILT.get(memo, 0) + 1
        if len(held) >= kept:
            held.clear()
        held[key] = found
    notes = getattr(_RECORDING, "notes", None)
    if notes is not None:
        notes.note(memo, key, found)
    return found


@contextmanager
def recording() -> Iterator[Tables]:
    """Note, in the tables it yields, every table :func:`table` returns until the block ends.

    Tables are noted in the order they are returned, until :data:`MOST_HANDED_BYTES` is spent. A
    table that does not fit is left out, and a smaller one after it may still go in.
    """
    before = getattr(_RECORDING, "notes", None)
    notes = _Notes()
    _RECORDING.notes = notes
    try:
        yield notes.tables
    finally:
        _RECORDING.notes = before


def seed(tables: Mapping[str, Mapping[Key, Any]]) -> None:
    """Hold *tables* in this process, as a worker does with the ones its run's pool started with."""
    for memo, found in tables.items():
        _HANDED.setdefault(memo, {}).update(found)


def handed(memo: str, key: Key) -> Any:
    """The table under *key* that this process was handed, or ``None``; it never builds one.

    For a reader that may use a table when it has one and has no use for the work of making it:
    a process that was handed none, such as a run with one job, reads as it always did.
    """
    return _HANDED.get(memo, {}).get(key)


def afford(value: Any) -> bool:
    """Whether *value* fits in what is left of the open recording's budget, spending it if so.

    The pool hands its workers more than the tables of :func:`table`: the pairings of its
    associations and the layouts of its histories. They draw on the same budget, so everything a
    worker is sent stays under :data:`MOST_HANDED_BYTES` in all. With no recording open there is
    no budget and everything fits.
    """
    notes = getattr(_RECORDING, "notes", None)
    return True if notes is None else notes.afford(value)


def builds() -> Dict[str, int]:
    """How many tables of each memo this process has worked out itself since it started."""
    return dict(_BUILT)


def clear() -> None:
    """Forget the tables this process was handed; a run calls it when it ends."""
    _HANDED.clear()
