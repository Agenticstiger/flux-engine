# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The few functions of statistics the window lines of ``clone verify`` need, from the standard library.

* :func:`chi2_sf`: the upper tail of the chi-square distribution, through the regularized upper
  incomplete gamma function ``Q(a, x)`` (:func:`gamma_q`). It is written from the formulas of the NIST
  Digital Library of Mathematical Functions, section 8: the series of 8.11.4 for ``x < a + 1`` and the
  continued fraction of 8.9.2 for ``x >= a + 1``, each cut at a fixed number of terms, so the call
  always returns and never returns a NaN or an infinity.
* :func:`upper_normal_score`: the standard normal score ``z`` whose upper tail is a probability,
  found from ``math.erfc`` by bisection in a fixed number of steps.
* :func:`g_statistic`: the G statistic ``2 * sum(O * ln(O / E))`` of a goodness-of-fit test (Sokal and
  Rohlf, after Wilks 1938), with the pooling rule for cells of small expectation.
* :func:`mean_g`: the mean of that statistic under the law. At small counts it is above the degrees of
  freedom, the mean of the chi-square it is read against (1.06 against 1 for ten changes between two even
  levels). The excess is small in one test and adds up over the groups of a wide transitions table, so each
  group's G is scaled to the mean it should have. Williams (Biometrika 63, 1976) gives that scale to
  the first order in ``1 / n``; the mean is a sum over cells whose counts are binomial, so it is computed.

