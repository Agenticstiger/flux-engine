# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""A date within linked lifetimes for every row of a slice at once (ADR 0024 section 5).

The rows' path (:func:`flux_engine.generator.rules._apply_within`) reads, for each row, the final
row its link reaches, intersects the lifetimes of the entries that cover it, cuts the result at the
run's window and the column's declared range, and draws one ``bounded`` value on position 1 of the
column's dates stream. This module does each of those steps once for the whole slice, on int64
arrays: the picks are the foreign key's own (:meth:`RelationReader.parent_rows_at`), the parent
rows are made together for the distinct picks (:func:`flux_engine.generator.rows.generate_rows_at`),
the arithmetic is the scalar functions of :mod:`flux_engine.generator.dates` on arrays, and the
draw is :func:`flux_engine.core.kernel2.column_bounded_each`, which gives each row what
``CounterStream.bounded`` gives it for its own bound. The counts a tally keeps are worked out per
entry and outcome, and added by the caller once the whole slice has been set.

An entry that needs the rows' path raises :class:`~flux_engine.generator.rulearrays.Unfit` and the
caller takes the whole slice there: a link through more than one relationship, an ``offset``, a
``target`` above zero, seasonal ``rates``, an as-of link, a key a rule sets, a key that is not a
foreign key of one pick per row, a row whose interval has no upper end, and a date outside the
column's range (the rows' path raises the error for the row).
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Dict, List, Optional, Sequence, Tuple

import numpy as np

from flux_engine.core import kernel2
from flux_engine.generator.dates import (
    KIND_DATE,
    TIMESTAMP_MAX_MS,
    TIMESTAMP_MIN_MS,
    WithinLevel,
    date_of_days,
    days_of_date,
    lifetimes_in_units,
    positive_target,
)
from flux_engine.generator.rulearrays import Unfit

if TYPE_CHECKING:
    from flux_engine.generator.rules import _Pass, _Step

__all__ = ["takes", "within_column"]

#: The position of a within draw on its column's dates stream (ADR 0024 section 6).
_VALUE_POSITION = 1
#: How many distinct parent rows are made at once. The row by row path read its parents ahead 4096
#: at a time; one block here holds that many tuples, and a block's two date columns are all it keeps.
PARENT_BLOCK = 16384
_LOW = np.iinfo(np.int64).min
_HIGH = np.iinfo(np.int64).max


class _Covering:
    """What one entry reads for every row of the slice: whether it covers the row, and its lifetime."""

    __slots__ = ("level", "covers", "low", "high", "closed")

    def __init__(
        self,
        level: WithinLevel,
        covers: "np.ndarray",
        low: "np.ndarray",
        high: "np.ndarray",
        closed: "np.ndarray",
    ) -> None:
        self.level = level
        self.covers = covers
        self.low = low
        self.high = high
        self.closed = closed


def takes(step: "_Step", plan: Any) -> bool:
    """Whether *step*, a date within lifetimes, is one this module sets, whatever the rows hold.

    The checks that need no row: what the step draws and how its entries read their links. A step
    that fails one is the rows' before any column of the slice is worked out.
    """
    from flux_engine.generator.relations import _foreign_driver

    drawn = step.within
    rules = plan.rules
    if (
        drawn is None
        or rules is None
        or step.rates is not None
        or step.period is not None
        or step.duration is not None
        or (step.keeps_nulls and step.plan.family is None)
        or rules.pick_copies
    ):
        return False
    for level in drawn.levels:
        driver = _foreign_driver(plan, level.relationship[0]) if level.relationship else None
        if (
            len(level.relationship) != 1
            or level.period
            or level.offset is not None
            or positive_target(level.target)
            or driver is None
            or rules.asof_date(level.relationship[0]) is not None
            or set(driver.from_columns) & rules.determined
        ):
            return False
    return True


