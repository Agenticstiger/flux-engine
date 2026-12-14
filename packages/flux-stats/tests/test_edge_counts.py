# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""ADR 0012's rule for the counts a profile publishes at a column's bin edges."""

from __future__ import annotations

import itertools
import random
from fractions import Fraction
from typing import Dict, FrozenSet, Iterable, List, Mapping, Optional, Sequence, Tuple

import pytest

from flux_stats.definitions import LEVEL_HISTOGRAM, MARGINAL_HISTOGRAM, QUANTILE, QUANTILE_BINNED
from flux_stats.edge_counts import (
    DIFFERENCING,
    OFF_PARTITION,
    PUBLISHED,
    ROUNDING,
    SMALL,
    WITHHELD,
    EdgeDecision,
    EdgeStatistic,
    RowUnits,
    check_edge_counts,
    edge_partition,
)
from flux_stats.fixedpoint import order_statistic_index
from flux_stats.registry import GroupStatistic

pytestmark = pytest.mark.unit

EDGES = (0, 10, 20, 30, 40)
MINIMUM = 10


def _round(count: int, base: int = 5) -> int:
    """A count to the nearest multiple of *base*, a tie to the even one (ACRO's rounding)."""
    quotient, remainder = divmod(count, base)
    if 2 * remainder > base or (2 * remainder == base and quotient % 2 == 1):
        quotient += 1
    return quotient * base


def _quantile(key: str, k: int, index: int, below: int, through: int) -> GroupStatistic:
    return GroupStatistic(group=key, k=k, quantile_bin=index, bin_below=below, bin_through=through)


def _histogram(key: str, counts: Sequence[int]) -> GroupStatistic:
    return GroupStatistic(group=key, k=sum(counts), bin_counts=tuple(counts))


def _binned(
    *groups: GroupStatistic,
    level: str = "0.5",
    edges: Tuple[int, ...] = EDGES,
    group_by: Optional[str] = None,
    status: Optional[Dict[str, str]] = None,
) -> EdgeStatistic:
    return EdgeStatistic(
        identifier=QUANTILE_BINNED.identifier,
        edges=edges,
        groups=tuple(groups),
        group_by=group_by,
        level=Fraction(level),
        group_status=status or {},
    )


def _histogram_statistic(
    *groups: GroupStatistic,
    edges: Tuple[int, ...] = EDGES,
    group_by: Optional[str] = None,
    status: Optional[Dict[str, str]] = None,
    cells: Optional[Dict[str, Tuple[str, ...]]] = None,
) -> EdgeStatistic:
    return EdgeStatistic(
        identifier=MARGINAL_HISTOGRAM.identifier,
        edges=edges,
        groups=tuple(groups),
        group_by=group_by,
        group_status=status or {},
        cell_status=cells or {},
    )


LEVELS = ("DE", "FR", "GB", "IE")


def _witnessed(key: str, k: int, witness: int, below: int, at_or_below: int) -> GroupStatistic:
    return GroupStatistic(
        group=key,
        k=k,
        quantile_witness=witness,
        quantile_below=below,
        quantile_at_or_below=at_or_below,
    )


def _ranked(
    *groups: GroupStatistic,
    level: str = "0.5",
    group_by: Optional[str] = None,
    status: Optional[Dict[str, str]] = None,
    witness_units: Optional[Dict[str, Tuple[int, int, int]]] = None,
) -> EdgeStatistic:
    return EdgeStatistic(
        identifier=QUANTILE.identifier,
        edges=(),
        groups=tuple(groups),
        group_by=group_by,
        level=Fraction(level),
        group_status=status or {},
        witness_units=witness_units or {},
    )


def _levels(key: str, counts: Sequence[int]) -> GroupStatistic:
    return GroupStatistic(group=key, k=sum(counts), level_counts=tuple(counts))


def _level_statistic(
    *groups: GroupStatistic,
    levels: Tuple[str, ...] = LEVELS,
    group_by: Optional[str] = None,
    status: Optional[Dict[str, str]] = None,
    cells: Optional[Dict[str, Tuple[str, ...]]] = None,
) -> EdgeStatistic:
    return EdgeStatistic(
        identifier=LEVEL_HISTOGRAM.identifier,
        edges=(),
        groups=tuple(groups),
        group_by=group_by,
        group_status=status or {},
        cell_status=cells or {},
        levels=levels,
    )


def _check(
    *statistics: EdgeStatistic,
    total: int,
    zeros: bool = False,
    units: Optional[Mapping[Tuple[str, str], RowUnits]] = None,
) -> Tuple[EdgeDecision, ...]:
    return check_edge_counts(
        statistics,
        total=total,
        minimum_cell=MINIMUM,
        zeros_disclosive=zeros,
        round_count=_round,
        units=units,
    )


def _groups(decision: EdgeDecision) -> Dict[str, str]:
    """Each group's status, read as ``F`` or the reason it is withheld."""
    return {
        key: PUBLISHED if status == PUBLISHED else decision.group_reason[key]
        for key, status in decision.group_status.items()
    }


def _cells(decision: EdgeDecision) -> Dict[str, Tuple[str, ...]]:
    """Each published group's cells, read as ``F`` or the reason each is withheld."""
    return {
        key: tuple(
            PUBLISHED if status == PUBLISHED else reason
            for status, reason in zip(statuses, decision.cell_reason[key], strict=True)
        )
        for key, statuses in decision.cell_status.items()
    }


def _again(
    statistics: Sequence[EdgeStatistic],
    decisions: Sequence[EdgeDecision],
    total: int,
    zeros: bool = False,
) -> None:
    """Feeding the decisions back withholds nothing more: no small cell is left to form."""
    replayed = [
        EdgeStatistic(
            identifier=statistic.identifier,
            edges=statistic.edges,
            groups=statistic.groups,
            group_by=statistic.group_by,
            level=statistic.level,
            group_status=dict(decision.group_status),
            cell_status={
                group.group: decision.cell_status.get(group.group, ())
                for group in statistic.groups
                if decision.cell_status.get(group.group)
            },
            levels=statistic.levels,
        )
        for statistic, decision in zip(statistics, decisions, strict=True)
    ]
    again = _check(*replayed, total=total, zeros=zeros)
    for before, after in zip(decisions, again, strict=True):
        assert after.group_status == before.group_status
        assert after.cell_status == before.cell_status


# ---------------------------------------------------------------------------
# Three cells
# ---------------------------------------------------------------------------


def test_a_group_whose_three_cells_each_hold_enough_is_published_rounded() -> None:
    (decision,) = _check(_binned(_quantile("", 61, 1, 21, 39)), total=61)
    assert _groups(decision) == {"": PUBLISHED}
    shown = decision.rounded[""]
    assert (shown.k, shown.quantile_bin, shown.bin_below, shown.bin_through) == (60, 1, 20, 40)
    assert shown.quantile_witness is None


@pytest.mark.parametrize(
    "group",
    [
        pytest.param(_quantile("", 60, 1, 5, 40), id="below holds 5"),
        pytest.param(_quantile("", 60, 1, 20, 29), id="the bin holds 9"),
        pytest.param(_quantile("", 45, 1, 20, 40), id="above holds 5"),
        pytest.param(_quantile("", 60, 2, 0, 40), id="below empty but not the first bin"),
        pytest.param(_quantile("", 40, 1, 20, 40), id="above empty but not the last bin"),
        pytest.param(GroupStatistic(group="", k=0), id="an empty group"),
    ],
)
def test_a_group_with_a_small_cell_is_withheld_as_small(group: GroupStatistic) -> None:
    (decision,) = _check(_binned(group), total=group.k)
    assert _groups(decision) == {"": SMALL}
    assert decision.rounded == {}


def test_the_ends_of_the_range_may_be_empty() -> None:
    first, last = _check(
        _binned(_quantile("", 40, 0, 0, 20), level="0.25"),
        _binned(_quantile("", 40, 3, 20, 40), level="0.75"),
        total=40,
    )
    assert _groups(first) == {"": PUBLISHED} and _groups(last) == {"": PUBLISHED}


# ---------------------------------------------------------------------------
# One partition
# ---------------------------------------------------------------------------


def test_a_quantile_on_the_histograms_edges_or_a_coarsening_of_them_is_on_the_partition() -> None:
    histogram = _histogram_statistic(_histogram("", [20, 20, 20, 20]))
    coarse = _binned(_quantile("", 80, 0, 0, 40), level="0.25", edges=(0, 20, 40))
    off = _binned(_quantile("", 80, 0, 0, 30), level="0.25", edges=(0, 15, 40))
    decisions = _check(histogram, coarse, off, total=80)
    assert _groups(decisions[1]) == {"": PUBLISHED}
    assert _groups(decisions[2]) == {"": OFF_PARTITION} and decisions[2].rounded == {}