Nothing here reads a file or a clock. The numerical checks of these functions against SciPy are in
``tests/accuracy/clone``; SciPy is not a dependency of the engine.
"""

from __future__ import annotations

import math
from typing import List, Sequence, Tuple

__all__ = [
    "MIN_EXPECTED",
    "chi2_sf",
    "g_statistic",
    "gamma_q",
    "mean_g",
    "pool_cells",
    "upper_normal_score",
]

#: A cell whose expected count is below this is pooled with the next smallest (:func:`pool_cells`).
MIN_EXPECTED = 5.0

#: The most terms the series and the continued fraction take, and the base of the number they take
#: for a shape *a*: ``_BASE_TERMS + _TERMS_PER_ROOT * sqrt(a)``, never more than ``_MOST_TERMS``.
_BASE_TERMS = 200
_TERMS_PER_ROOT = 40
_MOST_TERMS = 200_000

#: The score a probability that rounds to 0 gets, and the bisection steps that find a score.
_SCORE_CAP = 38.0
_BISECT_STEPS = 80

_TINY = 1e-300

#: What a cell expects when it saw something the law gives no probability: a floor, so G stays finite.
_ZERO_FLOOR = 1e-9

#: From this expected count on, a cell's share of the mean of G is read from its expansion, whose next term is under 1e-5.
_EXPANDED_FROM = 200.0
#: The standard deviations either side of a cell's expectation its binomial is summed over.
_REACH = 12.0


def _terms(a: float) -> int:
    return min(_MOST_TERMS, int(_BASE_TERMS + _TERMS_PER_ROOT * math.sqrt(a)))


def _lower_series(a: float, x: float) -> float:
    """``P(a, x)`` by the series of DLMF 8.11.4: ``x**a e**-x sum x**n / (a (a + 1) ... (a + n))`` over ``Gamma(a)``."""
    term = 1.0 / a
    total = term
    for n in range(1, _terms(a)):
        term *= x / (a + n)
        total += term
        if term < total * 1e-17:
            break
    log_front = a * math.log(x) - x - math.lgamma(a)
    return min(1.0, math.exp(log_front) * total)


def _upper_fraction(a: float, x: float) -> float:
    """``Q(a, x)`` by the continued fraction of DLMF 8.9.2, evaluated from its tail up.

    ``Gamma(a, x) = e**-x x**a / T0`` with ``T_n = x + (n + 1 - a) / (1 + (n + 1) / T_(n+1))``, cut at
    ``T_N = x``.
    """
    tail = x
    for n in range(_terms(max(a, x)), 0, -1):
        inner = 1.0 + n / tail if tail != 0.0 else math.inf
        tail = x + (n - a) / inner if math.isfinite(inner) and inner != 0.0 else x
        if tail <= 0.0:
            tail = x if x > 0.0 else _TINY
    log_front = a * math.log(x) - x - math.lgamma(a)
    return min(1.0, math.exp(log_front) / tail)


def gamma_q(a: float, x: float) -> float:
    """The regularized upper incomplete gamma function ``Q(a, x)``, for ``a > 0``, in ``[0, 1]``.

    A shape that is not above zero or not finite is a ``ValueError``. ``x <= 0`` gives 1 and an
    infinite or NaN ``x`` gives 0 or 1 by sign (a NaN gives 1: no evidence of a departure). The result
    is a finite float in ``[0, 1]`` whatever the arguments.
    """
    if not (a > 0.0) or not math.isfinite(a):
        raise ValueError(f"the shape of an incomplete gamma is a finite number above 0: {a!r}")
    if x != x or x <= 0.0:
        return 1.0
    if math.isinf(x):
        return 0.0
    if x < a + 1.0:
        return max(0.0, 1.0 - _lower_series(a, x))
    return max(0.0, _upper_fraction(a, x))


def chi2_sf(x: float, df: int) -> float:
    """The probability that a chi-square variable of *df* degrees of freedom exceeds *x*: ``Q(df / 2, x / 2)``."""
    if isinstance(df, bool) or not isinstance(df, int) or df < 1:
        raise ValueError(f"the degrees of freedom are a whole number from 1: {df!r}")
    return gamma_q(df / 2.0, x / 2.0)


def upper_normal_score(p: float) -> float:
    """The score ``z`` with ``P(Z > z) = p`` for a standard normal ``Z``, in ``[-38, 38]``.

    ``p`` at or above 1 gives ``-38`` and at or below 0 gives ``38``; a NaN gives 0. Found by
    bisecting ``0.5 * erfc(z / sqrt(2))`` in a fixed number of steps, so it always returns.
    """
    if p != p:
        return 0.0
    if p >= 1.0:
        return -_SCORE_CAP
    if p <= 0.0:
        return _SCORE_CAP
    low, high = -_SCORE_CAP, _SCORE_CAP
    for _ in range(_BISECT_STEPS):
        mid = (low + high) / 2.0
        if 0.5 * math.erfc(mid / math.sqrt(2.0)) > p:
            low = mid
        else:
            high = mid
    return (low + high) / 2.0


def pool_cells(
    cells: Sequence[Tuple[str, float, float]], least: float = MIN_EXPECTED
) -> List[Tuple[float, float]]:
    """Pool the ``(name, observed, expected)`` cells of one test so each pooled cell expects at least *least*.

    The rule is deterministic: cells are taken in rising order of ``(expected, name)``; the smallest
    is added to the next smallest until the running cell expects *least* or more, and a last cell
    that still falls short is added to the one before it. A group whose total expectation is below
    *least* is one cell (no test). A cell that expects nothing is never pooled: what it saw is a
    departure of its own, kept as ``(observed, 0)``. Returns the pooled ``(observed, expected)``.
    """
    departures = [(seen, 0.0) for _name, seen, hoped in cells if hoped <= 0.0 and seen > 0.0]
    ordered = sorted((cell for cell in cells if cell[2] > 0.0), key=lambda cell: (cell[2], cell[0]))
    pooled: List[Tuple[float, float]] = []
    observed = expected = 0.0
    for _name, seen, hoped in ordered:
        observed += seen
        expected += hoped
        if expected >= least:
            pooled.append((observed, expected))
            observed = expected = 0.0
    if expected > 0.0:
        if pooled:
            last_seen, last_hoped = pooled[-1]
            pooled[-1] = (last_seen + observed, last_hoped + expected)
        else:
            pooled.append((observed, expected))
    return pooled + departures


def g_statistic(pooled: Sequence[Tuple[float, float]]) -> Tuple[float, int]:
    """``(G, df)`` of pooled ``(observed, expected)`` cells: ``G = 2 sum(O ln(O / E))`` and ``df = cells - 1``.

    A cell that expects nothing and saw nothing is skipped. One that saw something the law gives no
    probability counts as expecting :data:`_ZERO_FLOOR`, so a departure that cannot be explained gives
    a very large and finite statistic, never an infinity.
    """
    total = 0.0
    kept = 0
    for seen, hoped in pooled:
        if hoped <= 0.0 and seen <= 0.0:
            continue
        kept += 1
        if seen > 0.0:
            total += seen * math.log(seen / max(hoped, _ZERO_FLOOR))
    return max(0.0, 2.0 * total), max(0, kept - 1)


def _mean_of_cell(changes: int, hoped: float) -> float:
    """The mean of ``2 O ln(O / E)`` for ``O`` binomial over *changes* with mean *hoped*, from 0 to *changes* exclusive."""
    share = hoped / changes
    rest = 1.0 - share
    if hoped >= _EXPANDED_FROM:
        return rest + rest * (1.0 + share) / (6.0 * hoped)
    reach = _REACH * math.sqrt(hoped * rest) + _REACH
    first, last = max(1, int(hoped - reach)), min(changes, int(hoped + reach) + 1)
    log_choose = (
        math.lgamma(changes + 1) - math.lgamma(first + 1) - math.lgamma(changes - first + 1)
    )
    chance = math.exp(log_choose + first * math.log(share) + (changes - first) * math.log1p(-share))
    odds = share / rest
    total = 0.0
    for seen in range(first, last + 1):
        total += chance * seen * math.log(seen / hoped)
        chance *= odds * (changes - seen) / (seen + 1)
    return 2.0 * total


def mean_g(expected: Sequence[float]) -> float:
    """The mean of the G statistic of cells that expect *expected*, under the law that expects it.

    Each count is binomial over the changes, whose number is the sum of *expected*: the changes are draws of one row.
    """
    changes = round(math.fsum(expected))
    if len(expected) < 2:
        return 0.0
    return math.fsum(_mean_of_cell(changes, hoped) for hoped in expected)
