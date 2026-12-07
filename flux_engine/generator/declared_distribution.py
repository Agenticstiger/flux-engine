# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The distribution a column's declarations describe, in exact arithmetic.

A column that a fidelity block declares is drawn from a family (SEAM-FIDELITY-SPEC section 1).
For two of them the declared parameters fix the whole distribution of the draw, and this module
says what it is, formed as the generator forms the draw:

* **categorical.** The levels a column draws from are the generator's own
  (:func:`~flux_engine.generator.rows._column_levels`): the declared weights, rendered once at a
  fixed number of places with their residue folded into the last level. Each level's share is the
  exact rational of that weight.
* **uniform and empirical.** A range, or the bins of a histogram with their weights, draw a grid
  point uniformly inside the range or inside the bin picked by the weights. The bin weights are the
  generator's own (:func:`~flux_engine.generator.rows._bin_levels`), and the grid of a range or a
  bin is the one the generator addresses (:func:`~flux_engine.generator.rows._grid_of`,
  :func:`~flux_engine.generator.rows._bin_top`).

The shares are the ones the weights describe. The 53-bit uniform a draw reads rounds each cumulative
share up to a multiple of ``2**-53``, a difference below ``2**-53`` in each share, and it is not
modelled here.

A range bound or a bin edge that is not a point of the column's own grid (an INT edge of 2.5, a
DECIMAL(8,2) edge of 2.505) is rounded onto the grid by the draw, so the declared points are not
the drawn ones and the column is left censored.

A bounded normal and a rate (a Poisson count, an exponential wait) have no exact rational mean or
cell share, a column drawn given another has a distribution that depends on the other column's, a
DATE or TIMESTAMP column is read in days or milliseconds, and an identifier or a column a rule,
a relationship or a projection decides is not drawn from its own declaration. :func:`declared_draw`
returns ``None`` for each, and the scorecard leaves their properties ``censored``.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, localcontext
from fractions import Fraction
from typing import Mapping, Optional, Tuple

from flux_engine.core.errors import FluxError
from flux_engine.generator import rows as _rows
from flux_engine.generator.families import ColumnType, Family, choose_family, classify_column
from flux_engine.generator.statistics import ColumnStatistics
from flux_engine.seam.contract import CompiledColumn, LogicalKind

__all__ = ["DeclaredDraw", "GridPiece", "declared_draw"]


@dataclass(frozen=True)
class GridPiece:
    """``weight`` of the draw, spread evenly over ``points`` grid points.

    The points run from ``low`` in steps of ``step``.
    """

    weight: Fraction
    low: Fraction
    step: Fraction
    points: int


@dataclass(frozen=True)
class DeclaredDraw:
    """What a column's declarations fix of its draw.

    ``levels`` is each level's share, for a categorical column (the level's own text: a string, a
    boolean's ``true`` or ``false``, or a number's decimal text). ``pieces`` is the draw of a
    numeric column as uniform pieces of grid points, which is every point a categorical numeric
    level is, and is empty for a string or boolean column.
    """

    levels: Optional[Mapping[str, Fraction]]
    pieces: Tuple[GridPiece, ...]


def _numeric(column: CompiledColumn) -> bool:
    return column.logical_type.kind in (LogicalKind.INT, LogicalKind.DECIMAL)


def _grid_piece(weight: Fraction, low: Decimal, high: Decimal, column: CompiledColumn) -> GridPiece:
    """The grid points ``[low, high]`` the generator addresses for *column*, as one piece."""
    unit = (
        _rows._grid_step(column) if column.logical_type.kind is LogicalKind.DECIMAL else Decimal(1)
    )
    low_units, step_units, points, exponent = _rows._grid_of(
        _rows._exact(low), _rows._exact(high), _rows._exact(unit)
    )
    scale = Fraction(10) ** exponent
    return GridPiece(
        weight=weight,
        low=Fraction(low_units) * scale,
        step=Fraction(step_units) * scale,
        points=points,
    )


def _on_grid(value: Decimal, column: CompiledColumn) -> bool:
    """Whether *value* is exactly a point of *column*'s own grid.

    A point is a whole number, or a multiple of ``10**-scale``.
    """
    unit = Fraction(
        _rows._grid_step(column) if column.logical_type.kind is LogicalKind.DECIMAL else 1
    )
    return (Fraction(value) / unit).denominator == 1


def _categorical(column: CompiledColumn, statistics: ColumnStatistics) -> Optional[DeclaredDraw]:
    with localcontext(_rows._KERNEL_CONTEXT):
        levels = _rows._column_levels(statistics)
        shares = {name: Fraction(weight) for name, weight in levels.items()}
        pieces: Tuple[GridPiece, ...] = ()
        if _numeric(column):
            built = []
            for name, share in sorted(shares.items()):
                if share <= 0:
                    continue
                value = Fraction(_rows._level_to_value(name, column))
                built.append(GridPiece(weight=share, low=value, step=Fraction(1), points=1))
            pieces = tuple(built)
    return DeclaredDraw(levels=shares, pieces=pieces)


def _uniform(column: CompiledColumn, statistics: ColumnStatistics) -> Optional[DeclaredDraw]:
    if not _numeric(column):
        return None
    if statistics.bins is not None:
        if statistics.bin_weights is None:
            return None
        table = _rows._bin_levels(tuple(statistics.bin_weights))
        if table is None:
            return None
        weights, positions = table
        edges = statistics.bins
        built = []
        with localcontext(_rows._KERNEL_CONTEXT):
            for key, weight in weights.items():
                share = Fraction(weight)
                if share <= 0:
                    continue
                index = positions[key]
                if not (_on_grid(edges[index], column) and _on_grid(edges[index + 1], column)):
                    return None
                top = _rows._bin_top(edges, index, _rows._grid_step(column))
                built.append(_grid_piece(share, edges[index], top, column))
        return DeclaredDraw(levels=None, pieces=tuple(built))
    if statistics.range_min is None or statistics.range_max is None:
        return None
    if not (_on_grid(statistics.range_min, column) and _on_grid(statistics.range_max, column)):
        return None
    piece = _grid_piece(Fraction(1), statistics.range_min, statistics.range_max, column)
    return DeclaredDraw(levels=None, pieces=(piece,))


def declared_draw(column: CompiledColumn, statistics: ColumnStatistics) -> Optional[DeclaredDraw]:
    """The distribution *statistics* describe for *column*, or ``None`` when they fix none exactly.

    The family is chosen as the generator chooses it
    (:func:`~flux_engine.generator.families.choose_family`).
    A column drawn given another, a DATE or TIMESTAMP column, an identifier, a bounded normal and a
    rate have no draw to return here (the module's docstring says why).
    """
    if (
        statistics.given is not None
        or statistics.given_columns is not None
        or statistics.given_link is not None
        or statistics.bin_weights_given is not None
        or statistics.level_weights_given is not None
        or column.declared_range is not None
    ):
        return None
    try:
        column_type = classify_column(column, statistics)
        family = choose_family(column, statistics, column_type)
        if column_type is ColumnType.IDENTIFIER or family is None:
            return None
        if family is Family.CATEGORICAL:
            return _categorical(column, statistics)
        if family is Family.UNIFORM_EMPIRICAL:
            return _uniform(column, statistics)
    except (FluxError, ArithmeticError, ValueError):
        return None
    return None
