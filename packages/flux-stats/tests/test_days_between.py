# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""``daysBetween``: the whole days from one DATE column to another (ADR 0046).

Everything here imports flux_stats and the standard library only, so it runs in the job that installs
this package alone.
"""

from __future__ import annotations

import copy
from typing import Any, Dict, List, Optional

import pytest

from flux_stats import definition_for_kind
from flux_stats.errors import FluxError
from flux_stats.fidelity import (
    DeclaredExpose,
    FidelityBlock,
    PropertyKind,
    definition_for_property,
    measure_group,
    parse_fidelity_block,
)

pytestmark = pytest.mark.unit

EXPOSE = DeclaredExpose(
    expose_id="orders",
    column_names=("ordered_on", "delivered_on", "market", "placed_at", "amount"),
    column_types={
        "ordered_on": "date",
        "delivered_on": "date",
        "market": "STRING",
        "placed_at": "TIMESTAMP",
        "amount": "INT",
    },
)

BINS = ["-1", "2", "5", "10", "30", "120"]

BLOCK: Dict[str, Any] = {
    "encoding": {"fractionalBits": 4, "rounding": "floor"},
    "records": {"min": 2, "max": 100},
    "columns": {
        "ordered_on": {"range": {"min": "2026-01-01", "max": "2026-12-31"}, "null": "exclude"},
        "delivered_on": {"range": {"min": "2026-01-01", "max": "2027-06-30"}, "null": "exclude"},
        "market": {"support": {"values": ["ie", "uk"]}, "maxCardinality": 2, "null": "fail"},
        "placed_at": {
            "range": {"min": "2026-01-01T00:00:00Z", "max": "2026-12-31T00:00:00Z"},
            "null": "exclude",
        },
        "amount": {"range": {"min": "0", "max": "500"}, "null": "exclude"},
    },
    "properties": [
        {
            "property": "daysBetween",
            "columns": ["ordered_on", "delivered_on"],
            "bins": BINS,
            "tolerance": {"type": "distance", "measure": "totalVariation", "max": "0.1"},
        }
    ],
    "budget": {"maxChecksPerState": 3, "maxStateAge": "P30D"},
    "failureAction": "withholdBundle",
}


def _block(**changes: Any) -> Dict[str, Any]:
    raw = copy.deepcopy(BLOCK)
    raw["properties"][0].update(changes)
    return raw


def _parse(raw: Dict[str, Any]) -> FidelityBlock:
    return parse_fidelity_block(raw, expose=EXPOSE)


def _refuses(raw: Dict[str, Any], code: str) -> None:
    with pytest.raises(FluxError) as caught:
        _parse(raw)
    assert caught.value.code.code == code, caught.value


def _gaps(
    block: FidelityBlock,
    rows: List[Dict[str, Any]],
    key: str = "all",
    indices: Optional[Any] = None,
) -> Any:
    declaration = block.properties[0]
    return measure_group(
        rows,
        list(range(len(rows))) if indices is None else indices,
        key,
        declaration,
        block.columns,
        block.grid,
    )


def _row(start: str, end: Optional[str], market: str = "ie") -> Dict[str, Any]:
    return {"ordered_on": start, "delivered_on": end, "market": market}


# ---------------------------------------------------------------------------
# The declaration
# ---------------------------------------------------------------------------


def test_a_days_between_property_parses_with_its_pair_in_order() -> None:
    declaration = _parse(_block()).properties[0]
    assert declaration.kind is PropertyKind.DAYS_BETWEEN
    assert declaration.columns == ("ordered_on", "delivered_on")
    assert [int(edge) for edge in declaration.bins] == [-1, 2, 5, 10, 30, 120]
    assert declaration.property_id == "000:daysBetween:ordered_on+delivered_on"


def test_it_may_be_grouped_by_a_support_column() -> None:
    declaration = _parse(_block(groupBy="market")).properties[0]
    assert declaration.group_by == "market"
    assert declaration.property_id.endswith("@market")


def test_it_names_exactly_two_distinct_columns() -> None:
    _refuses(_block(columns=["ordered_on"]), "FLX-5030")
    _refuses(_block(columns=["ordered_on", "ordered_on"]), "FLX-5030")
    _refuses(_block(columns=["ordered_on", "delivered_on", "ordered_on"]), "FLX-5030")
    raw = _block()
    del raw["properties"][0]["columns"]
    raw["properties"][0]["column"] = "ordered_on"
    _refuses(raw, "FLX-5030")


def test_a_timestamp_or_a_number_column_is_refused() -> None:
    _refuses(_block(columns=["ordered_on", "placed_at"]), "FLX-5030")
    _refuses(_block(columns=["placed_at", "delivered_on"]), "FLX-5030")
    _refuses(_block(columns=["ordered_on", "amount"]), "FLX-5030")


def test_a_column_that_is_not_declared_is_refused_and_so_is_a_support_column() -> None:
    raw = _block()
    del raw["columns"]["delivered_on"]
    _refuses(raw, "FLX-5034")
    _refuses(_block(columns=["ordered_on", "market"]), "FLX-5030")


def test_the_bins_are_needed_whole_days_at_least_two_and_increasing() -> None:
    raw = _block()
    del raw["properties"][0]["bins"]
    _refuses(raw, "FLX-5034")
    _refuses(_block(bins=["5"]), "FLX-5032")
    _refuses(_block(bins=["0", "5", "5", "9"]), "FLX-5032")
    _refuses(_block(bins=["0", "9", "5"]), "FLX-5032")
    _refuses(_block(bins=["0", "2.5", "9"]), "FLX-5032")
    _refuses(_block(bins=["2026-01-01", "2026-02-01"]), "FLX-5032")


def test_the_bins_need_not_equal_a_range_derived_from_the_columns() -> None:
    declaration = _parse(_block(bins=["3", "4"])).properties[0]
    assert [int(edge) for edge in declaration.bins] == [3, 4]


def test_only_a_distance_tolerance_is_read() -> None:
    _refuses(_block(tolerance={"type": "absolute", "value": "0.1"}), "FLX-5030")
    _refuses(_block(tolerance={"type": "count", "max": 1}), "FLX-5030")
    raw = _block()
    del raw["properties"][0]["tolerance"]
    _refuses(raw, "FLX-5034")


def test_the_group_by_is_a_support_column_other_than_the_pair() -> None:
    _refuses(_block(groupBy="ordered_on"), "FLX-5030")
    _refuses(_block(groupBy="delivered_on"), "FLX-5030")
    _refuses(
        _block(groupByBins={"column": "ordered_on", "bins": ["2026-01-01", "2026-12-31"]}),
        "FLX-5030",
    )


def test_the_keys_of_other_kinds_are_refused() -> None:
    _refuses(_block(level="0.5"), "FLX-5030")
    _refuses(_block(minVariance="1"), "FLX-5030")
    _refuses(_block(measure="kendall"), "FLX-5030")


# ---------------------------------------------------------------------------
# The statistic
# ---------------------------------------------------------------------------


def test_the_kind_has_one_registered_definition_spelled_as_a_histogram() -> None:
    entry = definition_for_kind("daysBetween")
    assert entry.identifier == "daysBetween/1"
    assert (entry.on_grid, entry.cell_table, entry.binned) == (False, True, False)
    declaration = _parse(_block()).properties[0]
    assert definition_for_property(declaration) is entry
    group = entry.measure("", [0, 3, 3], _parameters([-1, 2, 5]))
    assert entry.spell(group) == {"binCounts": [1, 2]}


def _parameters(edges: List[int]) -> Any:
    from flux_stats import Parameters

    return Parameters(edges=tuple(edges))


def test_a_gap_is_the_whole_days_from_start_to_end_binned_half_open_and_the_last_closed() -> None:
    block = _parse(_block())
    rows = [
        _row("2026-03-01", "2026-03-01"),  # 0 days: bin [-1, 2)
        _row("2026-03-01", "2026-02-28"),  # -1 day: the first edge belongs to the first bin
        _row("2026-03-01", "2026-03-03"),  # 2 days: the lower edge belongs to its own bin
        _row("2026-03-01", "2026-03-06"),  # 5 days: [5, 10)
        _row("2026-03-01", "2026-03-10"),  # 9 days: [5, 10)
        _row("2026-03-01", "2026-03-11"),  # 10 days: [10, 30)
        _row("2026-03-01", "2026-03-31"),  # 30 days: [30, 120]
        _row("2026-03-01", "2026-06-29"),  # 120 days: the last bin holds its upper edge
    ]
    group = _gaps(block, rows)
    assert group.k == 8
    assert group.bin_counts == (2, 1, 2, 1, 2)


def test_a_negative_gap_inside_the_bins_is_counted_and_one_below_them_is_refused() -> None:
    block = _parse(_block(bins=["-30", "0", "30"]))
    group = _gaps(block, [_row("2026-03-10", "2026-03-01"), _row("2026-03-10", "2026-03-20")])
    assert group.bin_counts == (1, 1)
    with pytest.raises(FluxError) as caught:
        _gaps(block, [_row("2026-03-10", "2026-01-01")])  # -68 days
    assert caught.value.code.code == "FLX-5005"
    with pytest.raises(FluxError) as caught:
        _gaps(block, [_row("2026-01-01", "2026-12-31")])  # 364 days
    assert caught.value.code.code == "FLX-5005"
    assert "2026" not in str(caught.value)


def test_a_record_with_a_null_half_is_dropped_under_exclude_and_refused_under_fail() -> None:
    block = _parse(_block())
    rows = [
        _row("2026-03-01", "2026-03-04"),
        _row("2026-03-01", None),
        _row("2026-03-01", "2026-03-20"),
    ]
    group = _gaps(block, rows)
    assert (group.k, group.bin_counts) == (2, (0, 1, 0, 1, 0))
    raw = _block()
    raw["columns"]["delivered_on"]["null"] = "fail"
    with pytest.raises(FluxError) as caught:
        _gaps(_parse(raw), rows)
    assert caught.value.code.code == "FLX-5005"
    # Either half is read: a null start under fail is refused though the end is known.
    raw = _block()
    raw["columns"]["ordered_on"]["null"] = "fail"
    with pytest.raises(FluxError):
        _gaps(_parse(raw), [{"ordered_on": None, "delivered_on": "2026-03-04", "market": "ie"}])


def test_a_day_count_that_is_not_whole_is_refused_and_a_number_of_days_is_read() -> None:
    block = _parse(_block())
    whole = _gaps(block, [{"ordered_on": 20454, "delivered_on": 20459, "market": "ie"}])
    assert whole.bin_counts == (0, 0, 1, 0, 0)
    with pytest.raises(FluxError) as caught:
        _gaps(block, [{"ordered_on": 20454, "delivered_on": "20459.5", "market": "ie"}])
    assert caught.value.code.code == "FLX-5005"


def test_a_value_outside_a_columns_declared_range_is_refused() -> None:
    block = _parse(_block())
    with pytest.raises(FluxError) as caught:
        _gaps(block, [_row("2025-12-31", "2026-01-05")])
    assert caught.value.code.code == "FLX-5005"
    with pytest.raises(FluxError):
        _gaps(block, [_row("2026-03-01", "not a date")])


def test_a_group_counts_only_its_own_records() -> None:
    block = _parse(_block(groupBy="market"))
    rows = [
        _row("2026-03-01", "2026-03-02", "ie"),
        _row("2026-03-01", "2026-03-20", "uk"),
        _row("2026-03-01", "2026-03-21", "uk"),
    ]
    ie = _gaps(block, rows, "ie", [0])
    uk = _gaps(block, rows, "uk", [1, 2])
    assert (ie.k, ie.bin_counts) == (1, (1, 0, 0, 0, 0))
    assert (uk.k, uk.bin_counts) == (2, (0, 0, 0, 2, 0))


def test_the_order_of_the_records_does_not_move_the_counts() -> None:
    block = _parse(_block())
    rows = [_row("2026-03-01", f"2026-03-{day:02d}") for day in (2, 9, 20, 4, 15, 30)]
    forward = _gaps(block, rows)
    backward = _gaps(block, list(reversed(rows)))
    assert forward == backward


def test_a_group_by_that_names_a_column_of_a_linked_row_is_refused() -> None:
    raw = _block(groupBy="region.name")
    raw["columns"]["region.name"] = {
        "support": {"values": ["north", "south"]},
        "maxCardinality": 2,
        "null": "fail",
    }
    expose = DeclaredExpose(
        expose_id="orders",
        column_names=EXPOSE.column_names,
        column_types=EXPOSE.column_types,
        relationship_names=("region",),
    )
    with pytest.raises(FluxError) as caught:
        parse_fidelity_block(raw, expose=expose)
    assert caught.value.code.code == "FLX-5030"


def test_a_date_cell_that_is_not_a_whole_day_is_refused_though_the_gap_is_whole() -> None:
    block = _parse(_block())
    with pytest.raises(FluxError) as caught:
        _gaps(block, [{"ordered_on": "20454.5", "delivered_on": "20459.5", "market": "ie"}])
    assert caught.value.code.code == "FLX-5005"


def test_a_range_written_as_instants_is_not_a_date_range() -> None:
    raw = _block()
    raw["columns"]["delivered_on"] = {
        "range": {"min": "2026-01-01T00:00:00Z", "max": "2027-06-30T00:00:00Z"},
        "null": "exclude",
    }
    _refuses(raw, "FLX-5030")
