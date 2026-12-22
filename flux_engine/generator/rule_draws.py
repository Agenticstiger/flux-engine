# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The value a bounds form draws inside its interval (EXPR-SPEC-2 section 6).

A ``check`` of bounds form whose FLUX setting names its column ``c`` draws ``c`` inside the
interval the row's comparisons leave. This module is the arithmetic of that draw and nothing
else: it holds no stream of its own and no row. The caller opens the rule's stream at the
position of the value (position 1 of ``<row path> + ("rule", R)``, EXPR-SPEC-2 section 7) and
passes it in with the interval, in integer units of the column's grain.

The grain
    A :class:`Grain` says what one unit is: ``1`` for an integer, ``10**-scale`` for a decimal at
    its declared scale, a day for a date and a millisecond for a timestamp. A strict comparison
    moves its bound one unit, and the draw is over whole units, so it is always a value the
    column holds.

How the value is drawn (``v`` is the number of sampler calls it takes)
    ``distribution`` (``v = 1``)
        The one-uniform draw of :mod:`flux_engine.generator.relative_draw`, used as it is.
    ``uniform`` (``v = 1``)
        One ``bounded`` draw over the interval, cut at the column's declared range when it has
        one: the column declares a uniform range, or declares nothing.
    ``bins`` (``v = 2``)
        A ``categorical`` over the declared bins, each weighted by its weight times its share of
        values inside the interval, then one ``bounded`` draw inside the chosen bin.
    ``levels`` (``v = 1``)
        A ``categorical`` over the declared levels that lie inside the interval.
    ``normal`` (``v = 1``)
        The declared bounded normal, truncated to the interval: one uniform through its inverse
        CDF (:func:`flux_engine.core.rng.truncated_normal`).

    A row whose interval holds no value the declaration weighs cannot hold: the draw is ``None``.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import date
from decimal import Decimal, localcontext
from fractions import Fraction
from typing import TYPE_CHECKING, Any, Dict, List, Mapping, Optional, Tuple, Union

from flux_engine.core.rng import (
    DrawStream,
    bounded_uint,
    categorical,
    kernel_context,
    truncated_normal,
    uniform53,
)
from flux_engine.expr2.errors import FLX_6205, FLX_6210, Expr2Error
from flux_engine.expr2.types import ColumnType, Kind
from flux_engine.generator.dates import TIMESTAMP_MAX_MS, TIMESTAMP_MIN_MS
from flux_engine.generator.families import Family
from flux_engine.generator.relative_draw import RelativeDistribution, Space, plan_relative
from flux_engine.generator.statistics import DATE_EPOCH_ORDINAL

if TYPE_CHECKING:
    from flux_engine.generator.rows import ColumnPlan

__all__ = [
    "KIND_BINS",
    "KIND_DISTRIBUTION",
    "KIND_LEVELS",
    "KIND_NORMAL",
    "KIND_UNIFORM",
    "Grain",
    "ValueDraw",
    "compile_value_draw",
    "draw_value",
    "grain_of",
]

KIND_DISTRIBUTION = "distribution"
KIND_UNIFORM = "uniform"
KIND_BINS = "bins"
KIND_LEVELS = "levels"
KIND_NORMAL = "normal"

#: The sampler calls a value of each kind takes (``v`` of EXPR-SPEC-2 section 7).
_CALLS = {
    KIND_DISTRIBUTION: 1,
    KIND_UNIFORM: 1,
    KIND_BINS: 2,
    KIND_LEVELS: 1,
    KIND_NORMAL: 1,
}

#: The width of a bin's key, as :mod:`flux_engine.generator.rows` keys a histogram's bins.
_BIN_KEY_WIDTH = 6

_Units = Union[int, Fraction]


