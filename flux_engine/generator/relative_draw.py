# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The one-uniform draw over a distribution relative to a parent value (EXPR-SPEC-2 section 6).

A rule that generates a column ``c`` from a relationship may declare how the draw is spread
relative to a parent value ``p``: the histogram of ``c - p``, of ``c / p`` or, for a date, of
``DAYS_BETWEEN(p, c)`` over the joined rows. This module is the arithmetic of that draw and
nothing else. It holds no draw stream and no engine state, and it uses no floating point: every
quantity is an ``int`` or a :class:`~fractions.Fraction`, so the draw is the same in every
implementation.

Reading the setting
    :func:`read_distribution` checks the keys other than ``of`` (which the caller reads against
    its contract): ``bins``, ``binWeights`` and ``closed``. Each edge and weight is read as a
    column's histogram reads its ``bins`` (``exact_decimal``): a string, an integer or a
    ``Decimal``, finite and not too long; a float and a bool are refused. A key the setting does not take is
    ``FLX-3105``; a value that is not what the section says is ``FLX-6202``.

The values of ``c``
    A :class:`Space` says what the values of ``c`` are, as integer units: a column at its grain
    (a number at its decimal exponent, or a date as ``date.toordinal()`` days), or the keys a
    parent holds, an ascending tuple of such units. The rule's interval is given as inclusive
    units ``lo..hi``.

The draw
    :func:`plan_relative` builds the thresholds of a row and :func:`draw_relative` reads one
    ``uniform53`` through them. Each bin stands for the values of ``c`` whose ``of`` lies in it.
    Inside the interval a bin keeps its weight times its values inside over all its values, a bin
    with no value inside or no weight drops out, and the thresholds are
    ``T_i = floor(2^53 * (W_1 + ... + W_i) / W)`` on exact rationals. The value is the one at
    index ``(u - T_(i-1)) * n // (T_i - T_(i-1))`` of the ``n`` values the first bin with
    ``u < T_i`` holds inside the interval, in ascending order.