def within_column(
    step: "_Step",
    cols: Sequence[Sequence[Any]],
    index: Dict[str, int],
    numbers: Sequence[int],
    context: "_Pass",
) -> Tuple[List[Any], Dict[Tuple[str, str], int]]:
    """*step*'s date column for every row, and what each entry's rows came to.

    *cols* are the slice's columns as the steps before this one left them, *numbers* the row
    number of each row. The counts are by entry id and outcome, for a tally to add.
    """
    drawn = step.within
    assert drawn is not None
    plan = context.plan
    if context.root is None or not takes(step, plan):
        raise Unfit("a date within a lifetime that needs the run root, or the rows' path")
    count = len(numbers)
    rows = np.asarray(numbers, dtype=np.int64)
    if count and int(rows.max()) >= kernel2.ARRAY_ROWS:
        raise Unfit("a row number past what an int64 array holds")
    skip = _own_nulls(step, cols)
    entries = [_covering_of(level, plan, cols, index, numbers, context) for level in drawn.levels]
    for entry in entries:
        entry.covers &= ~skip
    covered = np.zeros(count, dtype=bool)
    for entry in entries:
        covered |= entry.covers
    if not covered.any():
        return list(cols[step.position]), {}
    start, end, closed, meets, last = _intersection(entries, covered)
    low, high, is_closed = _interval(start, end, closed, drawn.window)
    low, high, is_closed, empty = _fit(low, high, is_closed, drawn.bounds)
    infeasible = covered & (~meets | empty)
    counts = _outcomes(entries, covered, infeasible, last)
    drawing = covered & ~empty
    if not drawing.any():
        return list(cols[step.position]), counts
    if not bool(is_closed[drawing].all()):
        raise Unfit("an interval with no upper end, which the rows' path refuses")
    span = high[drawing] - low[drawing] + 1
    if int(span.min()) < 1:
        raise Unfit("an interval with no value")
    width = span.astype(np.uint64)
    key = _dates_key(step, context)
    picked = kernel2.column_bounded_each(key, rows[drawing], _VALUE_POSITION, width)
    values = low[drawing] + picked.astype(np.int64)
    out = list(cols[step.position])
    _store(out, np.flatnonzero(drawing).tolist(), values, drawn.kind)
    return out, counts


def _own_nulls(step: "_Step", cols: Sequence[Sequence[Any]]) -> "np.ndarray":
    """The rows whose own NULL stands (EXPR-SPEC-2 section 9), which the rows' path leaves alone."""
    cells = cols[step.position]
    if not step.keeps_nulls:
        return np.zeros(len(cells), dtype=bool)
    return np.fromiter((cell is None for cell in cells), dtype=bool, count=len(cells))


def _covering_of(
    level: WithinLevel,
    plan: Any,
    cols: Sequence[Sequence[Any]],
    index: Dict[str, int],
    numbers: Sequence[int],
    context: "_Pass",
) -> _Covering:
    """The lifetime of the row *level*'s link reaches from each row, and the rows it covers."""
    from flux_engine.generator import lifetimes as _lifetimes
    from flux_engine.generator.relations import _foreign_driver, _reached_plan

    relationship = level.relationship[0]
    driver = _foreign_driver(plan, relationship)
    assert driver is not None  # takes() has checked the entry
    count = len(numbers)
    reader = context.reader()
    picks = reader.parent_rows_at(plan, relationship, numbers)
    if picks is None:
        raise Unfit("a pick the per-row code makes")
    reached = picks >= 0
    for name in driver.from_columns:
        reached &= ~np.fromiter((cell is None for cell in cols[index[name]]), bool, count)
    low = np.zeros(count, dtype=np.int64)
    high = np.zeros(count, dtype=np.int64)
    closed = np.zeros(count, dtype=bool)
    covers = np.zeros(count, dtype=bool)
    if not reached.any():
        return _Covering(level, covers, low, high, closed)
    parent_rows, back = np.unique(picks[reached], return_inverse=True)
    parent_plan = _reached_plan(plan, relationship)
    root = context.root
    assert root is not None  # within_column refuses a pass with none
    table = _lifetimes.found(parent_plan, root, level.start, level.end, level.parent_kind)
    if table is not None:
        starts, has_start, ends, has_end = table.at(parent_rows)
    else:
        names = [column_plan.column.name for column_plan in parent_plan.columns]
        made = parent_epochs(
            parent_plan,
            parent_rows,
            root,
            names.index(level.start),
            names.index(level.end) if level.end is not None else None,
            level.parent_kind,
        )
        if made is None:
            raise Unfit("parent rows the rows' path makes")
        starts, has_start, ends, has_end = made
    found_start, found_has_start, found_end, found_has_end = lifetimes_in_units(
        starts, ends, has_start, has_end, level.parent_kind, level.kind
    )
    where = np.flatnonzero(reached)
    covers[where] = found_has_start[back]
    low[where] = found_start[back]
    high[where] = found_end[back]
    closed[where] = found_has_end[back]
    return _Covering(level, covers, low, high, closed)


