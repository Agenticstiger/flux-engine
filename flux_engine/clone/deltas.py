# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The deltas a step makes to the history's own versions table (KERNEL-SPEC-2 section 8.8).

An events emit appends its events; the history's emit is a versions table, upserted by its version
key. A change into version ``j`` closes version ``j - 1`` at its end and inserts ``j``; a
``closeLast`` end closes the last version; a ``finalVersion`` end closes it and inserts the final
version; the arrival of a new entity inserts its version 0 and closes nothing. A closed version ends where section 8.4 ends one: at the next start under ``nextStart``, the
day before it under ``dayBefore``. A delta's instant is the change instant, with no lag.

A snapshot of a continued history is upserted by entity and deleted on a ``d``, and is refused in
version 1 (:func:`~flux_engine.clone.refusals.check_continuable`), so nothing here makes one.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional, Tuple

from flux_engine.clone.continuation import ARRIVE, CHANGE, END_CLOSE, END_FINAL, UNTRACKED, Step
from flux_engine.seam.history import HistoryEntry

__all__ = ["CLOSE", "INSERT", "VersionDelta", "version_deltas"]

CLOSE = "close"
INSERT = "insert"


@dataclass(frozen=True)
class VersionDelta:
    """One write to the versions table: close version ``version`` of ``entity`` at ``at``, or insert it.

    ``at`` is the version's end for a close and its start for an insert, in the chain's unit.
    ``levels`` holds the tracked levels of an inserted version (``None`` for a close).
    ``set_values`` is the ``(column, value)`` a ``finalVersion`` end writes into the final version
    it inserts, whether that column is tracked or not (:attr:`Step.set_values`).
    """

    action: str
    entity: int
    version: int
    at: int
    levels: Optional[Tuple[str, ...]] = None
    set_values: Tuple[Tuple[str, str], ...] = ()


def version_deltas(entry: HistoryEntry, step: Step) -> Tuple[VersionDelta, ...]:
    """The deltas of *step* to the versions table of *entry*'s emit, in the order they apply.

    A change into ``j`` is ``close(e, j - 1, end)`` then ``insert(e, j, start)``; ``end_close`` is
    ``close(e, j, end)``; ``end_final`` is ``close(e, j, end)`` then ``insert(e, j + 1, start)``,
    the step's ``version`` being the final one; ``arrive`` is ``insert(e, 0, start)`` alone.
    """
    if step.kind == ARRIVE:
        return (VersionDelta(INSERT, step.entity, step.version, step.start, step.levels),)
    back = 1 if entry.chain == "dayBefore" else 0
    end = step.start - back
    if step.kind in (CHANGE, UNTRACKED):
        return (
            VersionDelta(CLOSE, step.entity, step.version - 1, end),
            VersionDelta(INSERT, step.entity, step.version, step.start, step.levels),
        )
    if step.kind == END_CLOSE:
        return (VersionDelta(CLOSE, step.entity, step.version, end),)
    if step.kind != END_FINAL:
        raise ValueError(f"a step of kind {step.kind!r} makes no delta")
    return (
        VersionDelta(CLOSE, step.entity, step.version - 1, end),
        VersionDelta(INSERT, step.entity, step.version, step.start, step.levels, step.set_values),
    )
