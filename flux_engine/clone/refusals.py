# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""What a continued history refuses in version 1 (KERNEL-SPEC-2 section 8.8, ADR 0043 section 2).

Every refusal is ``FLX-3403``, and its message names the history's emit and the key it is about:
a key of the continuation block, a column of the emit, or the primary key of a stream. A value at
time ``t`` reads only its own addresses and values at or before ``t``, so what would read the whole
window is refused here by name and never drawn.

:func:`check_continuable` is the one place the declarations that must not meet a continued history
are listed. It reads what the Simulation declares (the history entry, the projections, the ``within``
entries and the columns under ``allocation: exact``), so it needs no contract and no plan.
"""

from __future__ import annotations

from typing import Collection, Optional, Sequence

from flux_engine.core.errors import FluxError, get
from flux_engine.seam.dates import WithinEntry
from flux_engine.seam.history import HistoryEntry
from flux_engine.seam.projections import PeriodsEntry, SnapshotEntry

__all__ = ["check_continuable", "refuse"]


def refuse(emit: str, key: Optional[str], message: str) -> FluxError:
    """``FLX-3403`` naming *emit* and *key*: ``continuation (emit).key: message``.

    *key* is a key of the continuation block, a column or the primary key of a stream; ``None``
    names the emit alone.
    """
    place = f"continuation ({emit})" if key is None else f"continuation ({emit}).{key}"
    return FluxError(get("FLX-3403"), f"{place}: {message}")


def check_continuable(
    entry: HistoryEntry,
    *,
    snapshots: Sequence[SnapshotEntry] = (),
    periods: Sequence[PeriodsEntry] = (),
    within: Sequence[WithinEntry] = (),
    exact_columns: Collection[str] = (),
    parent_emit: Optional[str] = None,
    history_emits: Collection[str] = (),
) -> None:
    """Refuse (``FLX-3403``) a history version 1 cannot continue, naming its emit and what is wrong.

    *parent_emit* is the emit of the entry's parent entity and is required when the entry has a
    ``parent`` (refused otherwise, so the check is never skipped by leaving it out).

    Refused: ``parent.lifetime: true``; a parent emit that is itself a history (*parent_emit* is in
    *history_emits*); a ``snapshots`` or ``periods`` entry of this history (*snapshots* and *periods*
    are every entry of the Simulation, and those whose ``of`` is this emit are the refused ones); a
    column of the emit under ``allocation: exact`` (*exact_columns*); and a ``within`` entry with
    ``exposure: true`` on the emit (*within* is every ``within`` entry of the Simulation).
    """
    emit = entry.emit
    if entry.parent is not None and entry.parent.lifetime:
        raise refuse(
            emit,
            "parent.lifetime",
            "a history that keeps to its parent's lifetime cannot be continued: its entities end "
            "when their parent does, which reads the whole window",
        )
    if entry.parent is not None and parent_emit is None:
        raise refuse(
            emit,
            "parent",
            "the entry has a parent, and the parent's emit is needed to tell whether it is itself "
            "a history",
        )
    if parent_emit is not None and parent_emit in history_emits:
        raise refuse(
            emit,
            "parent",
            f"the parent emit {parent_emit!r} is itself a history, so the parent a continued "
            "entity belongs to would move too",
        )
    for snapshot in snapshots:
        if snapshot.of == emit:
            raise refuse(
                emit,
                "snapshots",
                f"{snapshot.emit!r} is a snapshot of this history; a snapshot of a continued "
                "history is refused in version 1",
            )
    for projected in periods:
        if projected.of == emit:
            raise refuse(
                emit,
                "periods",
                f"{projected.emit!r} holds the periodic rows of this history, which read the "
                "whole window; periods of a continued history are refused in version 1",
            )
    for column in sorted(exact_columns):
        raise refuse(
            emit,
            column,
            "the column declares allocation exact, which reads the row count, so a continued "
            "history cannot hold it",
        )
    for entry_within in within:
        if entry_within.emit == emit and entry_within.exposure:
            raise refuse(
                emit,
                "within",
                f"a within entry on {'.'.join(entry_within.relationship)!r} counts exposure, "
                "which reads the whole window",
            )