def parent_epochs(
    plan: Any,
    parent_rows: "np.ndarray",
    root: Any,
    start_at: int,
    end_at: Optional[int],
    kind: str,
) -> Optional[Tuple["np.ndarray", "np.ndarray", "np.ndarray", "np.ndarray"]]:
    """The start and end of each of *plan*'s *parent_rows*, made together, or ``None``.

    The parents are made a block at a time and only their two columns are kept, so a large slice
    holds the rows of one block, not those of every parent it reaches. ``None`` when the rows are
    the rows' path's to make (:func:`flux_engine.generator.rows.generate_rows_at`).
    """
    from flux_engine.generator import rows as _rows

    starts_all: List["np.ndarray"] = []
    has_start_all: List["np.ndarray"] = []
    ends_all: List["np.ndarray"] = []
    has_end_all: List["np.ndarray"] = []
    for block in range(0, len(parent_rows), PARENT_BLOCK):
        made = _rows.generate_rows_at(
            plan, parent_rows[block : block + PARENT_BLOCK].tolist(), root=root
        )
        if made is None:
            return None
        starts, has_start = _epochs(made, start_at, kind)
        ends, has_end = (
            _epochs(made, end_at, kind)
            if end_at is not None
            else (np.zeros(len(made), dtype=np.int64), np.zeros(len(made), dtype=bool))
        )
        starts_all.append(starts)
        has_start_all.append(has_start)
        ends_all.append(ends)
        has_end_all.append(has_end)
    return (
        np.concatenate(starts_all),
        np.concatenate(has_start_all),
        np.concatenate(ends_all),
        np.concatenate(has_end_all),
    )


def _epochs(
    made: Sequence[Sequence[Any]], position: int, kind: str
) -> Tuple["np.ndarray", "np.ndarray"]:
    """Column *position* of the parent rows *made* as epoch days or milliseconds, and where it is set."""
    cells = [row[position] for row in made]
    present = np.fromiter((cell is not None for cell in cells), dtype=bool, count=len(cells))
    if kind == KIND_DATE:
        values = [0 if cell is None else days_of_date(cell) for cell in cells]
    else:
        values = [0 if cell is None else int(cell) for cell in cells]
    return np.array(values, dtype=np.int64), present


def _intersection(
    entries: Sequence[_Covering], covered: "np.ndarray"
) -> Tuple["np.ndarray", "np.ndarray", "np.ndarray", "np.ndarray", "np.ndarray"]:
    """``intersect`` and ``lifetimes_meet`` over each row's covering entries.

    Returns the lifetime the row has (the intersection, or the first covering entry's where the
    entries do not meet), whether it is closed, whether the entries meet, and the index of the
    last entry that covers the row.
    """
    count = covered.shape[0]
    latest = np.full(count, _LOW, dtype=np.int64)
    earliest = np.full(count, _HIGH, dtype=np.int64)
    any_end = np.zeros(count, dtype=bool)
    seen = np.zeros(count, dtype=bool)
    first_low = np.zeros(count, dtype=np.int64)
    first_high = np.zeros(count, dtype=np.int64)
    first_closed = np.zeros(count, dtype=bool)
    last = np.full(count, -1, dtype=np.int64)
    for position, entry in enumerate(entries):
        covers = entry.covers
        latest = np.where(covers, np.maximum(latest, entry.low), latest)
        ends = covers & entry.closed
        earliest = np.where(ends, np.minimum(earliest, entry.high), earliest)
        any_end |= ends
        first = covers & ~seen
        first_low = np.where(first, entry.low, first_low)
        first_high = np.where(first, entry.high, first_high)
        first_closed = np.where(first, entry.closed, first_closed)
        seen |= covers
        last = np.where(covers, position, last)
    meets = ~any_end | (earliest >= latest)
    start = np.where(meets, latest, first_low)
    end = np.where(meets, earliest, first_high)
    closed = np.where(meets, any_end, first_closed)
    return start, end, closed, meets, last