Every form is monotone in ``c`` (a ratio's because ``p`` is above zero), so the values of a bin
are one contiguous range of units. They are counted with exact ceiling and floor arithmetic, and
on a key space with :func:`bisect.bisect_left`, never by walking the range, so the draw costs the
same for a bin of three values as for one of a billion.

``DAYS_BETWEEN`` is the engine's own: the checker accepts two dates and no timestamp
(:mod:`flux_engine.expr2.check`), so a date is the one column type this module draws it for, and
``days_between(p, c)`` is ``c - p`` in ordinal days.
"""

from __future__ import annotations

from bisect import bisect_left, bisect_right
from dataclasses import dataclass
from datetime import date
from fractions import Fraction
from itertools import pairwise
from typing import Any, List, Mapping, Optional, Sequence, Tuple

from flux_engine.core.errors import FluxError
from flux_engine.expr2.errors import FLX_6202, Expr2Error
from flux_engine.generator.statistics import exact_decimal
from flux_engine.seam.resolve import FLX_3105

__all__ = [
    "DATE_DOMAIN",
    "FORMS",
    "FORM_DAYS",
    "FORM_DIFFERENCE",
    "FORM_RATIO",
    "TWO53",
    "DrawPlan",
    "RelativeDistribution",
    "Space",
    "draw_relative",
    "plan_relative",
    "read_distribution",
]

#: ``c - p`` over a number column.
FORM_DIFFERENCE = "c - p"
#: ``c / p`` over a number column, for a ``p`` above zero.
FORM_RATIO = "c / p"
#: ``DAYS_BETWEEN(p, c)`` over a date column: the whole days from ``p`` to ``c``.
FORM_DAYS = "DAYS_BETWEEN(p, c)"
FORMS = (FORM_DIFFERENCE, FORM_RATIO, FORM_DAYS)

#: The width of a ``uniform53``: ``u`` is an integer in ``[0, 2**53)``.
TWO53 = 1 << 53

#: The ordinal days a ``date`` can hold, 0001-01-01 to 9999-12-31.
DATE_DOMAIN = (date.min.toordinal(), date.max.toordinal())

_KEYS = ("of", "bins", "binWeights", "closed")
_CLOSURES = ("lower", "upper")


# ---------------------------------------------------------------------------
# Reading the setting
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class RelativeDistribution:
    """A ``distribution`` setting, read: bin edges, one weight per bin, and the closure."""

    bins: Tuple[Fraction, ...]
    weights: Tuple[Fraction, ...]
    closed: str = "lower"


def _refuse(where: str, why: str) -> Expr2Error:
    return Expr2Error(FLX_6202, f"{where}: the distribution {why}")


def _decimals(where: str, key: str, value: Any) -> List[Fraction]:
    if isinstance(value, (str, bytes)) or not isinstance(value, Sequence):
        raise _refuse(where, f"`{key}` is not a list of decimal numbers")
    out: List[Fraction] = []
    for item in value:
        try:
            out.append(Fraction(exact_decimal(item, what=f"{where}: `{key}`")))
        except FluxError as exc:
            raise _refuse(where, f"`{key}` holds {item!r}, which is not an exact decimal") from exc
    return out


def read_distribution(setting: Any, *, where: str) -> RelativeDistribution:
    """Read the ``bins``, ``binWeights`` and ``closed`` of a rule's ``distribution`` setting.

    *where* names the rule in every message. ``of`` must be present but is not read: the caller
    reads it against its contract and passes the form to :func:`draw_relative`.

    ``FLX-3105`` for a key other than ``of``, ``bins``, ``binWeights`` and ``closed``.
    ``FLX-6202`` for a setting that is not a mapping, a missing ``of``, ``bins`` that are not at
    least two exact decimals in strictly ascending order (equal values after reading do not
    ascend), ``binWeights`` that are not one exact decimal at least zero per bin (the gaps between ``bins``) with some above zero, or a
    ``closed`` that is neither ``lower`` nor ``upper``.
    """
    if not isinstance(setting, Mapping):
        raise _refuse(where, "is not a mapping")
    for key in sorted(setting, key=repr):
        if key not in _KEYS:
            raise FluxError(
                FLX_3105,
                f"{where}: the distribution has the key {key!r}, and takes only "
                "of, bins, binWeights and closed",
            )
    if "of" not in setting:
        raise _refuse(where, "has no `of`")
    if "bins" not in setting or "binWeights" not in setting:
        missing = "bins" if "bins" not in setting else "binWeights"
        raise _refuse(where, f"has no `{missing}`")
    edges = _decimals(where, "bins", setting["bins"])
    if len(edges) < 2:
        raise _refuse(where, "`bins` holds fewer than two edges")
    if any(a >= b for a, b in pairwise(edges)):
        raise _refuse(where, "`bins` do not strictly ascend")
    weights = _decimals(where, "binWeights", setting["binWeights"])
    if len(weights) != len(edges) - 1:
        raise _refuse(
            where,
            f"`binWeights` holds {len(weights)} weights for {len(edges) - 1} bins",
        )
    if any(w < 0 for w in weights):
        raise _refuse(where, "has a `binWeights` entry below zero")
    if not any(weights):
        raise _refuse(where, "has `binWeights` that are all zero")
    closed = setting.get("closed", "lower")
    if not isinstance(closed, str) or closed not in _CLOSURES:
        raise _refuse(where, f"has `closed` {closed!r}, which is neither lower nor upper")
    return RelativeDistribution(tuple(edges), tuple(weights), closed)


# ---------------------------------------------------------------------------
# The values of c
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Space:
    """The values ``c`` can take, as integer units.

    ``kind`` is ``"number"`` (a value is ``units * 10**exponent``) or ``"date"`` (units are
    ``date.toordinal()`` days, exponent zero). With ``keys`` the values are those of a foreign
    key: the parent's keys, strictly ascending, in the same units. Without them they are every
    unit of the column's grain inside ``domain``, an inclusive pair, which defaults to the dates
    a ``date`` holds and to no limit for a number.
    """

    kind: str
    exponent: int = 0
    keys: Optional[Tuple[int, ...]] = None
    domain: Optional[Tuple[int, int]] = None

    def __post_init__(self) -> None:
        if self.kind not in ("number", "date"):
            raise ValueError(f"a space is a number or a date, not {self.kind!r}")
        if self.kind == "date" and self.exponent != 0:
            raise ValueError("a date has no decimal exponent")
        if self.keys is not None:
            if self.domain is not None:
                raise ValueError("a key space has its keys, and no domain")
            if any(a >= b for a, b in pairwise(self.keys)):
                raise ValueError("the keys of a space must strictly ascend")
        elif self.domain is None and self.kind == "date":
            object.__setattr__(self, "domain", DATE_DOMAIN)

    @property
    def scale(self) -> Fraction:
        """What one unit is worth in the column's own measure (a day for a date)."""
        return Fraction(10) ** self.exponent


# ---------------------------------------------------------------------------
# The draw
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class DrawPlan:
    """What a row's draw reads: one entry per bin left, in bin order.

    ``thresholds`` are the ``T_i`` (the last is ``2**53``); ``counts`` are the ``n`` values each
    bin holds inside the interval; ``starts`` are where those values begin, as a unit on a grain
    and as an index into ``keys`` on a key space.
    """

    thresholds: Tuple[int, ...]
    counts: Tuple[int, ...]
    starts: Tuple[int, ...]
    keys: Optional[Tuple[int, ...]] = None

    def pick(self, u: int) -> int:
        """The value, in units, that the one ``uniform53`` *u* chooses."""
        if not 0 <= u < TWO53:
            raise ValueError(f"u is a uniform53, an integer in [0, 2**53), not {u}")
        previous = 0
        for threshold, count, start in zip(self.thresholds, self.counts, self.starts, strict=True):
            if u < threshold:
                index = (u - previous) * count // (threshold - previous)
                return start + index if self.keys is None else self.keys[start + index]
            previous = threshold
        raise AssertionError("the last threshold is 2**53, and u is below it")


def _parent_value(form: str, p: Any, space: Space) -> Optional[Fraction]:
    if form not in FORMS:
        raise ValueError(f"{form!r} is not one of {', '.join(FORMS)}")
    if (form == FORM_DAYS) != (space.kind == "date"):
        raise ValueError(f"{form} is drawn over {'a date' if form == FORM_DAYS else 'a number'}")
    if p is None:
        return None
    if isinstance(p, bool) or not isinstance(p, (int, Fraction)):
        raise ValueError(f"p is an integer or a Fraction of units, not {p!r}")
    if space.kind == "date" and not (isinstance(p, int) and DATE_DOMAIN[0] <= p <= DATE_DOMAIN[1]):
        raise ValueError(f"a date's p is an ordinal day from {DATE_DOMAIN[0]} to {DATE_DOMAIN[1]}")
    value = Fraction(p)
    if form == FORM_RATIO and value <= 0:
        return None
    return value


def _unit_range(
    form: str, p: Fraction, space: Space, low: Fraction, high: Fraction, closed: Tuple[bool, bool]
) -> Tuple[int, int]:
    """The inclusive units of ``c`` whose ``of`` lies between *low* and *high*."""
    if form == FORM_RATIO:
        lo_c, hi_c = p * low, p * high
    else:
        lo_c, hi_c = p + low / space.scale, p + high / space.scale
    first = _ceil(lo_c) if closed[0] else _floor(lo_c) + 1
    last = _floor(hi_c) if closed[1] else _ceil(hi_c) - 1
    return first, last


def _floor(value: Fraction) -> int:
    return value.numerator // value.denominator


def _ceil(value: Fraction) -> int:
    return -(-value.numerator // value.denominator)


def plan_relative(
    dist: RelativeDistribution,
    form: str,
    p: Any,
    space: Space,
    lo: int,
    hi: int,
) -> Optional[DrawPlan]:
    """The thresholds of a row, or ``None`` when the row cannot hold.

    *p* is the parent value in the space's units, an ``int`` or a :class:`~fractions.Fraction`
    (it need not sit on the column's grain), or ``None`` for NULL. *lo* and *hi* are the rule's
    interval, inclusive, in units. A row cannot hold when ``p`` is NULL, when a ratio's ``p`` is
    not above zero, or when no bin has weight and a value inside the interval.
    """
    parent = _parent_value(form, p, space)
    if parent is None:
        return None
    keys = space.keys
    domain = space.domain
    n_bins = len(dist.weights)
    shares: List[Fraction] = []
    counts: List[int] = []
    starts: List[int] = []
    for k in range(n_bins):
        weight = dist.weights[k]
        if weight == 0:
            continue
        if dist.closed == "lower":
            closed = (True, k == n_bins - 1)
        else:
            closed = (k == 0, True)
        first, last = _unit_range(form, parent, space, dist.bins[k], dist.bins[k + 1], closed)
        if keys is None:
            dom_lo, dom_hi = (None, None) if domain is None else domain
            a = first if dom_lo is None else max(first, dom_lo)
            b = last if dom_hi is None else min(last, dom_hi)
            total = max(0, b - a + 1)
            a = max(a, lo)
            b = min(b, hi)
            inside = max(0, b - a + 1)
            start = a
        else:
            total = max(0, bisect_right(keys, last) - bisect_left(keys, first))
            start = bisect_left(keys, max(first, lo))
            inside = max(0, bisect_right(keys, min(last, hi)) - start)
        if inside == 0:
            continue
        shares.append(weight * Fraction(inside, total))
        counts.append(inside)
        starts.append(start)
    if not shares:
        return None
    whole = sum(shares, Fraction(0))
    thresholds: List[int] = []
    running = Fraction(0)
    for share in shares:
        running += share
        thresholds.append(_floor(TWO53 * running / whole))
    return DrawPlan(tuple(thresholds), tuple(counts), tuple(starts), keys)


def draw_relative(
    dist: RelativeDistribution,
    form: str,
    p: Any,
    space: Space,
    lo: int,
    hi: int,
    u: int,
) -> Optional[int]:
    """The value, in units, that one ``uniform53`` *u* draws; ``None`` for a row that cannot hold.

    See :func:`plan_relative` for the arguments. The value always lies inside ``lo..hi`` and in a
    bin, and it never decreases as *u* grows.
    """
    if not 0 <= u < TWO53:
        raise ValueError(f"u is a uniform53, an integer in [0, 2**53), not {u}")
    plan = plan_relative(dist, form, p, space, lo, hi)
    return None if plan is None else plan.pick(u)