def test_without_a_histogram_the_first_statistic_names_the_partition() -> None:
    first = _binned(_quantile("", 80, 1, 20, 40), level="0.5", edges=(0, 20, 40, 60))
    other = _binned(_quantile("", 80, 1, 20, 40), level="0.5", edges=(0, 25, 40, 60))
    decisions = _check(first, other, total=80)
    assert [_groups(d)[""] for d in decisions] == [PUBLISHED, OFF_PARTITION]


# ---------------------------------------------------------------------------
# What a reader can form
# ---------------------------------------------------------------------------


FIVE_BINS = (0, 10, 20, 30, 40, 50)


def test_two_levels_whose_edges_form_a_small_cell_withhold_the_later_one() -> None:
    # F(10) = 30, F(20) = 50 at level 0.4, and F(30) = 55, F(40) = 75 at level 0.7:
    # each group's own cells hold enough, but [20, 30) holds 55 - 50 = 5.
    statistics = (
        _binned(_quantile("", 100, 1, 30, 50), level="0.4", edges=FIVE_BINS),
        _binned(_quantile("", 100, 3, 55, 75), level="0.7", edges=FIVE_BINS),
    )
    decisions = _check(*statistics, total=100)
    assert [_groups(d)[""] for d in decisions] == [PUBLISHED, DIFFERENCING]
    _again(statistics, decisions, 100)


def test_a_histogram_cell_withheld_as_small_is_not_given_back_by_a_quantile() -> None:
    # The histogram withholds [10, 20), 3 records. Its first cell fixes F(10) = 12 and
    # the quantile's bin [20, 30) fixes F(20) = 15, which would give the 3 back. So
    # would the histogram's own cells, with the column's size: 100 - 12 - 45 - 40.
    histogram = _histogram_statistic(
        _histogram("", [12, 3, 45, 40]), cells={"": (PUBLISHED, SMALL, PUBLISHED, PUBLISHED)}
    )
    quantile = _binned(_quantile("", 100, 2, 15, 60), level="0.5")
    statistics = (histogram, quantile)
    decisions = _check(*statistics, total=100)
    assert _groups(decisions[1]) == {"": DIFFERENCING}
    # [20, 30), next to the withheld cell, is withheld rather than [30, 40]: a reader
    # then knows only [10, 30), 48 records.
    assert _cells(decisions[0]) == {"": (PUBLISHED, SMALL, DIFFERENCING, PUBLISHED)}
    _again(statistics, decisions, 100)


def test_the_whole_less_the_other_groups_gives_no_withheld_cell_back() -> None:
    # GB's first cell, 5 records, is withheld. GB's own second cell gives it back from
    # GB's size, and so does the whole's first cell less IE's: every count that would
    # is withheld in turn, until only the groups' sizes and the whole are left.
    whole = _histogram_statistic(_histogram("", [25, 30]), edges=(0, 10, 20))
    grouped = _histogram_statistic(
        _histogram("IE", [20, 20]),
        _histogram("GB", [5, 10]),
        edges=(0, 10, 20),
        group_by="market",
        cells={"GB": (SMALL, PUBLISHED)},
    )
    statistics = (whole, grouped)
    decisions = _check(*statistics, total=55)
    assert _cells(decisions[0]) == {"": (PUBLISHED, PUBLISHED)}
    assert _groups(decisions[1]) == {"IE": PUBLISHED, "GB": PUBLISHED}
    assert _cells(decisions[1]) == {"IE": (DIFFERENCING, DIFFERENCING), "GB": (SMALL, DIFFERENCING)}
    _again(statistics, decisions, 55)


def test_groups_withheld_beside_the_whole_withhold_the_rest_of_their_groupby() -> None:
    # A and B are withheld; the whole less C would give A and B together below each
    # edge, and [0, 10) of them holds 30 - 25 = 5.
    edges = (0, 10, 20, 30)
    whole = _histogram_statistic(_histogram("", [30, 30, 40]), edges=edges)
    grouped = _histogram_statistic(
        _histogram("A", [3, 10, 12]),
        _histogram("B", [2, 10, 13]),
        _histogram("C", [25, 10, 15]),
        edges=edges,
        group_by="market",
        status={"A": SMALL, "B": SMALL},
    )
    statistics = (whole, grouped)
    decisions = _check(*statistics, total=100)
    assert _groups(decisions[1]) == {"A": SMALL, "B": SMALL, "C": DIFFERENCING}
    _again(statistics, decisions, 100)


def test_a_groupby_alone_on_its_column_keeps_its_groups_that_show_nothing_small() -> None:
    # No whole count and no other groupBy to subtract from: GB's small cell is withheld,
    # and IE, known in full, is published.
    grouped = _histogram_statistic(
        _histogram("IE", [20, 20]),
        _histogram("GB", [5, 10]),
        edges=(0, 10, 20),
        group_by="market",
        cells={"GB": (SMALL, PUBLISHED)},
    )
    (decision,) = _check(grouped, total=55)
    assert _groups(decision) == {"IE": PUBLISHED, "GB": PUBLISHED}
    assert _cells(decision)["IE"] == (PUBLISHED, PUBLISHED)
    assert _cells(decision)["GB"] == (SMALL, DIFFERENCING)
    _again((grouped,), (decision,), 55)


def test_one_groupby_known_in_full_gives_another_no_withheld_cell_back() -> None:
    # The market's groups, known in full, add up to the whole at every edge, so the
    # whole less web would give shop's withheld cells back: web's cells are withheld.
    edges = (0, 10, 20)
    market = _histogram_statistic(
        _histogram("IE", [20, 20]), _histogram("GB", [15, 10]), edges=edges, group_by="market"
    )
    channel = _histogram_statistic(
        _histogram("web", [30, 24]),
        _histogram("shop", [5, 6]),
        edges=edges,
        group_by="channel",
        cells={"shop": (SMALL, SMALL)},
    )
    statistics = (market, channel)
    decisions = _check(*statistics, total=65)
    assert _groups(decisions[0]) == {"IE": PUBLISHED, "GB": PUBLISHED}
    assert _cells(decisions[0]) == {"IE": (PUBLISHED,) * 2, "GB": (PUBLISHED,) * 2}
    assert _cells(decisions[1]) == {"web": (DIFFERENCING,) * 2, "shop": (SMALL,) * 2}
    _again(statistics, decisions, 65)


def test_a_histogram_and_a_coarsening_of_it_give_no_withheld_cell_back() -> None:
    # The coarse cell [10, 30) less the fine cell [10, 20) is the fine cell [20, 30),
    # 4 records, withheld: a reader needs neither end of it to know that.
    fine = _histogram_statistic(_histogram("", [3, 20, 4, 3]))
    coarse = _histogram_statistic(_histogram("", [3, 24, 3]), edges=(0, 10, 30, 40))
    statistics = (fine, coarse)
    decisions = _check(*statistics, total=30)
    # Both published cells tie edges that nothing ties to either end of the range.
    assert _cells(decisions[0]) == {"": (SMALL, DIFFERENCING, SMALL, SMALL)}
    assert _cells(decisions[1]) == {"": (SMALL, DIFFERENCING, SMALL)}
    _again(statistics, decisions, 30)


def test_a_published_cell_between_withheld_ones_gives_their_union_back_unless_withheld() -> None:
    # [10, 1, 20, 1, 10]: the whole less the outer cells is 22, less the middle cell 2,
    # the two withheld cells together: so the middle cell, tied to neither end, goes.
    histogram = _histogram_statistic(_histogram("", [10, 1, 20, 1, 10]), edges=FIVE_BINS)
    (decision,) = _check(histogram, total=42)
    assert _cells(decision) == {"": (PUBLISHED, SMALL, DIFFERENCING, SMALL, PUBLISHED)}
    _again((histogram,), (decision,), 42)


def test_a_groupby_alone_is_not_withheld_for_the_whole_its_sums_give() -> None:
    # Only the market publishes; its two groups share their bin's edges, so their sums
    # give the whole there, which a reader could not use against anything else.
    quantile = _binned(
        _quantile("a", 100, 2, 40, 60), _quantile("b", 100, 2, 40, 60), group_by="market"
    )
    (decision,) = _check(quantile, total=200)
    assert _groups(decision) == {"a": PUBLISHED, "b": PUBLISHED}


def test_a_statistic_that_does_not_span_the_partition_is_off_it() -> None:
    histogram = _histogram_statistic(_histogram("", [20, 20, 15, 20]))
    short = _binned(_quantile("", 75, 1, 20, 40), level="0.5", edges=(0, 10, 20, 30))
    decisions = _check(histogram, short, total=75)
    assert _groups(decisions[1]) == {"": OFF_PARTITION}