def _interval(
    start: "np.ndarray",
    end: "np.ndarray",
    closed: "np.ndarray",
    window: Optional[Tuple[int, int]],
) -> Tuple["np.ndarray", "np.ndarray", "np.ndarray"]:
    """:func:`~flux_engine.generator.dates.interval_of` for each row: ``J``, the lifetime cut at the window."""
    if window is None:
        return start, end, closed
    low, high = window
    before = closed & (end < low)  # ended before the window starts: the whole lifetime
    after = ~before & (start > high)  # starts after the window ends: its start alone
    cut_start = np.maximum(start, low)
    cut_end = np.where(closed, np.minimum(end, high), high)
    new_start = np.where(before | after, start, cut_start)
    new_end = np.where(before, end, np.where(after, start, cut_end))
    return new_start, new_end, np.ones(start.shape[0], dtype=bool)


def _fit(
    start: "np.ndarray",
    end: "np.ndarray",
    closed: "np.ndarray",
    bounds: Optional[Tuple[int, int]],
) -> Tuple["np.ndarray", "np.ndarray", "np.ndarray", "np.ndarray"]:
    """:func:`~flux_engine.generator.dates.fit_in_bounds` for each row, and the rows it leaves empty.

    A column with no declared range keeps every interval.
    """
    if bounds is None:
        return start, end, closed, np.zeros(start.shape[0], dtype=bool)
    low = np.maximum(start, bounds[0])
    high = np.where(closed, np.minimum(end, bounds[1]), bounds[1])
    return low, high, np.ones(start.shape[0], dtype=bool), low > high


def _outcomes(
    entries: Sequence[_Covering],
    covered: "np.ndarray",
    infeasible: "np.ndarray",
    last: "np.ndarray",
) -> Dict[Tuple[str, str], int]:
    """What each entry's rows came to: a row that is infeasible counts for its last covering entry."""
    counts: Dict[Tuple[str, str], int] = {}
    for position, entry in enumerate(entries):
        failed = infeasible & (last == position)
        held = entry.covers & covered & ~failed
        for outcome, mask in (("held", held), ("infeasible", failed)):
            found = int(np.count_nonzero(mask))
            if found:
                counts[(entry.level.id, outcome)] = found
    return counts


def _dates_key(step: "_Step", context: "_Pass") -> Tuple[int, int]:
    plan = context.plan
    streams = context.reader().streams(plan.sim_id, plan.expose.expose_id)
    return streams.dates_key(step.column)[1]


def _store(out: List[Any], positions: List[int], values: "np.ndarray", kind: str) -> None:
    """Write each value as the column holds it: a ``date``, or milliseconds for a ``TIMESTAMP``."""
    if kind != KIND_DATE:
        if int(values.min()) < TIMESTAMP_MIN_MS or int(values.max()) > TIMESTAMP_MAX_MS:
            raise Unfit("a TIMESTAMP outside the milliseconds the column holds")
        for position, value in zip(positions, values.tolist(), strict=True):
            out[position] = value
        return
    days, back = np.unique(values, return_inverse=True)
    try:
        dates = [date_of_days(day) for day in days.tolist()]
    except (ValueError, OverflowError):
        raise Unfit("a DATE outside the dates the column holds") from None
    for position, found in zip(positions, back.tolist(), strict=True):
        out[position] = dates[found]
