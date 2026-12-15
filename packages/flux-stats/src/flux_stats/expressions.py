# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The value of a relationship expression, and the bin it falls in (ADR 0011, step 3).

A relationship's **expression** is a child column less a parent column
(``difference``) or a child column divided by one (``ratio``), read on the rows
of the relationship's join (SEAM-FIDELITY-SPEC section 2, ``relationships``).
Its value is the exact difference or quotient, put on the block's grid as any
number is (KERNEL-SPEC section 12: floor toward minus infinity), and counted on
declared bins as a ``marginalHistogram`` counts a column. This module is those
two steps and nothing else, so a profiler and the fidelity check form one value
and one bin:

* :func:`expression_value` is the exact value put on the grid;
* :func:`expression_bin` is the bin that value falls in, by the rule
  :func:`flux_stats.definitions.bin_index` gives a ``marginalHistogram``.

Both return ``None`` for a row the table leaves out: an operand that is
``None``, a ratio whose divisor is zero, a value outside the bins. They never
raise for such a row, because leaving it out is the specification's rule and
the caller counts it (the joined-row check needs the count).
"""

from __future__ import annotations

from fractions import Fraction
from typing import Any, Optional, Sequence, Tuple

from flux_stats.definitions import bin_index
from flux_stats.fixedpoint import Grid
from flux_stats.reading import exact

__all__ = [
    "DIFFERENCE",
    "EXPRESSION_FORMS",
    "RATIO",
    "encoded_edges",
    "expression_bin",
    "expression_value",
]

#: A column less a parent column.
DIFFERENCE = "difference"

#: A column divided by a parent column.
RATIO = "ratio"

#: The two forms an expression has, in the order the specification names them.
EXPRESSION_FORMS: Tuple[str, str] = (DIFFERENCE, RATIO)


def _operand(value: Any, subject: str) -> Fraction:
    """One operand as the exact rational it is.

    The reader yields a number as a ``Fraction`` (:func:`flux_stats.reading.read_exact`)
    and a timestamp as its integer milliseconds, so those are taken as they are.
    An ``int`` or a ``Decimal`` is read by :func:`flux_stats.reading.exact`, which
    refuses (``FLX-5005``) a ``bool``, a ``float`` and a number too long to write
    out. A ``Fraction`` is not read again: the reader has already bounded it.
    """
    if isinstance(value, Fraction):
        return value
    return exact(value, subject)


def expression_value(form: str, column_value: Any, parent_value: Any, grid: Grid) -> Optional[int]:
    """The value of one joined row's expression, put on *grid*; ``None`` when it has none.

    *form* is ``"difference"`` (``column_value - parent_value``) or ``"ratio"``
    (``column_value / parent_value``). The result is the exact difference or
    quotient floored onto the grid (:meth:`~flux_stats.fixedpoint.Grid.quantise`), so a
    negative value rounds toward minus infinity as every number does. A timestamp
    is its integer milliseconds, so the difference of two is in milliseconds.

    ``None`` is returned, not raised, when an operand is ``None`` or when a ratio's
    divisor is zero: the joined row is left out of the expression's table.
    A *form* that is neither is a ``ValueError``, since the grammar has already
    refused it in a declaration; an operand that is not an exact number is refused
    (``FLX-5005``).
    """
    if form not in EXPRESSION_FORMS:
        raise ValueError(f"an expression is a {DIFFERENCE} or a {RATIO}, not {form!r}")
    if column_value is None or parent_value is None:
        return None
    column = _operand(column_value, f"{form} column operand")
    parent = _operand(parent_value, f"{form} parent operand")
    if form == DIFFERENCE:
        return grid.quantise(column - parent, subject=f"{form} value")
    if parent == 0:
        return None
    return grid.quantise(column / parent, subject=f"{form} value")


def encoded_edges(bins: Sequence[Fraction], grid: Grid) -> Tuple[int, ...]:
    """A declaration's bin edges as grid values, which is what :func:`expression_bin` reads.

    The edges of a declared expression lie on the grid (the grammar refuses one that
    does not), so each is exactly the grid value a ``marginalHistogram`` compares with.
    """
    return tuple(grid.quantise(edge, subject="bin edge") for edge in bins)


def expression_bin(value: Optional[int], edges: Sequence[int]) -> Optional[int]:
    """The bin of *edges* that grid value *value* falls in; ``None`` when it falls in none.

    *edges* are the declared bins on the grid (:func:`encoded_edges`), strictly
    increasing and at least two. A bin is closed on the left and open on the right,
    except the last, which is closed on the right too, as a ``marginalHistogram``
    bins a value (:func:`flux_stats.definitions.bin_index`). A value below the first
    edge or above the last lies outside every bin, and so does ``None``, which is
    the value of a row that has none. Fewer than two edges is a ``ValueError``.
    """
    if len(edges) < 2:
        raise ValueError("an expression's bins need at least two edges")
    if value is None or value < edges[0] or value > edges[-1]:
        return None
    return bin_index(value, edges)