@dataclass(frozen=True)
class Grain:
    """What one unit of a column is, and which units it holds.

    ``kind`` is ``number``, ``date`` or ``timestamp``. A number is ``units * 10**-scale`` (an
    integer has scale zero), a date is ``date.toordinal()`` days and a timestamp is epoch
    milliseconds. ``domain`` is the inclusive units the column's type holds.
    """

    kind: str
    scale: int
    domain: Tuple[int, int]

    def units(self, value: Any) -> _Units:
        """*value*, as a text of the rule reads it, in units (a fraction of one for a number off the grain)."""
        if self.kind == "number":
            return Fraction(value) * 10**self.scale
        if self.kind == "date":
            return int(value.toordinal())
        return int(value)

    def written(self, units: int) -> Any:
        """The value of *units* as a text of the rule reads it: a fraction for a number, else the column's own class."""
        if self.kind == "number":
            return Fraction(units, 10**self.scale)
        if self.kind == "date":
            return date.fromordinal(units)
        return units

    def units_of_written(self, value: Any) -> Optional[int]:
        """The whole units a written value holds, or ``None`` for a number that is off the grain."""
        found = self.units(value)
        if isinstance(found, Fraction):
            return found.numerator if found.denominator == 1 else None
        return found

    def lower(self, value: Decimal) -> int:
        """The first unit at or above a declared statistic (a range or a bin edge)."""
        return math.ceil(self._declared(value))

    def upper(self, value: Decimal) -> int:
        """The last unit at or below a declared statistic."""
        return math.floor(self._declared(value))

    def _declared(self, value: Decimal) -> Fraction:
        # A date's statistics count epoch days, a timestamp's epoch milliseconds, a number's its own value.
        found = Fraction(value)
        if self.kind == "number":
            return found * 10**self.scale
        return found + DATE_EPOCH_ORDINAL if self.kind == "date" else found

    def space(self) -> Space:
        """The values of the column, for :func:`~flux_engine.generator.relative_draw.plan_relative`."""
        if self.kind == "date":
            return Space("date")
        return Space("number", exponent=-self.scale, domain=self.domain)


def grain_of(column: ColumnType) -> Optional[Grain]:
    """The grain of *column*, or ``None`` for a column a bounds form does not generate.

    A bounds form generates an integer, a decimal at its declared scale, a date or a timestamp: not
    a float, a decimal with no declared scale or precision, a string or a bool.
    """
    kind = column.kind
    if kind is Kind.NUMBER:
        if column.is_float or column.scale is None:
            return None
        if column.integer_range is not None:
            return Grain("number", 0, column.integer_range)
        if column.precision is None:
            return None
        bound = 10**column.precision - 1
        return Grain("number", column.scale, (-bound, bound))
    if kind is Kind.DATE:
        return Grain("date", 0, (date.min.toordinal(), date.max.toordinal()))
    if kind in (Kind.TIMESTAMP, Kind.TIMESTAMPTZ):
        return Grain("timestamp", 0, (TIMESTAMP_MIN_MS, TIMESTAMP_MAX_MS))
    return None


@dataclass(frozen=True)
class ValueDraw:
    """One bounds form's value draw, worked out once per plan from the column's declared statistics."""

    kind: str
    grain: Grain
    #: The sampler calls the value takes, ``v`` of EXPR-SPEC-2 section 7.
    calls: int
    #: The column's declared range in units, for ``uniform`` and ``normal``.
    declared: Optional[Tuple[int, int]] = None
    #: Each bin of ``bins`` that has weight: its index, weight and first and last unit.
    bins: Tuple[Tuple[int, Fraction, int, int], ...] = ()
    #: Each level of ``levels`` that is a value of the column: its text, weight and units.
    levels: Tuple[Tuple[str, Fraction, int], ...] = ()
    #: The mean and standard deviation of ``normal``.
    normal: Optional[Tuple[Decimal, Decimal]] = None
    #: The histogram and form of ``distribution``.
    distribution: Optional[RelativeDistribution] = None
    form: str = ""


def _refuse_family(rule_id: str, column: str, what: str) -> Expr2Error:
    return Expr2Error(
        FLX_6210,
        f"rule {rule_id!r} generates {column!r}, which is drawn as {what}; this version draws a "
        "bounds form from a categorical, a histogram, a uniform range, a bounded normal or a "
        "declared distribution",
    )