def test_a_group_a_null_key_leaves_out_is_read_from_the_others_and_checked() -> None:
    # The records with no market are passed as one more group, never published. The
    # whole less IE and GB gives its cells, 10 and 12, which hold enough: all published.
    whole = _histogram_statistic(_histogram("", [40, 47]), edges=(0, 10, 20))
    grouped = _histogram_statistic(
        _histogram("IE", [15, 20]),
        _histogram("GB", [15, 15]),
        _histogram("(none)", [10, 12]),
        edges=(0, 10, 20),
        group_by="market",
        status={"(none)": OFF_PARTITION},
    )
    statistics = (whole, grouped)
    decisions = _check(*statistics, total=87)
    assert _groups(decisions[1]) == {"IE": PUBLISHED, "GB": PUBLISHED, "(none)": OFF_PARTITION}
    assert _cells(decisions[1]) == {"IE": (PUBLISHED,) * 2, "GB": (PUBLISHED,) * 2}
    _again(statistics, decisions, 87)


@pytest.mark.parametrize(
    "statistics, message",
    [
        pytest.param(
            (_histogram_statistic(_histogram("", [20, 20, 20, 20])),),
            "ungrouped statistic counts other records",
            id="an ungrouped statistic of another size",
        ),
        pytest.param(
            (_histogram_statistic(_histogram("IE", [20, 20, 20, 20]), group_by="market"),),
            "do not add up to the column's total",
            id="groups that leave records out",
        ),
        pytest.param(
            (
                _histogram_statistic(_histogram("IE", [30, 30, 0, 0]), group_by="market"),
                _histogram_statistic(_histogram("IE", [30, 0, 0, 0]), group_by="market"),
            ),
            "two sizes",
            id="one group with two sizes",
        ),
        pytest.param(
            (
                EdgeStatistic(
                    identifier=MARGINAL_HISTOGRAM.identifier,
                    edges=EDGES,
                    groups=(GroupStatistic(group="", k=60, bin_counts=(20, 20, 20, 20)),),
                ),
            ),
            "cells that do not add up",
            id="cells that are not the group",
        ),
        pytest.param(
            (_binned(_quantile("", 60, 1, 40, 20)),),
            "more records below a bin",
            id="a quantile's counts out of order",
        ),
        pytest.param(
            (
                _histogram_statistic(
                    _histogram("", [15, 15, 15, 15]), cells={"": (PUBLISHED, SMALL)}
                ),
            ),
            "a status for other cells",
            id="statuses for other cells",
        ),
        pytest.param(
            (
                _histogram_statistic(_histogram("", [15, 15, 15, 15])),
                _binned(_quantile("", 60, 1, 20, 30), level="0.4"),
            ),
            "disagree",
            id="a quantile and a histogram that disagree",
        ),
        pytest.param(
            (_level_statistic(_levels("", [20, 20, 20])),),
            "cells that do not add up",
            id="levels that are not the declared ones",
        ),
        pytest.param(
            (
                _level_statistic(_levels("", [15, 15, 15, 15])),
                _histogram_statistic(_histogram("", [15, 15, 15, 15])),
            ),
            "levels or over its bins",
            id="levels and bins on one column",
        ),
        pytest.param(
            (_ranked(_witnessed("", 60, 25, 40, 30)),),
            "ranks its witness outside",
            id="a quantile/1's ranks out of order",
        ),
        pytest.param(
            (
                EdgeStatistic(
                    identifier=QUANTILE.identifier,
                    edges=(),
                    groups=(_witnessed("", 60, 25, 20, 40),),
                ),
            ),
            "names its level",
            id="a quantile with no level",
        ),
        pytest.param(
            (
                EdgeStatistic(
                    identifier="mean/1", edges=(), groups=(GroupStatistic(group="", k=60),)
                ),
            ),
            "no edge-count rule",
            id="a statistic that counts at no edge",
        ),
    ],
)
def test_counts_that_cannot_describe_one_set_of_records_are_refused(
    statistics: Tuple[EdgeStatistic, ...], message: str
) -> None:
    with pytest.raises(ValueError, match=message):
        _check(*statistics, total=60)


def test_counts_that_form_no_small_cell_are_all_published() -> None:
    histogram = _histogram_statistic(_histogram("", [20, 20, 20, 20]))
    quantile = _binned(_quantile("", 80, 2, 40, 60), level="0.6")
    decisions = _check(histogram, quantile, total=80)
    assert _cells(decisions[0]) == {"": (PUBLISHED,) * 4}
    assert _groups(decisions[1]) == {"": PUBLISHED}


# ---------------------------------------------------------------------------
# Then rounding
# ---------------------------------------------------------------------------


def test_rounded_counts_that_no_longer_show_the_bin_withhold_the_group() -> None:
    # Exactly, j = 52 lies in (40, 52]; rounded, k is 105, j is 53, and through is 50.
    (decision,) = _check(_binned(_quantile("", 103, 1, 40, 52), level="0.5"), total=103)
    assert _groups(decision) == {"": ROUNDING}


def test_a_positive_count_that_rounds_to_zero_withholds_the_group() -> None:
    group = _quantile("", 50, 1, 10, 30)
    (decision,) = check_edge_counts(
        (_binned(group, level="0.4"),),
        total=50,
        minimum_cell=MINIMUM,
        zeros_disclosive=False,
        round_count=lambda count: _round(count, 20),
    )
    assert _groups(decision) == {"": ROUNDING}


def test_a_profile_spells_every_withheld_value_c_whatever_withheld_it() -> None:
    # One withheld code (ADR 0012): a status says nothing of what it withholds.
    histogram = _histogram_statistic(
        _histogram("", [12, 3, 45, 40]), cells={"": (PUBLISHED, SMALL, PUBLISHED, PUBLISHED)}
    )
    quantile = _binned(_quantile("", 100, 2, 15, 60), level="0.5")
    off = _binned(_quantile("", 100, 0, 0, 30), level="0.25", edges=(0, 15, 40))
    decisions = _check(histogram, quantile, off, total=100)
    spelled = {status for d in decisions for status in d.group_status.values()}
    spelled |= {status for d in decisions for cells in d.cell_status.values() for status in cells}
    assert spelled == {PUBLISHED, WITHHELD}
    assert _groups(decisions[1]) == {"": DIFFERENCING}
    assert _groups(decisions[2]) == {"": OFF_PARTITION}
    assert _cells(decisions[0])[""][1] == SMALL


def test_no_statistic_is_no_decision() -> None:
    assert _check(total=10) == ()


def test_the_threshold_is_a_positive_count() -> None:
    with pytest.raises(ValueError, match="positive count"):
        check_edge_counts((), total=10, minimum_cell=0, zeros_disclosive=False, round_count=_round)


# ---------------------------------------------------------------------------
# Against an oracle: no cell a reader can form is small
# ---------------------------------------------------------------------------


def _spans(functionals: Sequence[Sequence[Fraction]], target: Sequence[Fraction]) -> bool:
    """Whether *target* is a combination of *functionals*, by exact elimination."""
    width = len(target)
    basis: List[List[Fraction]] = []
    pivots: List[int] = []
    for vector in functionals:
        row = list(vector)
        for pivot, base in zip(pivots, basis, strict=True):
            if row[pivot]:
                factor = row[pivot] / base[pivot]
                row = [a - factor * b for a, b in zip(row, base, strict=True)]
        lead = next((i for i in range(width) if row[i]), None)
        if lead is not None:
            basis.append(row)
            pivots.append(lead)
    rest = list(target)
    for pivot, base in zip(pivots, basis, strict=True):
        if rest[pivot]:
            factor = rest[pivot] / base[pivot]
            rest = [a - factor * b for a, b in zip(rest, base, strict=True)]
    return not any(rest)


def _quantile_of(
    key: str,
    counts: Sequence[int],
    edges: Tuple[int, ...],
    level: Fraction,
    partition: Tuple[int, ...],
) -> GroupStatistic:
    """The quantile/2 group a profiler measures from a row's records per partition cell."""
    k = sum(counts)
    if k == 0:
        return GroupStatistic(group=key, k=0)
    index = order_statistic_index(k, level)
    cumulative = [sum(counts[: partition.index(edge)]) for edge in edges]
    cumulative[-1] = k
    for position in range(len(edges) - 1):
        if cumulative[position] < index <= cumulative[position + 1]:
            return _quantile(key, k, position, cumulative[position], cumulative[position + 1])
    raise AssertionError("an order statistic lies in some bin")


def _over(counts: Sequence[int], edges: Tuple[int, ...], partition: Tuple[int, ...]) -> List[int]:
    """A row's records per partition cell, added up into the cells of *edges*."""
    cuts = [partition.index(edge) for edge in edges]
    return [sum(counts[low:high]) for low, high in zip(cuts, cuts[1:], strict=False)]


NULL = "(none)"


def _distinct_units(unit_ids: Iterable[Optional[int]]) -> FrozenSet[int]:
    """The distinct units among records' unit ids: a NULL unit (``None``) is no unit."""
    return frozenset(unit for unit in unit_ids if unit is not None)


