# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""A date within linked lifetimes for a whole slice at once is the rows' date (ADR 0024 section 5).

``flux_engine.generator.datearrays`` does on arrays what ``flux_engine.generator.dates`` does for one
row. These tests hold each array step to its scalar function on random lifetimes, open ends, rows no
entry covers, lifetimes that do not meet, windows and ranges that cut, and hold the draw to the
sampler the rows' path calls.
"""

from __future__ import annotations

import random
from typing import List, Optional, Tuple

import numpy as np
import pytest

from flux_engine.core import kernel2
from flux_engine.core.kernel2 import CounterStream
from flux_engine.generator import datearrays
from flux_engine.generator.dates import (
    KIND_DATE,
    WithinLevel,
    fit_in_bounds,
    intersect,
    interval_of,
    lifetimes_meet,
)

pytestmark = pytest.mark.unit

ROWS = 4000


def _level(position: int) -> WithinLevel:
    return WithinLevel(
        column="d",
        kind=KIND_DATE,
        relationship=(f"link{position}",),
        start="s",
        end="e",
        parent_kind=KIND_DATE,
    )


def _lifetimes(
    chooser: random.Random, levels: int
) -> Tuple[List[datearrays._Covering], List[List[Optional[Tuple[int, Optional[int]]]]]]:
    """Random entries as arrays, and each row's covering lifetimes as the scalar functions take them."""
    entries = []
    per_row: List[List[Optional[Tuple[int, Optional[int]]]]] = [[] for _ in range(ROWS)]
    for position in range(levels):
        covers = np.zeros(ROWS, dtype=bool)
        low = np.zeros(ROWS, dtype=np.int64)
        high = np.zeros(ROWS, dtype=np.int64)
        closed = np.zeros(ROWS, dtype=bool)
        for row in range(ROWS):
            if chooser.random() < 0.15:
                per_row[row].append(None)
                continue
            start = chooser.randrange(-50, 400)
            is_closed = chooser.random() < 0.7
            end = start + chooser.randrange(0, 200) if is_closed else None
            covers[row], low[row], closed[row] = True, start, is_closed
            high[row] = 0 if end is None else end
            per_row[row].append((start, end))
        entries.append(datearrays._Covering(_level(position), covers, low, high, closed))
    return entries, per_row


@pytest.mark.parametrize("levels", [1, 2, 3])
@pytest.mark.parametrize("window", [None, (100, 300), (0, 40), (500, 900)])
@pytest.mark.parametrize("bounds", [None, (120, 260), (-100, 20), (700, 800)])
def test_the_intervals_of_a_slice_are_the_scalar_intervals(
    levels: int, window: Optional[Tuple[int, int]], bounds: Optional[Tuple[int, int]]
) -> None:
    chooser = random.Random(f"intervals {levels} {window} {bounds}")
    entries, per_row = _lifetimes(chooser, levels)
    covered = np.zeros(ROWS, dtype=bool)
    for entry in entries:
        covered |= entry.covers
    start, end, closed, meets, last = datearrays._intersection(entries, covered)
    low, high, is_closed = datearrays._interval(start, end, closed, window)
    low, high, is_closed, empty = datearrays._fit(low, high, is_closed, bounds)
    checked = 0
    for row in range(ROWS):
        lifetimes = [found for found in per_row[row] if found is not None]
        assert bool(covered[row]) == bool(lifetimes)
        if not lifetimes:
            continue
        checked += 1
        assert bool(meets[row]) == lifetimes_meet(lifetimes)
        assert int(last[row]) == max(i for i, found in enumerate(per_row[row]) if found is not None)
        scalar = fit_in_bounds(interval_of(intersect(lifetimes), window), bounds)
        if scalar is None:
            assert bool(empty[row])
            continue
        assert not empty[row]
        assert int(low[row]) == scalar[0]
        if scalar[1] is None:
            assert not is_closed[row]
        else:
            assert is_closed[row] and int(high[row]) == scalar[1]
    assert checked > ROWS // 2


def test_the_counts_of_a_slice_put_an_infeasible_row_on_its_last_covering_entry() -> None:
    chooser = random.Random("outcomes")
    entries, per_row = _lifetimes(chooser, 3)
    covered = np.zeros(ROWS, dtype=bool)
    for entry in entries:
        covered |= entry.covers
    infeasible = covered & (np.arange(ROWS) % 3 == 0)
    last = np.full(ROWS, -1, dtype=np.int64)
    for position, entry in enumerate(entries):
        last = np.where(entry.covers, position, last)
    counts = datearrays._outcomes(entries, covered, infeasible, last)
    expected: dict[Tuple[str, str], int] = {}
    for row in range(ROWS):
        found = [i for i, lifetime in enumerate(per_row[row]) if lifetime is not None]
        for i in found:
            outcome = "infeasible" if row % 3 == 0 and i == found[-1] else "held"
            key = (entries[i].level.id, outcome)
            expected[key] = expected.get(key, 0) + 1
    assert counts == expected


def test_the_draw_of_a_slice_is_the_bounded_draw_of_each_rows_dates_stream() -> None:
    key = (0x0123456789ABCDEF, 0xFEDCBA9876543210)
    chooser = random.Random("draw")
    rows = np.array(sorted(chooser.sample(range(10**7), 500)), dtype=np.int64)
    widths = np.array([chooser.randrange(1, 10**6) for _ in range(500)], dtype=np.uint64)
    drawn = kernel2.column_bounded_each(key, rows, 1, widths).tolist()
    expected = [
        CounterStream(key, (int(row), 0), position=1).bounded(int(width))
        for row, width in zip(rows.tolist(), widths.tolist(), strict=True)
    ]
    assert drawn == expected
