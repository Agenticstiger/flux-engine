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

The pattern is the one a history's version layout and an association's pairing already take
(ADR 0017 and ADR 0039), taken to the other per-run tables.
"""

from __future__ import annotations

import threading
from contextlib import contextmanager
from typing import Any, Callable, Dict, Iterator, Mapping, Tuple

from flux_engine.generator import memo_check

__all__ = [
    "Tables",
    "builds",
    "clear",
    "recording",
    "seed",
    "table",
]

Key = Tuple[Any, ...]

#: Tables by memo name, then by key.
Tables = Dict[str, Dict[Key, Any]]

#: The tables noted while :func:`recording` is open, kept per thread: two runs that share a process
#: (an engine run on a worker thread beside another) each note only the tables their own thread
#: returned.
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
    noted = getattr(_RECORDING, "tables", None)
    if noted is not None:
        noted.setdefault(memo, {})[key] = found
    return found


@contextmanager
def recording() -> Iterator[Tables]:
    """Note, in the tables it yields, every table :func:`table` returns until the block ends."""
    before = getattr(_RECORDING, "tables", None)
    tables: Tables = {}
    _RECORDING.tables = tables
    try:
        yield tables
    finally:
        _RECORDING.tables = before


def seed(tables: Mapping[str, Mapping[Key, Any]]) -> None:
    """Hold *tables* in this process, as a worker does with the ones its run's pool started with."""
    for memo, found in tables.items():
        _HANDED.setdefault(memo, {}).update(found)


def builds() -> Dict[str, int]:
    """How many tables of each memo this process has worked out itself since it started."""
    return dict(_BUILT)


def clear() -> None:
    """Forget the tables this process was handed; a run calls it when it ends."""
    _HANDED.clear()