def _draw_units(
    seed: int, joint: Mapping[Tuple[str, str], Sequence[int]], cells: int, mode: Optional[str]
) -> Dict[Tuple[str, str, int], List[Optional[int]]]:
    """A unit id for each drawn record, from a random stream apart from the records' own.

    ``"pool"`` draws from a pool of a few to many units shared by every cell and
    row, so a unit repeats within a cell and recurs across cells, markets and
    channels, and some records are NULL. ``"own"`` gives each record a unit no
    other record has.
    """
    chance = random.Random(seed * 1_000_003 + 17)
    pool = chance.choice([3, 6, 9, 12, 25, 60])
    drawn: Dict[Tuple[str, str, int], List[Optional[int]]] = {}
    fresh = itertools.count(1)
    for (market, channel), counts in joint.items():
        for cell in range(cells):
            if mode == "own":
                drawn[(market, channel, cell)] = [next(fresh) for _ in range(counts[cell])]
            else:
                drawn[(market, channel, cell)] = [
                    None if chance.random() < 0.15 else chance.randint(1, pool)
                    for _ in range(counts[cell])
                ]
    return drawn


def _oracle(seed: int, *, kind: str, units: Optional[str] = None) -> None:
    """Draw a column and its statistics, check them, and look for a small cell a reader can form.

    The records are modelled jointly by market and channel, with an optional
    null market, per partition cell; a market or a channel may hold none. *kind*
    draws histograms and ``quantile/2`` statistics over bins, level histograms,
    or one ``quantile/1`` alone, whose witness is a cell's value. Odd seeds hold
    zeros disclosive. A groupBy's sizes are known to the reader unless one of its
    groups is small, when the size rule withholds them all.

    *units* draws the table's unit column too: ``"pool"`` gives each record a
    unit from a small pool, with repeats across cells and rows, and some NULLs;
    ``"own"`` gives every record a unit of its own and draws only cell counts of
    none or at least the threshold, where counting units must decide as counting
    records does. Records are drawn as without units: the units come from a
    random stream of their own. A small cell is then one that holds a record and
    fewer than ``MINIMUM`` true distinct units, computed from the drawn records,
    and a column of too few units publishes nothing, as one of too few records.
    """
    chance = random.Random(seed)
    zeros = seed % 2 == 1
    levels = kind == "levels"

    def small(count: int, distinct: Optional[int] = None) -> bool:
        if count < MINIMUM and (count > 0 or zeros):
            return True
        return distinct is not None and count > 0 and distinct < MINIMUM

    cells = chance.randint(2, 4)
    partition = tuple(range(cells + 1)) if levels else tuple(10 * i for i in range(cells + 1))
    markets = ["M%d" % index for index in range(chance.randint(2, 3))]
    if chance.random() < 0.3:
        markets.append(NULL)
    channels = ["web", "shop"]
    counts_choice = [0, 10, 12, 20, 25] if units == "own" else [0, 0, 1, 3, 6, 10, 12, 20]
    joint = {
        (market, channel): [chance.choice(counts_choice) for _ in range(cells)]
        for market in markets
        for channel in channels
    }
    if chance.random() < 0.25:
        # A market that holds no record, which a caller may still pass as a group.
        empty = chance.choice(markets)
        for channel in channels:
            joint[(empty, channel)] = [0] * cells
    rows: Dict[Tuple[str, str], List[int]] = {("", ""): [0] * cells}
    for (market, channel), counts in joint.items():
        for key in (("", ""), ("market", market), ("channel", channel)):
            row = rows.setdefault(key, [0] * cells)
            for cell, count in enumerate(counts):
                row[cell] += count
    total = sum(rows[("", "")])
    if total < MINIMUM:
        return  # the profile withholds a column of too few records

    # Unknowns: the records of each market and channel in each partition cell.
    variables = [(market, channel, cell) for market, channel in joint for cell in range(cells)]
    ids = _draw_units(seed, joint, cells, units)

    def distinct(selected: Iterable[Tuple[str, str, int]]) -> int:
        """The true distinct non-NULL units among the drawn records of the selected cells."""
        return len(_distinct_units(unit for key in selected for unit in ids[key]))

    def in_row(owner: str, key: str, variable: Tuple[str, str, int]) -> bool:
        return owner == "" or (variable[0] if owner == "market" else variable[1]) == key

    def true_units(owner: str, key: str) -> Optional[int]:
        if units is None:
            return None
        return distinct(v for v in variables if in_row(owner, key, v))

    whole_units = true_units("", "")
    if whole_units is not None and small(total, whole_units):
        return  # the profile withholds a column of too few units, as of too few records

    def keys_of(owner: str) -> List[str]:
        return [""] if owner == "" else (markets if owner == "market" else channels)

    def coarsening() -> Tuple[int, ...]:
        inner = [edge for edge in partition[1:-1] if chance.random() < 0.6]
        return (partition[0], *inner, partition[-1])

    def histogram(owner: str, edges: Tuple[int, ...]) -> EdgeStatistic:
        keys = keys_of(owner)
        status = {NULL: OFF_PARTITION} if NULL in keys else None
        if levels:
            groups = [_levels(key, rows[(owner, key)]) for key in keys]
            names = tuple(LEVELS[:cells]) if cells <= len(LEVELS) else tuple(map(str, partition))
            return _level_statistic(*groups, levels=names, group_by=owner or None, status=status)
        groups = [_histogram(key, _over(rows[(owner, key)], edges, partition)) for key in keys]
        return _histogram_statistic(*groups, edges=edges, group_by=owner or None, status=status)

    def quantile(owner: str, edges: Tuple[int, ...], level: Fraction) -> EdgeStatistic:
        keys = keys_of(owner)
        groups = [_quantile_of(key, rows[(owner, key)], edges, level, partition) for key in keys]
        return _binned(
            *groups,
            level=str(level),
            edges=edges,
            group_by=owner or None,
            status={NULL: OFF_PARTITION} if NULL in keys else None,
        )

    def witnessed(owner: str, level: Fraction) -> Tuple[EdgeStatistic, Dict[str, int]]:
        groups: List[GroupStatistic] = []
        cell_of: Dict[str, int] = {}
        for key in keys_of(owner):
            counts = rows[(owner, key)]
            k = sum(counts)
            if k == 0:
                groups.append(GroupStatistic(group=key, k=0))
                continue
            index = order_statistic_index(k, level)
            below = [sum(counts[:cut]) for cut in range(cells + 1)]
            cell = next(c for c in range(cells) if below[c] < index <= below[c + 1])
            cell_of[key] = cell
            groups.append(_witnessed(key, k, cell, below[cell], below[cell + 1]))
        status = {NULL: OFF_PARTITION} if NULL in keys_of(owner) else None
        held: Dict[str, Tuple[int, int, int]] = {}
        for key, cell in cell_of.items() if units is not None else ():
            row = [v for v in variables if in_row(owner, key, v)]
            held[key] = (
                distinct(v for v in row if v[2] < cell),
                distinct(v for v in row if v[2] == cell),
                distinct(v for v in row if v[2] > cell),
            )
        statistic = _ranked(
            *groups,
            level=str(level),
            group_by=owner or None,
            status=status,
            witness_units=held if units is not None else None,
        )
        return statistic, cell_of

    statistics: List[EdgeStatistic] = []
    cell_of: Dict[str, int] = {}
    if kind == "witness":
        level = Fraction(chance.choice([1, 2, 3, 4, 5, 6, 7, 8, 9]), 10)
        lone, cell_of = witnessed(chance.choice(["", "market", "channel"]), level)
        statistics.append(lone)
    for owner in ("", "market", "channel") if kind != "witness" else ():
        if chance.random() < 0.55:
            coarse = not levels and chance.random() >= 0.6
            statistics.append(histogram(owner, coarsening() if coarse else partition))
    for _ in range(chance.randint(0, 3) if kind == "bins" else 0):
        owner = chance.choice(["", "market", "channel"])
        level = Fraction(chance.choice([1, 2, 3, 4, 5, 6, 7, 8, 9]), 10)
        statistics.append(quantile(owner, coarsening(), level))
    if not statistics:
        return
    chance.shuffle(statistics)
    row_units: Optional[Dict[Tuple[str, str], RowUnits]] = None
    if units is not None:
        # The partition cells are the check's own, so a coarser first histogram counts the
        # distinct units of the cells it joins, not the most of them.
        edges_used, _ = edge_partition(statistics)
        cuts_used = [partition.index(edge) for edge in edges_used]
        row_units = {}
        for owner, key in [("", "")] + [(o, k) for o in ("market", "channel") for k in keys_of(o)]:
            members = [v for v in variables if in_row(owner, key, v)]
            row_units[(owner, key)] = RowUnits(
                size=distinct(members),
                cells=tuple(
                    distinct(v for v in members if low <= v[2] < high)
                    for low, high in zip(cuts_used, cuts_used[1:], strict=False)
                ),
            )
    decisions = _check(*statistics, total=total, zeros=zeros, units=row_units)
    if units == "own":
        # Every record its own unit, and no cell of 1 to MINIMUM - 1 records: a cell holds
        # units as it holds records, so nothing is decided otherwise.
        plain = _check(*statistics, total=total, zeros=zeros)
        for with_units, without in zip(decisions, plain, strict=True):
            assert with_units == without, f"seed {seed}: units equal to records change a decision"

    def vector(owner: str, keys: Sequence[str], low: int, high: int) -> List[Fraction]:
        def holds(market: str, channel: str) -> bool:
            if owner == "":
                return True
            return (market if owner == "market" else channel) in keys

        return [
            Fraction(1 if holds(market, channel) and low <= cell < high else 0)
            for market, channel, cell in variables
        ]

    known: List[List[Fraction]] = [vector("", [""], 0, cells)]
    for owner in ("market", "channel"):
        if not any(
            small(sum(rows[(owner, key)]), true_units(owner, key)) for key in keys_of(owner)
        ):
            known += [vector(owner, [key], 0, cells) for key in keys_of(owner)]
    for statistic, decision in zip(statistics, decisions, strict=True):
        owner = statistic.group_by or ""
        edges = (
            partition if levels or statistic.identifier == QUANTILE.identifier else statistic.edges
        )
        cuts = [partition.index(edge) for edge in edges]
        for group in statistic.groups:
            if decision.group_status[group.group] != PUBLISHED:
                continue
            known.append(vector(owner, [group.group], 0, cells))  # its size, published with it
            if statistic.identifier == QUANTILE.identifier:
                cell = cell_of[group.group]
                known.append(vector(owner, [group.group], 0, cell))
                known.append(vector(owner, [group.group], 0, cell + 1))
            elif statistic.identifier == QUANTILE_BINNED.identifier:
                assert group.quantile_bin is not None
                known.append(vector(owner, [group.group], 0, cuts[group.quantile_bin]))
                known.append(vector(owner, [group.group], 0, cuts[group.quantile_bin + 1]))
            else:
                for cell, status in enumerate(decision.cell_status[group.group]):
                    if status == PUBLISHED:
                        known.append(vector(owner, [group.group], cuts[cell], cuts[cell + 1]))

    targets: List[Tuple[str, Tuple[str, ...]]] = [("", ("",))]
    for owner in ("market", "channel"):
        keys = keys_of(owner)
        for size in range(1, len(keys) + 1):
            targets += [(owner, combination) for combination in itertools.combinations(keys, size)]
    for owner, keys in targets:
        # Every set of cells; all of them is the row's size, public only for the whole.
        last = 2**cells - 1 if owner == "" else 2**cells
        for mask in range(1, last):
            chosen = [cell for cell in range(cells) if mask >> cell & 1]
            count = sum(
                joint[(market, channel)][cell]
                for market, channel in joint
                if owner == "" or (market if owner == "market" else channel) in keys
                for cell in chosen
            )
            held = None
            if units is not None and count > 0:
                held = distinct(
                    v
                    for v in variables
                    if (owner == "" or (v[0] if owner == "market" else v[1]) in keys)
                    and v[2] in chosen
                )
            if small(count, held):
                target = [
                    sum(vector(owner, keys, cell, cell + 1)[i] for cell in chosen)
                    for i in range(len(variables))
                ]
                assert not _spans(known, target), (
                    f"seed {seed}: {owner} {keys} in cells {chosen} holds {count} "
                    "and a reader can form it"
                )


