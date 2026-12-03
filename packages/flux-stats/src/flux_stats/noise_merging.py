# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""Post-processing of noisy histograms before the noise floor: runs, shared totals, projection.

:func:`flux_stats.noise.noise_floor` reads a cell of a noisy histogram as noise alone when its
value is at or below the floor. Where the counts are spread thin, every cell can fall inside it,
and the histogram says nothing. Three steps recover what such a release still carries, each a
function of the released numbers alone, so each is post-processing and costs no privacy budget:

- **Runs** (:func:`merged_runs`). A sum of ``k`` adjacent cells carries ``k`` times the variance of
  one, and stands clear of the noise when it exceeds :func:`run_floor`, the floor of a sum of ``k``
  cells with the union bound taken over every run a histogram of ``m`` cells holds
  (``m (m + 1) / 2``), so a run with no records behind it is read as one with probability at most
  ``e^-5`` whichever runs are tried. Each stretch of cells that are inside the floor on their own is
  cut, from the left, into the shortest runs that clear it; a cell that clears the floor alone is
  never merged, and what is left of a stretch at its right end is read as nothing. This is the
  "collapse categories" step of statistical disclosure control (merging adjacent bins of a
  frequency table until each is safe to read), applied to what the noise lets one read.
- **Shared totals** (:func:`pooled_total`). Several members of a release count the same records,
  each with its own noise. Their inverse-variance mean is the best linear unbiased estimate of the
  one total they share.
- **Projection** (:func:`project_onto_total`). A member's cells are moved to the closest point, in
  the Euclidean norm, that is non-negative and adds up to a given total: non-negative least squares
  under the sum constraint, solved exactly by the sort-based simplex projection that
  :func:`flux_stats.noise.point_estimate` uses with the member's own total. The U.S. Census
  Bureau's TopDown algorithm post-processes noisy counts this way (Abowd et al., "The 2020 Census
  Disclosure Avoidance System TopDown Algorithm", Harvard Data Science Review, 2022): consistent
  non-negative counts by least squares, then rounding. The whole counts come from
  :attr:`flux_stats.noise.PointEstimate.counts`, the largest remainder.

