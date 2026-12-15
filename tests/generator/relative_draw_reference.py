# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""A slow reference for the one-uniform draw over a distribution relative to a parent value.

Written to be read beside EXPR-SPEC-2 section 6 (the paragraphs on "the bounds draw over a
relationship"), and to generate ``tests/vectors/relative-draw-vectors.json``. It is not engine
code, and ``flux_engine`` imports nothing of it. It also imports nothing of
``flux_engine.generator.relative_draw``: the two share a specification and no code.

It does the draw the way the text says it and no other way. It lists every value of ``c`` in a
window wide enough to hold every bin, one by one, works out each value's ``of`` from the plain
definitions (Python's ``date`` for the days, exact fractions for the rest), puts each value in
the bin its ``of`` falls in, and counts. No range is ever reasoned about, so no ceiling or
floor of an edge is taken to find where a bin's values begin. That makes it slow on a wide
window and obviously right on a narrow one.

A case is a plain dictionary of strings, the shape the vector file keeps::

    {
      "distribution": {"of": ..., "bins": ["0", "10"], "binWeights": ["1"], "closed": "lower"},
      "form": "c - p" | "c / p" | "DAYS_BETWEEN(p, c)",
      "space": {"kind": "number" | "date", "exponent": -2, "keys": ["1", "5"], "domain": ["0", "9"]},
      "p": "5/2" | None,
      "interval": ["lo", "hi"],
    }

Every integer is a decimal string; ``p`` is a fraction of units (``"5/2"``) or ``None``.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from fractions import Fraction
from typing import Any, List, Mapping, Optional, Tuple

TWO53 = 2**53

#: The ordinal days that Python's ``date`` holds.
DATE_FIRST = date(1, 1, 1).toordinal()
DATE_LAST = date(9999, 12, 31).toordinal()


@dataclass(frozen=True)
class Plan:
    """The bins left for one row: ``T_i``, and each bin's values inside the interval."""

    thresholds: Tuple[int, ...]
    inside: Tuple[Tuple[int, ...], ...]
    weights: Tuple[Fraction, ...]


def _fraction(text: str) -> Fraction:
    return Fraction(Decimal(text)) if "/" not in text else Fraction(text)


def read_number(value: Any) -> Fraction:
    """A number as a column's histogram writes it: a string or an int, finite; no float or bool.

    Raises ``ValueError`` for anything else, so a case that the engine refuses is refused here.
    """
    if isinstance(value, bool) or isinstance(value, float):
        raise ValueError(f"{value!r} is not an exact decimal")
    if isinstance(value, int):
        return Fraction(value)
    if isinstance(value, str):
        number = Decimal(value.strip())
        if not number.is_finite():
            raise ValueError(f"{value!r} is not finite")
        return Fraction(number)
    raise ValueError(f"{value!r} is not an exact decimal")


def _edges(case: Mapping[str, Any]) -> List[Fraction]:
    return [read_number(item) for item in case["distribution"]["bins"]]


def _weights(case: Mapping[str, Any]) -> List[Fraction]:
    return [read_number(item) for item in case["distribution"]["binWeights"]]


def _of(case: Mapping[str, Any], c: int, p: Fraction) -> Fraction:
    """The value of ``of`` at the unit *c*, by the plain definition of the form."""
    form, space = case["form"], case["space"]
    if form == "DAYS_BETWEEN(p, c)":
        return Fraction((date.fromordinal(c) - date.fromordinal(int(p))).days)
    scale = Fraction(10) ** int(space.get("exponent", 0))
    if form == "c - p":
        return c * scale - p * scale
    return (c * scale) / (p * scale)


def _in_bin(closed: str, k: int, count: int, edges: List[Fraction], x: Fraction) -> bool:
    low, high = edges[k], edges[k + 1]
    if closed == "lower":
        if k == count - 1:
            return low <= x <= high
        return low <= x < high
    if k == 0:
        return low <= x <= high
    return low < x <= high


def _universe(case: Mapping[str, Any], p: Fraction, edges: List[Fraction]) -> List[int]:
    """Every value of ``c`` that could lie in a bin: the parent's keys, or a window of units."""
    space = case["space"]
    if space.get("keys") is not None:
        return [int(key) for key in space["keys"]]
    scale = Fraction(10) ** int(space.get("exponent", 0))
    if case["form"] == "c / p":
        near, far = p * edges[0], p * edges[-1]
    else:
        near, far = p + edges[0] / scale, p + edges[-1] / scale
    first, last = math.floor(near) - 2, math.ceil(far) + 2
    if space["kind"] == "date":
        first, last = max(first, DATE_FIRST), min(last, DATE_LAST)
    domain = space.get("domain")
    if domain is not None:
        first, last = max(first, int(domain[0])), min(last, int(domain[1]))
    return list(range(first, last + 1))


def plan(case: Mapping[str, Any]) -> Optional[Plan]:
    """The row's bins and thresholds, or ``None`` when the row cannot hold."""
    if case["p"] is None:
        return None
    p = _fraction(case["p"])
    if case["form"] == "c / p" and p <= 0:
        return None
    dist = case["distribution"]
    edges = _edges(case)
    weights = _weights(case)
    closed = dist.get("closed", "lower")
    lo, hi = int(case["interval"][0]), int(case["interval"][1])
    universe = _universe(case, p, edges)
    of_values = {c: _of(case, c, p) for c in universe}
    kept: List[Tuple[Fraction, List[int]]] = []
    for k, weight in enumerate(weights):
        every = [c for c in universe if _in_bin(closed, k, len(weights), edges, of_values[c])]
        inside = [c for c in every if lo <= c <= hi]
        if weight == 0 or not inside:
            continue
        kept.append((weight * Fraction(len(inside), len(every)), inside))
    if not kept:
        return None
    total = sum((share for share, _ in kept), Fraction(0))
    thresholds: List[int] = []
    running = Fraction(0)
    for share, _ in kept:
        running += share
        thresholds.append(math.floor(Fraction(TWO53) * running / total))
    return Plan(
        tuple(thresholds),
        tuple(tuple(inside) for _, inside in kept),
        tuple(share for share, _ in kept),
    )


def draw(case: Mapping[str, Any], u: int) -> Optional[int]:
    """The unit that the one ``uniform53`` *u* draws, or ``None`` for a row that cannot hold."""
    assert 0 <= u < TWO53
    made = plan(case)
    if made is None:
        return None
    return pick(made, u)


def pick(made: Plan, u: int) -> int:
    """Read *u* through a plan: the first bin with ``u < T_i``, then the index within it."""
    below = 0
    for threshold, inside in zip(made.thresholds, made.inside, strict=True):
        if u < threshold:
            return inside[(u - below) * len(inside) // (threshold - below)]
        below = threshold
    raise AssertionError("the last threshold is 2**53")


def edge_us(made: Plan) -> List[int]:
    """The draws that matter for a plan: 0, 2**53 - 1, and ``T_i - 1`` and ``T_i`` for each bin."""
    chosen = {0, TWO53 - 1}
    for threshold in made.thresholds:
        chosen.update({threshold - 1, threshold})
    return sorted(u for u in chosen if 0 <= u < TWO53)


def lies_in_a_bin(case: Mapping[str, Any], c: int) -> bool:
    """Whether the unit *c* has an ``of`` inside one of the bins that carry weight."""
    p = _fraction(case["p"])
    dist = case["distribution"]
    edges = _edges(case)
    weights = _weights(case)
    closed = dist.get("closed", "lower")
    x = _of(case, c, p)
    return any(
        weight > 0 and _in_bin(closed, k, len(weights), edges, x)
        for k, weight in enumerate(weights)
    )