@pytest.mark.parametrize("seed", range(400))
def test_no_cell_a_reader_can_form_from_what_is_published_is_small(seed: int) -> None:
    _oracle(seed, kind="bins")


@pytest.mark.parametrize("seed", range(200))
def test_no_level_a_reader_can_form_from_what_is_published_is_small(seed: int) -> None:
    _oracle(seed, kind="levels")


@pytest.mark.parametrize("seed", range(200))
def test_no_cell_a_lone_quantile_1_publishes_is_small(seed: int) -> None:
    _oracle(seed, kind="witness")


@pytest.mark.parametrize("seed", range(400))
def test_no_cell_of_few_units_a_reader_can_form_is_published(seed: int) -> None:
    _oracle(seed, kind="bins", units="pool")


@pytest.mark.parametrize("seed", range(200))
def test_no_level_of_few_units_a_reader_can_form_is_published(seed: int) -> None:
    _oracle(seed, kind="levels", units="pool")


@pytest.mark.parametrize("seed", range(200))
def test_no_cell_of_few_units_a_lone_quantile_1_publishes_is_small(seed: int) -> None:
    _oracle(seed, kind="witness", units="pool")


@pytest.mark.parametrize("kind", ["bins", "levels", "witness"])
@pytest.mark.parametrize("seed", range(150))
def test_units_that_equal_records_decide_as_records_do(seed: int, kind: str) -> None:
    _oracle(seed, kind=kind, units="own")


@pytest.mark.slow
@pytest.mark.parametrize("kind", ["bins", "levels", "witness"])
def test_two_thousand_draws_of_a_unit_column_publish_no_cell_of_few_units(kind: str) -> None:
    # Two thousand per kind keeps the package's own CI job inside its budget;
    # the nightly tier runs five thousand per kind.
    for seed in range(1000, 3000):
        _oracle(seed, kind=kind, units="pool")


@pytest.mark.nightly
@pytest.mark.parametrize("kind", ["bins", "levels", "witness"])
def test_five_thousand_draws_of_a_unit_column_publish_no_cell_of_few_units(kind: str) -> None:
    for seed in range(3000, 8000):
        _oracle(seed, kind=kind, units="pool")


# ---------------------------------------------------------------------------
# A quantile/1 counts at its witness, an edge no declaration fixes
# ---------------------------------------------------------------------------


def test_a_quantile_1_alone_on_its_column_is_published_with_rounded_ranks() -> None:
    # 40 records, the median is the 20th: 17 below, 10 holding it and 13 above.
    (decision,) = _check(_ranked(_witnessed("", 40, 25, 17, 27)), total=40)
    assert _groups(decision) == {"": PUBLISHED}
    shown = decision.rounded[""]
    assert (shown.k, shown.quantile_below, shown.quantile_at_or_below) == (40, 15, 25)
    assert shown.quantile_witness == 25


@pytest.mark.parametrize(
    "group",
    [
        pytest.param(_witnessed("", 40, 25, 5, 27), id="five-below"),
        pytest.param(_witnessed("", 40, 25, 17, 37), id="three-above"),
        pytest.param(_witnessed("", 40, 25, 17, 26), id="nine-hold-it"),
    ],
)
def test_a_quantile_1_with_a_small_cell_is_withheld(group: GroupStatistic) -> None:
    (decision,) = _check(_ranked(group), total=40)
    assert _groups(decision) == {"": SMALL}
    assert decision.group_status == {"": WITHHELD}


def test_a_quantile_1_at_an_end_of_its_records_is_published() -> None:
    # None below: the witness is the least value, which 12 records hold.
    (decision,) = _check(_ranked(_witnessed("", 40, 0, 0, 12), level="0.25"), total=40)
    assert _groups(decision) == {"": PUBLISHED}


def test_rounded_ranks_that_no_longer_prove_the_witness_withhold_a_quantile_1() -> None:
    # 18 below and 28 at or below prove the 20th of 40; rounded, 20 and 30 do not.
    (decision,) = _check(_ranked(_witnessed("", 40, 25, 18, 28)), total=40)
    assert _groups(decision) == {"": ROUNDING}


@pytest.mark.parametrize(
    "beside",
    [
        pytest.param(_histogram_statistic(_histogram("", [10, 10, 10, 10])), id="a-histogram"),
        pytest.param(_binned(_quantile("", 40, 1, 10, 30)), id="a-quantile-2"),
        pytest.param(_ranked(_witnessed("", 40, 12, 10, 22), level="0.4"), id="another-level"),
    ],
)
def test_a_quantile_1_beside_another_count_at_edges_is_withheld(beside: EdgeStatistic) -> None:
    decisions = _check(_ranked(_witnessed("", 40, 25, 17, 27)), beside, total=40)
    assert _groups(decisions[0]) == {"": OFF_PARTITION}
    if beside.identifier == QUANTILE.identifier:
        assert _groups(decisions[1]) == {"": OFF_PARTITION}
    else:
        assert _groups(decisions[1]) == {"": PUBLISHED}


def test_a_quantile_1_of_the_whole_beside_one_by_a_groupby_withholds_both() -> None:
    whole = _ranked(_witnessed("", 40, 25, 17, 27))
    by_market = _ranked(
        _witnessed("IE", 20, 25, 0, 10), _witnessed("GB", 20, 30, 0, 12), group_by="market"
    )
    decisions = _check(whole, by_market, total=40)
    assert _groups(decisions[0]) == {"": OFF_PARTITION}
    assert _groups(decisions[1]) == {"IE": OFF_PARTITION, "GB": OFF_PARTITION}


# ---------------------------------------------------------------------------
# A group's size
# ---------------------------------------------------------------------------