Everything is in :class:`fractions.Fraction`, so every platform computes the same numbers.
"""

from __future__ import annotations

from dataclasses import dataclass
from fractions import Fraction
from typing import Dict, List, Sequence, Tuple

from flux_stats.noise import (
    CONFIDENCE_EXPONENT,
    _root_up,
    ceil_ln,
    noise_floor,
    point_estimate,
    variance_of,
)

__all__ = [
    "LN_FOUR_THIRDS_ABOVE",
    "Run",
    "merged_runs",
    "pooled_total",
    "project_onto_total",
    "run_floor",
    "spread_runs",
]


#: A rational just above ``ln(4/3) = 0.287682...``, so a bound that uses it never falls below the
#: one it stands for.
LN_FOUR_THIRDS_ABOVE = Fraction(28769, 100000)


@dataclass(frozen=True)
class Run:
    """Adjacent cells ``first`` to ``last`` (both included) read together, and their noisy sum."""

    first: int
    last: int
    total: Fraction

    @property
    def width(self) -> int:
        return self.last - self.first + 1


def run_floor(mechanism: str, scale: Fraction, cells: int, width: int) -> Fraction:
    """The count a sum of ``width`` adjacent cells of a ``cells``-cell histogram must exceed.

    ``N = cells (cells + 1) / 2`` runs can be tried, so each is held to ``e^-t / N`` with ``t``
    :data:`~flux_stats.noise.CONFIDENCE_EXPONENT`:

    - Gaussian or discrete Gaussian noise of variance ``v`` per cell: the sum of ``k`` cells is
      sub-Gaussian with variance proxy ``k v``, so the floor is ``sqrt(2 k v (t + ceil(ln N)))``,
      its root rounded up to 12 decimal places;
    - Laplace noise of scale ``b``: the lower of two bounds. A sum of ``k`` terms exceeds ``a`` only
      if one of them exceeds ``a / k``, which happens with probability at most
      ``k e^(-a / (k b)) / 2``, so ``k b (t + ceil(ln(N k)))``. And by Chernoff at ``lambda = 1 / 2b``,
      where a Laplace term's moment generating function is ``1 / (1 - b^2 lambda^2) = 4 / 3``,
      ``P(sum > a) <= (4/3)^k e^(-a / 2b)``, so ``2 b (t + ceil(ln N) + k c)`` with ``c``
      :data:`LN_FOUR_THIRDS_ABOVE`, a rational just above ``ln(4/3)``. The second lets a run of
      three or more cells, each inside the cell floor, clear it together.

    A run of one cell is held to at least :func:`~flux_stats.noise.noise_floor` over the cells.
    """
    if cells < 1 or not 1 <= width <= cells:
        raise ValueError("a run holds at least one cell and at most the histogram's")
    return _RunFloors(mechanism, Fraction(scale), cells).floor(width)


class _RunFloors:
    """:func:`run_floor` for every width of one histogram, its width-free terms worked out once.

    ``ceil(ln N)`` and a Gaussian cell's variance do not depend on the width, and
    :func:`~flux_stats.noise.ceil_ln` costs a loop of exact products, so :func:`merged_runs` asks
    this object rather than :func:`run_floor` for each width. Each width's floor is kept once found.
    """

    def __init__(self, mechanism: str, scale: Fraction, cells: int) -> None:
        if scale < 0:
            raise ValueError("a noise floor needs a scale of at least zero")
        self._mechanism = mechanism
        self._scale = scale
        self._runs = cells * (cells + 1) // 2
        self._exponent = CONFIDENCE_EXPONENT + ceil_ln(self._runs)
        self._variance = None if mechanism == "laplace" else variance_of(mechanism, scale)
        self._found: Dict[int, Fraction] = {}

    def floor(self, width: int) -> Fraction:
        """The count a sum of ``width`` adjacent cells must exceed, as :func:`run_floor` says."""
        found = self._found.get(width)
        if found is None:
            found = self._found[width] = self._floor(width)
        return found

    def _floor(self, width: int) -> Fraction:
        if self._variance is not None:
            return _root_up(2 * width * self._variance * self._exponent)
        b = self._scale
        chernoff = 2 * b * (self._exponent + width * LN_FOUR_THIRDS_ABOVE)
        # ceil(ln(N k)) is at least ceil(ln N), so the largest-term bound is at least b k times
        # the exponent: where that already passes the Chernoff bound, the minimum is Chernoff's.
        if chernoff <= b * width * self._exponent:
            return chernoff
        largest_term = b * width * (CONFIDENCE_EXPONENT + ceil_ln(self._runs * width))
        return min(largest_term, chernoff)


def merged_runs(noisy: Sequence[Fraction], mechanism: str, scale: Fraction) -> Tuple[Run, ...]:
    """The runs of cells, each inside the noise floor alone, that stand clear of it together.

    A cell above :func:`~flux_stats.noise.noise_floor` over the histogram's cells is clear on its
    own and belongs to no run. Each maximal stretch of the other cells is read from the left: a run
    grows one cell at a time and closes as soon as it holds two cells or more and its sum exceeds
    :func:`run_floor` for its width; the next run starts after it. Cells left at the end of a
    stretch belong to no run. Deterministic, and a function of the values alone.
    """
    values = [Fraction(value) for value in noisy]
    cells = len(values)
    if cells == 0:
        return ()
    single = noise_floor(mechanism, Fraction(scale), cells)
    floors = _RunFloors(mechanism, Fraction(scale), cells)
    found: List[Run] = []
    first: int = 0
    total = Fraction(0)
    passed = Fraction(0)
    open_run = False
    for position, value in enumerate(values):
        if value > single:
            open_run = False
            continue
        if not open_run:
            first, total, open_run = position, Fraction(0), True
            passed = floors.floor(2) if cells >= 2 else Fraction(0)
        total += value
        width = position - first + 1
        # A run's floor grows with its width, so a sum at or below a floor already met for a
        # narrower width is below this one too, and needs no new floor.
        if width < 2 or total <= passed:
            continue
        passed = floors.floor(width)
        if total > passed:
            found.append(Run(first=first, last=position, total=total))
            open_run = False
    return tuple(found)


def spread_runs(
    noisy: Sequence[Fraction],
    runs: Sequence[Run],
    widths: Sequence[Fraction],
    floor: Fraction,
) -> Tuple[Fraction, ...]:
    """The cells as read after merging: clear cells as released, each run spread by width.

    A cell above *floor* keeps its value. The cells of a run share its sum in proportion to their
    *widths* (the bins' widths, so the run reads as one wider bin of even density, the reading a
    histogram gives within a bin). Every other cell is zero. *widths* are above zero.
    """
    values = [Fraction(value) for value in noisy]
    if len(widths) != len(values):
        raise ValueError("a width for each cell")
    out = [value if value > floor else Fraction(0) for value in values]
    for run in runs:
        span = [Fraction(widths[i]) for i in range(run.first, run.last + 1)]
        whole = sum(span, Fraction(0))
        if whole <= 0 or any(width <= 0 for width in span):
            raise ValueError("a run's cells have widths above zero")
        for offset, width in enumerate(span):
            out[run.first + offset] = run.total * width / whole
    return tuple(out)


def pooled_total(estimates: Sequence[Tuple[Fraction, Fraction]]) -> Fraction:
    """The shared total of members that count the same records: their inverse-variance mean.

    Each estimate is ``(total, variance)``: a member's noisy total and the variance of that total
    (the per-cell variance times its cells). A member with no variance is exact and decides the
    total (the first such one). Otherwise the result is ``sum(T_i / V_i) / sum(1 / V_i)``.
    """
    if not estimates:
        raise ValueError("a shared total needs at least one member")
    for total, variance in estimates:
        if variance <= 0:
            return Fraction(total)
    weights = [Fraction(1) / Fraction(variance) for _, variance in estimates]
    weighted = sum(
        (Fraction(t) * w for (t, _), w in zip(estimates, weights, strict=True)), Fraction(0)
    )
    return weighted / sum(weights, Fraction(0))


def project_onto_total(values: Sequence[Fraction], total: Fraction) -> Tuple[Fraction, ...]:
    """The closest non-negative vector to *values* that adds up to *total*.

    Each cell is ``max(x_i - tau, 0)`` for the one threshold ``tau`` that makes them add up to
    *total*, found by sorting, in exact arithmetic. A vector that is already non-negative and adds
    up to *total* is returned as it is. *total* must be above zero.
    """
    if not values:
        raise ValueError("a vector of counts has at least one cell")
    target = Fraction(total)
    if target <= 0:
        raise ValueError("a projection needs a total above zero")
    cells = [Fraction(value) for value in values]
    # Shifting every cell by one amount shifts the threshold by it, so the projection onto the
    # total is the point estimate of the cells shifted to add up to it.
    shift = (target - sum(cells, Fraction(0))) / len(cells)
    return point_estimate([value + shift for value in cells]).weights