def compile_value_draw(
    rule_id: str,
    column: str,
    plan: "ColumnPlan",
    grain: Grain,
    *,
    distribution: Optional[Tuple[RelativeDistribution, str]],
    closed: bool,
) -> ValueDraw:
    """The value draw of a bounds form that generates *column*, or the refusal it earns.

    *distribution* is the rule's ``distribution`` setting with its form, which replaces the
    column's own statistics. Otherwise the draw follows the column's declared statistics: levels,
    bins, a uniform range or a bounded normal. A column that declares nothing is drawn uniformly
    over the interval, which needs both ends (*closed*): an interval open on one side with nothing
    declared is ``FLX-6205``. Any other family is ``FLX-6210``, naming it.
    """
    # A column drawn jointly with others keeps its draw: a rule that overwrote it would break
    # the copula or the allocation, whatever the rule's value is drawn from.
    if plan.copula is not None or plan.allocated_rows is not None:
        raise _refuse_family(
            rule_id,
            column,
            "part of a copula" if plan.copula is not None else "an exact allocation",
        )
    if distribution is not None:
        return ValueDraw(
            KIND_DISTRIBUTION,
            grain,
            1,
            distribution=distribution[0],
            form=distribution[1],
        )
    statistics = plan.statistics
    family = plan.family
    if family is None or plan.defaulted:
        if not closed:
            raise Expr2Error(
                FLX_6205,
                f"rule {rule_id!r} bounds {column!r} on one side only, and the column declares no "
                "range, bins or levels that would close the other; declare one, or give the rule "
                "a bound on each side",
            )
        return ValueDraw(KIND_UNIFORM, grain, _CALLS[KIND_UNIFORM])
    if family is Family.CATEGORICAL:
        return _levels(rule_id, column, plan, grain)
    if family is Family.UNIFORM_EMPIRICAL:
        if statistics.bins is not None:
            return _bins(rule_id, column, plan, grain)
        return ValueDraw(KIND_UNIFORM, grain, _CALLS[KIND_UNIFORM], declared=_declared(plan, grain))
    if family is Family.BOUNDED_NORMAL:
        return _normal(plan, grain)
    raise _refuse_family(rule_id, column, f"the {family.value} family")


def _declared(plan: "ColumnPlan", grain: Grain) -> Tuple[int, int]:
    statistics = plan.statistics
    assert statistics.range_min is not None and statistics.range_max is not None
    return grain.lower(statistics.range_min), grain.upper(statistics.range_max)


def _bins(rule_id: str, column: str, plan: "ColumnPlan", grain: Grain) -> ValueDraw:
    statistics = plan.statistics
    edges = statistics.bins or ()
    weights = statistics.bin_weights or ()
    found: List[Tuple[int, Fraction, int, int]] = []
    for index, weight in enumerate(weights):
        if weight <= 0:
            continue
        first = grain.lower(edges[index])
        # A bin is half-open, its top one unit below the next edge, except the last, which is closed.
        last = (
            grain.upper(edges[index + 1])
            if index == len(edges) - 2
            else grain.lower(edges[index + 1]) - 1
        )
        found.append((index, Fraction(weight), first, max(first, last)))
    return ValueDraw(KIND_BINS, grain, _CALLS[KIND_BINS], bins=tuple(found))


def _levels(rule_id: str, column: str, plan: "ColumnPlan", grain: Grain) -> ValueDraw:
    from flux_engine.generator import rows as _rows

    found: List[Tuple[str, Fraction, int]] = []
    with localcontext(_rows._KERNEL_CONTEXT):
        for level, weight in _rows._column_levels(plan.statistics).items():
            units = grain.units_of_written(_rows._level_to_value(level, plan.column))
            if units is not None and weight > 0:
                found.append((level, Fraction(weight), units))
    return ValueDraw(KIND_LEVELS, grain, _CALLS[KIND_LEVELS], levels=tuple(found))