def test_a_group_withheld_for_its_size_withholds_its_siblings_in_every_statistic() -> None:
    # LU holds 5 records: the column's 105 less IE's 100 would give them back.
    histogram = _histogram_statistic(
        _histogram("IE", [40, 30, 20, 10]), _histogram("LU", [2, 1, 1, 1]), group_by="market"
    )
    quantile = _binned(
        _quantile("IE", 100, 1, 40, 70), _quantile("LU", 5, 1, 2, 3), group_by="market"
    )
    whole = _histogram_statistic(_histogram("", [42, 31, 21, 11]))
    statistics = (histogram, quantile, whole)
    decisions = _check(*statistics, total=105)
    assert _groups(decisions[0]) == {"IE": DIFFERENCING, "LU": SMALL}
    assert _groups(decisions[1]) == {"IE": DIFFERENCING, "LU": SMALL}
    assert _groups(decisions[2]) == {"": PUBLISHED}
    assert _cells(decisions[2]) == {"": (PUBLISHED,) * 4}
    _again(statistics, decisions, 105)


def test_a_small_group_a_null_key_leaves_out_withholds_its_groupby() -> None:
    # The 4 records with no market are in no group, and still the column's 104 less IE's 100.
    histogram = _histogram_statistic(
        _histogram("IE", [40, 30, 20, 10]),
        _histogram(NULL, [1, 1, 1, 1]),
        group_by="market",
        status={NULL: OFF_PARTITION},
    )
    (decision,) = _check(histogram, total=104)
    assert _groups(decision) == {"IE": DIFFERENCING, NULL: OFF_PARTITION}


def test_a_small_group_leaves_another_groupby_alone() -> None:
    edges = (0, 10, 20)
    market = _histogram_statistic(
        _histogram("IE", [60, 40]), _histogram("LU", [3, 2]), edges=edges, group_by="market"
    )
    channel = _histogram_statistic(
        _histogram("web", [33, 22]), _histogram("shop", [30, 20]), edges=edges, group_by="channel"
    )
    decisions = _check(market, channel, total=105)
    assert _groups(decisions[0]) == {"IE": DIFFERENCING, "LU": SMALL}
    assert _groups(decisions[1]) == {"web": PUBLISHED, "shop": PUBLISHED}
    assert _cells(decisions[1]) == {"web": (PUBLISHED,) * 2, "shop": (PUBLISHED,) * 2}


def test_a_column_of_too_few_records_publishes_no_group() -> None:
    (decision,) = _check(_histogram_statistic(_histogram("", [3, 2, 2, 1])), total=8)
    assert _groups(decision) == {"": SMALL}


# ---------------------------------------------------------------------------
# A level histogram, checked over its declared levels as over bins
# ---------------------------------------------------------------------------


def test_one_withheld_level_is_not_given_back_by_the_others() -> None:
    # DE holds 3 records; the group's 123 less the other levels' 120 would give them back.
    # FR, beside it, is withheld with it, so a reader knows only DE and FR together.
    statistic = _level_statistic(_levels("", [3, 40, 40, 40]))
    (decision,) = _check(statistic, total=123)
    assert _groups(decision) == {"": PUBLISHED}
    assert _cells(decision) == {"": (SMALL, DIFFERENCING, PUBLISHED, PUBLISHED)}
    _again((statistic,), (decision,), 123)


def test_a_level_histogram_by_a_groupby_gives_no_withheld_level_back_with_the_whole() -> None:
    whole = _level_statistic(_levels("", [30, 25, 20, 45]))
    by_tier = _level_statistic(
        _levels("gold", [26, 20, 15, 40]), _levels("base", [4, 5, 5, 5]), group_by="tier"
    )
    statistics = (whole, by_tier)
    decisions = _check(*statistics, total=120)
    published = {
        (key, level)
        for key, statuses in decisions[1].cell_status.items()
        for level, status in enumerate(statuses)
        if status == PUBLISHED
    }
    # The whole less gold would be base, 4 or 5 records a level: no gold level is shown
    # while the whole's is.
    assert not {key for key, _ in published} & {"base"}
    assert not published or all(
        decisions[0].cell_status[""][level] != PUBLISHED for _, level in published
    )
    _again(statistics, decisions, 120)


def test_a_level_histogram_over_other_levels_is_off_the_partition() -> None:
    first = _level_statistic(_levels("", [10, 10, 10, 10]))
    other = _level_statistic(_levels("", [20, 20]), levels=("FR", "GB"))
    decisions = _check(first, other, total=40)
    assert _groups(decisions[0]) == {"": PUBLISHED}
    assert _groups(decisions[1]) == {"": OFF_PARTITION}


# ---------------------------------------------------------------------------
# Zeros
# ---------------------------------------------------------------------------


def test_a_zero_is_protected_when_zeros_are_disclosive() -> None:
    histogram = _histogram_statistic(_histogram("", [12, 0, 12]), edges=(0, 10, 20, 30))
    (decision,) = _check(histogram, total=24, zeros=True)
    # The size less the other cells would give the zero back: the cell beside it goes too.
    assert _cells(decision) == {"": (PUBLISHED, SMALL, DIFFERENCING)}
    _again((histogram,), (decision,), 24, zeros=True)
    (shown,) = _check(histogram, total=24)
    assert _cells(shown) == {"": (PUBLISHED,) * 3}


def test_a_group_of_no_records_is_withheld_with_its_siblings_when_zeros_are_disclosive() -> None:
    # LU holds no record: the column's 40 less IE's 40 would say so.
    histogram = _histogram_statistic(
        _histogram("IE", [10, 10, 10, 10]), _histogram("LU", [0, 0, 0, 0]), group_by="market"
    )
    (decision,) = _check(histogram, total=40, zeros=True)
    assert _groups(decision) == {"IE": DIFFERENCING, "LU": SMALL}
    (shown,) = _check(histogram, total=40)
    assert _groups(shown) == {"IE": PUBLISHED, "LU": PUBLISHED}


def test_no_record_below_a_quantile_1_witness_is_a_zero_when_zeros_are_disclosive() -> None:
    # None below: no record lies between the range's start and the witness.
    lone = _ranked(_witnessed("", 40, 0, 0, 12), level="0.25")
    (decision,) = _check(lone, total=40, zeros=True)
    assert _groups(decision) == {"": SMALL}
    (shown,) = _check(lone, total=40)
    assert _groups(shown) == {"": PUBLISHED}


# ---------------------------------------------------------------------------
# Units: a table that names a unit column counts distinct units as well as records
# ---------------------------------------------------------------------------


def _distinct(unit_ids: Sequence[Optional[int]]) -> int:
    """The units a cell's records hold, from each record's unit id: a NULL is no unit."""
    return len(_distinct_units(unit_ids))


def _units_of(cells: Sequence[Sequence[Optional[int]]]) -> RowUnits:
    """A row's units from each partition cell's records, each given as its unit id or ``None``."""
    return RowUnits(
        size=_distinct([unit for cell in cells for unit in cell]),
        cells=tuple(_distinct(cell) for cell in cells),
    )


def _held(size: int, *cells: int, below: int = 0, above: int = 0) -> RowUnits:
    return RowUnits(size=size, cells=tuple(cells), below=below, above=above)


WHOLE = ("", "")
FOUR_CELLS = (0, 10, 20, 30, 40)


def test_the_partition_is_the_one_the_check_uses() -> None:
    fine = _histogram_statistic(_histogram("", [20, 20, 20, 20]))
    coarse = _histogram_statistic(_histogram("", [40, 40]), edges=(0, 20, 40))
    assert edge_partition((fine, coarse)) == (EDGES, ())
    assert edge_partition((coarse, fine)) == ((0, 20, 40), ())
    assert edge_partition((_binned(_quantile("", 80, 1, 20, 40), edges=(0, 20, 40, 60)),)) == (
        (0, 20, 40, 60),
        (),
    )
    assert edge_partition((_level_statistic(_levels("", [10, 10, 10, 10])),)) == (
        (0, 1, 2, 3, 4),
        LEVELS,
    )
    assert edge_partition((_ranked(_witnessed("", 40, 25, 17, 27)),)) == ((), ())


def test_a_histogram_cell_of_enough_records_and_too_few_units_is_withheld() -> None:
    histogram = _histogram_statistic(_histogram("", [20, 12, 20, 20]))
    (records,) = _check(histogram, total=72)
    assert _cells(records) == {"": (PUBLISHED,) * 4}
    held = {WHOLE: _held(40, 20, 3, 20, 20)}
    (decision,) = _check(histogram, total=72, units=held)
    assert _groups(decision) == {"": PUBLISHED}
    assert _cells(decision)[""][1] == SMALL
    # The size less the others' would give the 12 records back, so a neighbour goes too.
    assert _cells(decision)[""] == (PUBLISHED, SMALL, DIFFERENCING, PUBLISHED)
    _again((histogram,), (decision,), 72)


