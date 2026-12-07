# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""A declared distribution is formed only where its bounds are points of the column's own grid.

The world is a gym log whose minutes are whole numbers and whose fee has two places. A range
bound or a bin edge between two grid points is rounded onto the grid by the draw, so the points
the declaration names are not the ones drawn and the column is left censored.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Optional, Tuple

import pytest

from flux_engine.generator.declared_distribution import declared_draw
from flux_engine.generator.statistics import ColumnStatistics
from flux_engine.seam.contract import CompiledColumn, LogicalKind, LogicalType

_MINUTES = CompiledColumn(
    name="minutes", logical_type=LogicalType(LogicalKind.INT), required=True, declared_type="INT"
)
_FEE = CompiledColumn(
    name="fee",
    logical_type=LogicalType(LogicalKind.DECIMAL, precision=8, scale=2),
    required=True,
    declared_type="DECIMAL(8,2)",
)


def _bins(column: CompiledColumn, edges: Tuple[str, ...]) -> ColumnStatistics:
    count = len(edges) - 1
    return ColumnStatistics(
        column=column.name,
        bins=tuple(Decimal(edge) for edge in edges),
        bin_weights=tuple(Decimal(1) / count for _ in range(count)),
    )


def _range(column: CompiledColumn, low: str, high: str) -> ColumnStatistics:
    return ColumnStatistics(
        column=column.name, range_min=Decimal(low), range_max=Decimal(high), family="uniform"
    )


@pytest.mark.parametrize(
    ("column", "statistics"),
    [
        (_MINUTES, _bins(_MINUTES, ("0", "2.5", "5"))),
        (_MINUTES, _range(_MINUTES, "0.5", "9")),
        (_MINUTES, _range(_MINUTES, "0", "9.5")),
        (_FEE, _bins(_FEE, ("0", "2.505", "5"))),
        (_FEE, _range(_FEE, "0.001", "9")),
    ],
    ids=["int-edge", "int-range-min", "int-range-max", "decimal-edge", "decimal-range-min"],
)
def test_a_bound_off_the_columns_grid_leaves_the_column_censored(
    column: CompiledColumn, statistics: ColumnStatistics
) -> None:
    assert declared_draw(column, statistics) is None


@pytest.mark.parametrize(
    ("column", "statistics"),
    [
        (_MINUTES, _bins(_MINUTES, ("0", "5", "10"))),
        (_MINUTES, _range(_MINUTES, "0", "9")),
        (_FEE, _bins(_FEE, ("0", "2.50", "5"))),
        (_FEE, _range(_FEE, "0.25", "9")),
    ],
    ids=["int-bins", "int-range", "decimal-bins", "decimal-range"],
)
def test_bounds_on_the_columns_grid_are_scored(
    column: CompiledColumn, statistics: ColumnStatistics
) -> None:
    draw: Optional[object] = declared_draw(column, statistics)
    assert draw is not None
