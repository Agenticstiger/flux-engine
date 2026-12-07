# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""``plan`` names the version rows a history's declared versions per entity span.

A history's ``versions`` shape gives each class of entities a count from its ``low`` to its ``high`` (an entity
holds at least one version), and the entities of each class are the Largest Remainder Method's. Those counts
add up to a total between every entity at its class's low and every entity at its class's high. A history that
declares rows outside that range cannot be laid out within its classes: the counted layout scales the declared
counts to the rows (KERNEL-SPEC-2 section 8.1), and an entity takes a count outside the declared bins.

:func:`~flux_engine.generator.history.version_rows_range` is that range, and
:func:`~flux_engine.generator.history.version_rows_note` is the sentence ``plan`` prints for rows outside it.
The note is advice only: nothing here changes how a count is laid out.
"""

from __future__ import annotations

from typing import List, Tuple

import pytest

from flux_engine.generator import history
from flux_engine.generator.counts import class_counts, classes_of, counted_layout
from flux_engine.seam.counts import ChildShape

pytestmark = pytest.mark.unit

#: Bins 1, 2, 3 and 4 at a half, three tenths and a fifth: the classes ``[1]``, ``[2]`` and ``[3, 4]``.
BINS = ChildShape("bins", ("1", "2", "3", "4"), ("0.5", "0.3", "0.2"))


def test_the_range_is_every_entity_at_its_class_low_to_every_entity_at_its_class_high() -> None:
    # 1000 entities: 500 at 1, 300 at 2 and 200 in 3 to 4.
    assert history.version_rows_range(1000, BINS) == (500 + 600 + 600, 500 + 600 + 800)
    assert history.version_rows_range(1000, BINS) == (1700, 1900)


def test_levels_make_one_class_each_and_a_single_level_holds_the_total() -> None:
    levels = ChildShape("levels", ("1", "3"), ("0.5", "0.5"))
    assert history.version_rows_range(10, levels) == (5 + 15, 5 + 15)
    assert history.version_rows_range(7, ChildShape("levels", ("2",), ("1",))) == (14, 14)


def test_an_entity_holds_at_least_one_version_whatever_a_class_declares() -> None:
    zero_to_one = ChildShape("bins", ("0", "2", "4"), ("0.5", "0.5"))
    # Five entities in [0, 1] take 1 each, and five in [2, 4] take 2 to 4.
    assert history.version_rows_range(10, zero_to_one) == (5 * 1 + 5 * 2, 5 * 1 + 5 * 4)


def test_the_entities_of_a_class_are_the_largest_remainder_methods() -> None:
    shape = ChildShape("bins", ("1", "2", "3", "4"), ("0.5", "0.3", "0.2"))
    held = class_counts(7, classes_of(shape.as_member()))
    least, most = history.version_rows_range(7, shape)
    classes = classes_of(shape.as_member())
    assert least == sum(n * c.low for n, c in zip(held, classes, strict=True))
    assert most == sum(n * c.high for n, c in zip(held, classes, strict=True))
    assert sum(held) == 7


@pytest.mark.parametrize("rows", [1700, 1750, 1800, 1850, 1900])
def test_rows_inside_the_range_get_no_note(rows: int) -> None:
    assert history.version_rows_note("membership_version", BINS, rows, 1000) is None


@pytest.mark.parametrize("rows", [1000, 1200, 1699, 1901, 2000, 5000])
def test_rows_outside_the_range_get_a_note_that_names_the_table_and_the_rows_that_fit(
    rows: int,
) -> None:
    note = history.version_rows_note("membership_version", BINS, rows, 1000)
    assert note is not None
    assert note.startswith("note: history (membership_version): ")
    assert f"the {rows} version rows cannot be laid out over its 1000 entities" in note
    assert "whose declared bins span 1700 to 1900 rows" in note
    assert "\n" not in note
    assert "scales the declared counts to the rows given" in note


def test_a_range_of_one_total_says_exactly() -> None:
    levels = ChildShape("levels", ("1", "3"), ("0.5", "0.5"))
    note = history.version_rows_note("plan_version", levels, 21, 10)
    assert note is not None and "whose declared bins span exactly 20 rows" in note


def test_one_entity_is_not_called_entities() -> None:
    note = history.version_rows_note("plan_version", ChildShape("levels", ("3",), ("1",)), 5, 1)
    assert note is not None and "over its 1 entity within" in note


@pytest.mark.parametrize(
    ("versions", "rows", "entities"), [(None, 50, 10), (BINS, 0, 0), (BINS, 12, 0)]
)
def test_a_history_without_a_shape_or_without_entities_gets_no_note(
    versions: ChildShape, rows: int, entities: int
) -> None:
    assert history.version_rows_note("membership_version", versions, rows, entities) is None


def _layout_counts(rows: int, entities: int, shape: ChildShape) -> Tuple[int, int, List[int]]:
    """The layout the plan works out: its smallest and largest count, and every count."""
    layout = counted_layout(
        b"\x00" * 32,
        entities,
        rows,
        shape=shape.as_member(),
        minimum=1,
        expected=None,
    )
    counts = [int(count) for count in layout.counts]
    return min(counts), max(counts), counts


def test_the_note_marks_rows_where_the_layout_leaves_the_declared_bins() -> None:
    """The bug the note names: rows above the highs push a count past the top bin; rows below the lows drop a class."""
    assert _layout_counts(2000, 1000, BINS)[1] > 4  # a count above the top bin: noted
    assert history.version_rows_note("membership_version", BINS, 2000, 1000) is not None
    assert _layout_counts(1200, 1000, BINS)[1] <= 2  # the 3-to-4 class is empty: noted
    assert history.version_rows_note("membership_version", BINS, 1200, 1000) is not None
    low, high, _ = _layout_counts(1800, 1000, BINS)  # the declared total: every count in its bins
    assert (low, high) == (1, 4)
    assert history.version_rows_note("membership_version", BINS, 1800, 1000) is None