def test_a_cell_of_enough_units_is_published_as_a_cell_of_enough_records_is() -> None:
    histogram = _histogram_statistic(_histogram("", [20, 12, 20, 20]))
    held = {WHOLE: _held(40, 20, 10, 20, 20)}
    (decision,) = _check(histogram, total=72, units=held)
    assert _cells(decision) == {"": (PUBLISHED,) * 4}


def test_a_level_histogram_counts_units_per_level() -> None:
    statistic = _level_statistic(_levels("", [20, 20, 20, 20]))
    held = {WHOLE: _held(30, 20, 20, 6, 20)}
    (decision,) = _check(statistic, total=80, units=held)
    assert _cells(decision)[""][2] == SMALL


def test_a_group_of_forty_records_from_four_units_withholds_it_and_its_siblings() -> None:
    histogram = _histogram_statistic(
        _histogram("IE", [30, 30, 20, 20]), _histogram("LU", [10, 10, 10, 10]), group_by="market"
    )
    quantile = _binned(
        _quantile("IE", 100, 1, 30, 60), _quantile("LU", 40, 1, 10, 20), group_by="market"
    )
    held = {
        WHOLE: _held(60, 30, 30, 30, 30),
        ("market", "IE"): _held(50, 30, 30, 20, 20),
        ("market", "LU"): _held(4, 4, 4, 4, 4),
    }
    statistics = (histogram, quantile)
    records = _check(*statistics, total=140)
    assert _groups(records[0]) == {"IE": PUBLISHED, "LU": PUBLISHED}
    decisions = _check(*statistics, total=140, units=held)
    assert _groups(decisions[0]) == {"IE": DIFFERENCING, "LU": SMALL}
    assert _groups(decisions[1]) == {"IE": DIFFERENCING, "LU": SMALL}


def test_a_column_of_enough_records_and_too_few_units_publishes_no_group() -> None:
    histogram = _histogram_statistic(_histogram("", [20, 20, 20, 20]))
    held = {WHOLE: _held(4, 4, 4, 4, 4)}
    (decision,) = _check(histogram, total=80, units=held)
    assert _groups(decision) == {"": SMALL}


@pytest.mark.parametrize(
    "units, shown",
    [
        pytest.param((15, 15, 15), True, id="every cell holds enough units"),
        pytest.param((4, 15, 15), False, id="too few units below the bin"),
        pytest.param((15, 4, 15), False, id="too few units in the bin"),
        pytest.param((15, 15, 4), False, id="too few units above the bin"),
    ],
)
def test_a_quantile_2_shows_its_three_cells_only_where_each_holds_enough_units(
    units: Tuple[int, int, int], shown: bool
) -> None:
    statistic = _binned(_quantile("", 60, 1, 20, 40), edges=(0, 10, 20, 30))
    (records,) = _check(statistic, total=60)
    assert _groups(records) == {"": PUBLISHED}
    (decision,) = _check(statistic, total=60, units={WHOLE: _held(40, *units)})
    assert _groups(decision) == {"": PUBLISHED if shown else SMALL}


def test_a_quantile_2_cell_below_or_above_takes_the_units_of_what_lies_outside_the_partition() -> (
    None
):
    from flux_stats.edge_counts import _bin_units, _Units

    statistic = _binned(_quantile("", 70, 1, 25, 45), edges=(0, 10, 20, 30))
    group = statistic.groups[0]
    held = {WHOLE: _held(40, 4, 15, 4, below=9, above=11)}
    counted = _Units(held, {0: 0, 10: 1, 20: 2, 30: 3})
    # Below the bin: the first cell's 4 units or the 9 outside, whichever is more.
    assert _bin_units(statistic, group, WHOLE, counted) == (9, 15, 11)


def test_a_quantile_2_beside_its_cell_in_a_coarser_bin_counts_the_most_of_the_cells_it_spans() -> (
    None
):
    # The bin [10, 30) spans two partition cells of 12 and 12 units: 12, not 24.
    statistic = _binned(_quantile("", 70, 1, 20, 50), edges=(0, 10, 30, 40))
    fine = _histogram_statistic(_histogram("", [20, 15, 15, 20]))
    held = {WHOLE: _held(60, 20, 12, 12, 20)}
    decisions = _check(fine, statistic, total=70, units=held)
    assert _groups(decisions[1]) == {"": PUBLISHED}
    held = {WHOLE: _held(60, 20, 6, 7, 20)}
    decisions = _check(fine, statistic, total=70, units=held)
    assert _groups(decisions[1]) == {"": SMALL}


def test_a_coarser_bin_over_cells_of_six_and_seven_units_is_withheld_though_their_union_could_hold_ten() -> (
    None
):
    # Cells 1 and 2 hold 6 and 7 units: together they could hold 13, or as few as 7.
    # The bin counts the most of the two, so it is withheld although its 24 records pass.
    fine = _histogram_statistic(_histogram("", [20, 12, 12, 20]))
    coarse = _histogram_statistic(_histogram("", [20, 24, 20]), edges=(0, 10, 30, 40))
    held = {WHOLE: _held(30, 20, 6, 7, 20)}
    records_fine, records_coarse = _check(fine, coarse, total=64)
    assert _cells(records_coarse)[""][1] == PUBLISHED
    decisions = _check(fine, coarse, total=64, units=held)
    assert _cells(decisions[0])[""][1:3] == (SMALL, SMALL)
    assert _cells(decisions[1])[""][1] == SMALL
    # With 10 units in one of them the bin holds enough.
    held = {WHOLE: _held(30, 20, 6, 10, 20)}
    decisions = _check(fine, coarse, total=64, units=held)
    assert _cells(decisions[1])[""][1] == PUBLISHED


def test_a_cell_a_reader_forms_from_two_groups_counts_the_most_units_of_the_cells_it_spans() -> (
    None
):
    # F(10) = 30 and F(20) = 50 at level 0.4, and F(30) = 65 and F(40) = 85 at level 0.7:
    # the 15 records between 20 and 30 hold 4 units, though each group's own cells hold
    # enough. A reader forms them from the two, so the later group is withheld.
    statistics = (
        _binned(_quantile("", 100, 1, 30, 50), level="0.4", edges=FIVE_BINS),
        _binned(_quantile("", 100, 3, 65, 85), level="0.7", edges=FIVE_BINS),
    )
    decisions = _check(*statistics, total=100)
    assert [_groups(d)[""] for d in decisions] == [PUBLISHED, PUBLISHED]
    held = {WHOLE: _held(40, 20, 15, 4, 15, 12)}
    decisions = _check(*statistics, total=100, units=held)
    assert [_groups(d)[""] for d in decisions] == [PUBLISHED, DIFFERENCING]
    _again(statistics, decisions, 100)


def test_the_whole_less_the_other_groups_gives_no_cell_of_few_units_back() -> None:
    # GB's first cell, 15 records of 3 units, is withheld. The whole less IE would give it
    # back, so every count that would is withheld in turn, as for a cell of few records.
    edges = (0, 10, 20)
    whole = _histogram_statistic(_histogram("", [35, 30]), edges=edges)
    grouped = _histogram_statistic(
        _histogram("IE", [20, 20]), _histogram("GB", [15, 10]), edges=edges, group_by="market"
    )
    statistics = (whole, grouped)
    records = _check(*statistics, total=65)
    assert _cells(records[1]) == {"IE": (PUBLISHED,) * 2, "GB": (PUBLISHED,) * 2}
    held = {
        WHOLE: _held(30, 25, 25),
        ("market", "IE"): _held(22, 20, 20),
        ("market", "GB"): _held(11, 3, 10),
    }
    decisions = _check(*statistics, total=65, units=held)
    assert _cells(decisions[0]) == {"": (PUBLISHED, PUBLISHED)}
    assert _cells(decisions[1]) == {"IE": (DIFFERENCING, DIFFERENCING), "GB": (SMALL, DIFFERENCING)}
    _again(statistics, decisions, 65)


def test_a_quantile_1_cell_with_too_few_units_is_withheld() -> None:
    group = _witnessed("", 40, 25, 17, 27)
    # 17 records below, 10 holding the witness, 13 above.
    (records,) = _check(_ranked(group), total=40)
    assert _groups(records) == {"": PUBLISHED}
    held = {WHOLE: _held(30)}
    shown = {"": (12, 10, 12)}
    (decision,) = _check(_ranked(group, witness_units=shown), total=40, units=held)
    assert _groups(decision) == {"": PUBLISHED}
    for few in ((9, 10, 12), (12, 9, 12), (12, 10, 9)):
        (decision,) = _check(_ranked(group, witness_units={"": few}), total=40, units=held)
        assert _groups(decision) == {"": SMALL}