def _normal(plan: "ColumnPlan", grain: Grain) -> ValueDraw:
    from flux_engine.generator import rows as _rows

    statistics = plan.statistics
    low, high = statistics.range_min, statistics.range_max
    assert low is not None and high is not None  # a bounded normal declares a range
    with localcontext(_rows._KERNEL_CONTEXT):
        mean = statistics.mean if statistics.mean is not None else (low + high) / 2
        stddev = (
            statistics.stddev
            if statistics.stddev is not None
            else (high - low) / Decimal(_rows._RANGE_SIGMAS)
        )
    return ValueDraw(
        KIND_NORMAL,
        grain,
        _CALLS[KIND_NORMAL],
        declared=_declared(plan, grain),
        normal=(mean, stddev),
    )


def _levels_of(shares: Mapping[str, Fraction]) -> Mapping[str, Decimal]:
    """*shares* as the weights of a ``categorical``, summing to one: exact shares rendered once, the residue folded."""
    from flux_engine.generator import rows as _rows

    total = sum(shares.values(), Fraction(0))
    rendered = {key: _rows._fraction_as_decimal(share / total) for key, share in shares.items()}
    with localcontext(_rows._KERNEL_CONTEXT):
        return _rows._renormalised(rendered)


def _exact(units: int, scale: int) -> Decimal:
    """``units * 10**-scale`` as a decimal, with no rounding to any context's precision."""
    digits = tuple(int(digit) for digit in str(abs(units)))
    return Decimal((0 if units >= 0 else 1, digits, -scale))


def draw_value(
    plan: ValueDraw,
    stream: DrawStream,
    lo: int,
    hi: int,
    parent: Optional[_Units],
) -> Optional[int]:
    """The units *plan* draws inside ``lo..hi`` (inclusive) from *stream*, or ``None`` for a row that cannot hold.

    *stream* is positioned at the value's first position, and the draw takes exactly
    ``plan.calls`` sampler calls (none when the row cannot hold). *parent* is ``p`` in units, for a
    ``distribution``: a ``None`` there is a NULL parent.
    """
    kind = plan.kind
    if kind == KIND_DISTRIBUTION:
        assert plan.distribution is not None
        drawn = plan_relative(plan.distribution, plan.form, parent, plan.grain.space(), lo, hi)
        return None if drawn is None else drawn.pick(uniform53(stream))
    if kind == KIND_UNIFORM:
        first, last = _cut(lo, hi, plan.declared)
        if first > last:
            return None
        return first + bounded_uint(stream, last - first + 1)
    if kind == KIND_BINS:
        return _draw_bin(plan, stream, lo, hi)
    if kind == KIND_LEVELS:
        inside = {level: share for level, share, units in plan.levels if lo <= units <= hi}
        if not inside:
            return None
        chosen = categorical(stream, _levels_of(inside))
        return next(units for level, _, units in plan.levels if level == chosen)
    return _draw_normal(plan, stream, lo, hi)


def _cut(lo: int, hi: int, declared: Optional[Tuple[int, int]]) -> Tuple[int, int]:
    if declared is None:
        return lo, hi
    return max(lo, declared[0]), min(hi, declared[1])


def _draw_bin(plan: ValueDraw, stream: DrawStream, lo: int, hi: int) -> Optional[int]:
    """A bin by its weight times its share of values inside, then a value inside it (two calls)."""
    shares: Dict[str, Fraction] = {}
    inside: Dict[str, Tuple[int, int]] = {}
    for index, weight, first, last in plan.bins:
        a, b = max(first, lo), min(last, hi)
        if a > b:
            continue
        key = str(index).zfill(_BIN_KEY_WIDTH)
        shares[key] = weight * Fraction(b - a + 1, last - first + 1)
        inside[key] = (a, b)
    if not shares:
        return None
    a, b = inside[categorical(stream, _levels_of(shares))]
    return a + bounded_uint(stream, b - a + 1)


def _draw_normal(plan: ValueDraw, stream: DrawStream, lo: int, hi: int) -> Optional[int]:
    assert plan.normal is not None
    first, last = _cut(lo, hi, plan.declared)
    if first > last:
        return None
    scale = plan.grain.scale
    mean, stddev = plan.normal
    with localcontext(kernel_context()):
        drawn = truncated_normal(
            stream,
            mean=mean,
            stddev=stddev,
            lo=_exact(first, scale),
            hi=_exact(last, scale),
            scale=scale,
        )
    return int(Fraction(drawn) * 10**scale)