def test_a_quantile_1_at_an_end_of_its_records_has_no_units_there() -> None:
    group = _witnessed("", 40, 0, 0, 12)
    held = {WHOLE: _held(30)}
    statistic = _ranked(group, level="0.25", witness_units={"": (0, 10, 25)})
    (shown,) = _check(statistic, total=40, units=held)
    assert _groups(shown) == {"": PUBLISHED}
    (withheld,) = _check(statistic, total=40, zeros=True, units=held)
    assert _groups(withheld) == {"": SMALL}


def test_a_record_with_no_unit_counts_toward_its_cells_records_and_not_its_units() -> None:
    histogram = _histogram_statistic(_histogram("", [12, 12, 12, 12]))
    full = [list(range(1, 13))] * 4
    nine = [*full[:1], [*range(1, 10), None, None, None], *full[2:]]
    ten = [*full[:1], [*range(1, 11), None, None], *full[2:]]
    none = [*full[:1], [None] * 12, *full[2:]]
    for cells, shown in ((nine, SMALL), (ten, PUBLISHED), (none, SMALL)):
        (decision,) = _check(histogram, total=48, units={WHOLE: _units_of(cells)})
        assert _cells(decision)[""][1] == shown


def test_a_group_whose_records_have_no_unit_is_small_though_it_holds_enough_records() -> None:
    histogram = _histogram_statistic(
        _histogram("IE", [20, 20, 20, 20]), _histogram("LU", [10, 10, 10, 10]), group_by="market"
    )
    held = {
        WHOLE: _units_of([list(range(1, 31))] * 4),
        ("market", "IE"): _units_of([list(range(1, 21))] * 4),
        ("market", "LU"): _units_of([[None] * 10] * 4),
    }
    (decision,) = _check(histogram, total=120, units=held)
    assert _groups(decision) == {"IE": DIFFERENCING, "LU": SMALL}


def test_units_equal_to_records_decide_as_the_records_do_on_a_cell_of_each_kind() -> None:
    histogram = _histogram_statistic(
        _histogram("IE", [20, 20, 20, 20]), _histogram("GB", [12, 12, 12, 12]), group_by="market"
    )
    quantile = _binned(
        _quantile("IE", 80, 1, 20, 40), _quantile("GB", 48, 1, 12, 24), group_by="market"
    )
    held = {
        WHOLE: _held(128, 32, 32, 32, 32),
        ("market", "IE"): _held(80, 20, 20, 20, 20),
        ("market", "GB"): _held(48, 12, 12, 12, 12),
    }
    assert _check(histogram, quantile, total=128, units=held) == _check(
        histogram, quantile, total=128
    )


@pytest.mark.parametrize(
    "units, message",
    [
        pytest.param({}, "no units for row", id="the whole is missing"),
        pytest.param({WHOLE: _held(40, 20, 20, 20)}, "other cells than", id="too few cells"),
        pytest.param(
            {WHOLE: _held(40, 20, 20, 20, 20, 20)}, "other cells than", id="too many cells"
        ),
        pytest.param(
            {WHOLE: _held(-5, 20, 20, 20, 20)}, "its size are not a count", id="size below 0"
        ),
        pytest.param(
            {WHOLE: _held(40, 20, -5, 20, 20)}, "its cell 1 are not a count", id="cell below 0"
        ),
        pytest.param(
            {WHOLE: _held(40, 20, 20, 20, 20, below=-5)},
            "its below are not a count",
            id="below < 0",
        ),
        pytest.param(
            {WHOLE: RowUnits(size=40, cells=(20, 20.0, 20, 20))},  # type: ignore[arg-type]
            "its cell 1 are not a count",
            id="a float",
        ),
        pytest.param(
            {WHOLE: RowUnits(size=40, cells=(20, True, 20, 20))},
            "its cell 1 are not a count",
            id="a bool",
        ),
        pytest.param(
            {WHOLE: RowUnits(size="40", cells=(20, 20, 20, 20))},  # type: ignore[arg-type]
            "its size are not a count",
            id="a string",
        ),
        pytest.param(
            {WHOLE: _held(31337, 20, 20, 20, 20)}, "more units than records in its size", id="size"
        ),
        pytest.param(
            {WHOLE: _held(40, 20, 31337, 20, 20)},
            "more units in its cell 1 than",
            id="a cell over the row",
        ),
        pytest.param(
            {WHOLE: _held(40, 20, 20, 20, 20, above=31337)}, "more units in its above", id="above"
        ),
        pytest.param(
            {WHOLE: _held(40, 20, 20, 20, 20, below=31337)}, "more units in its below", id="below"
        ),
    ],
)
def test_units_that_cannot_describe_the_records_are_refused_without_a_count(
    units: Dict[Tuple[str, str], RowUnits], message: str
) -> None:
    histogram = _histogram_statistic(_histogram("", [20, 20, 20, 20]))
    with pytest.raises(ValueError, match=message) as refused:
        _check(histogram, total=80, units=units)
    assert "31337" not in str(refused.value) and "-5" not in str(refused.value)


def test_units_in_a_cell_that_outnumber_its_records_are_refused() -> None:
    histogram = _histogram_statistic(_histogram("", [20, 8, 20, 20]))
    with pytest.raises(ValueError, match="more units than records in cell 1") as refused:
        _check(histogram, total=68, units={WHOLE: _held(40, 20, 9, 20, 20)})
    assert "9" not in str(refused.value).replace("cell 1", "")


@pytest.mark.parametrize(
    "cells, message",
    [
        pytest.param((14, 14, 14), None, id="within its records"),
        pytest.param((21, 14, 14), "more units than records below its bin", id="below"),
        pytest.param((14, 21, 14), "more units than records its bin", id="in"),
        pytest.param((14, 14, 21), "more units than records above its bin", id="above"),
    ],
)
def test_a_quantile_2_group_whose_units_outnumber_its_records_is_refused(
    cells: Tuple[int, int, int], message: Optional[str]
) -> None:
    # The cells below, in and above the bin hold 20, 20 and 20 records, 21 units in all of
    # them in one: each cell here is a partition cell, so the count is the cell's.
    statistic = _binned(_quantile("", 60, 1, 20, 40), edges=(0, 10, 20, 30))
    units = {WHOLE: _held(40, *cells)}
    if message is None:
        (decision,) = _check(statistic, total=60, units=units)
        assert _groups(decision) == {"": PUBLISHED}
        return
    with pytest.raises(ValueError, match=message):
        _check(statistic, total=60, units=units)


def test_a_quantile_1_without_witness_units_is_refused_when_units_are_given() -> None:
    statistic = _ranked(_witnessed("", 40, 25, 17, 27))
    with pytest.raises(ValueError, match="no witness units"):
        _check(statistic, total=40, units={WHOLE: _held(30)})
    # No units given: nothing is read.
    (decision,) = _check(statistic, total=40)
    assert _groups(decision) == {"": PUBLISHED}


@pytest.mark.parametrize(
    "found, message",
    [
        pytest.param((12, 10), "not three counts", id="two counts"),
        pytest.param((12, -5, 12), "not three counts", id="a negative"),
        pytest.param((12, 10.0, 12), "not three counts", id="a float"),  # type: ignore[arg-type]
        pytest.param((18, 10, 12), "more units than records below its witness", id="below"),
        pytest.param((12, 11, 12), "more units than records holding it", id="holding"),
        pytest.param((12, 10, 14), "more units than records above it", id="above"),
        pytest.param(
            (12, 10, 31), "more units than records above it", id="above, more than the row"
        ),
    ],
)
def test_witness_units_that_cannot_be_true_are_refused(
    found: Tuple[int, ...], message: str
) -> None:
    statistic = _ranked(_witnessed("", 40, 25, 17, 27), witness_units={"": found})  # type: ignore[arg-type]
    with pytest.raises(ValueError, match=message) as refused:
        _check(statistic, total=40, units={WHOLE: _held(30)})
    assert "-5" not in str(refused.value)


def test_witness_units_beyond_the_rows_units_are_refused() -> None:
    statistic = _ranked(_witnessed("", 40, 25, 17, 27), witness_units={"": (12, 10, 12)})
    with pytest.raises(ValueError, match="than in the row"):
        _check(statistic, total=40, units={WHOLE: _held(11)})


def test_a_grouped_row_the_check_reasons_about_must_have_units() -> None:
    histogram = _histogram_statistic(
        _histogram("IE", [20, 20, 20, 20]), _histogram("GB", [10, 10, 10, 10]), group_by="market"
    )
    units = {
        WHOLE: _held(60, 30, 30, 30, 30),
        ("market", "IE"): _held(50, 20, 20, 20, 20),
    }
    with pytest.raises(ValueError, match="no units for row .*GB"):
        _check(histogram, total=120, units=units)


def test_units_outside_a_partition_of_levels_are_refused() -> None:
    statistic = _level_statistic(_levels("", [20, 20, 20, 20]))
    with pytest.raises(ValueError, match="no range to lie outside"):
        _check(statistic, total=80, units={WHOLE: _held(30, 20, 20, 20, 20, above=3)})
