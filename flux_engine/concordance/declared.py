# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""A run scored against what its bundle declares (docs/spec/SCORECARD-SPEC.md section 5a).

A run whose plan pins no profile has no statistic of a source to be close to. Each property of its
fidelity blocks is compared instead with the statistic of the distribution the declarations of its
column describe (:mod:`flux_engine.generator.declared_distribution`), under the similarity, the
tolerance and the rows a profile's statistic is compared under
(:class:`~flux_engine.concordance.verifier.ClearProfile`).

The declared statistic is an exact rational. The comparisons of :mod:`flux_stats` are integer cross
multiplications over a count ``k`` and its sums, so the reference is written as such a group: every
share is scaled by the common denominator ``L`` of all of them, which is the reference's ``k``. The
scale cancels in every comparison and every similarity, so the numbers are the rationals' own.

A property is formed for these kinds, when its column's draw is fixed by its declarations, and is
``censored`` for every other:

* ``mean``, over a numeric column;
* ``marginalHistogram``, over a numeric column;
* ``levelHistogram``, over a categorical column;
* ``support``, over a column that declares a support, as the declared support is the reference.

A grouped property, a ``quantile``, a ``correlation`` and a ``rankCorrelation`` are censored: their
statistic would depend on how the columns relate, which a declaration of one column does not say.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from fractions import Fraction
from math import lcm
from typing import List, Mapping, Optional, Sequence, Tuple

from flux_engine.concordance.boundary.statistic import (
    GroupStatistic,
    Row,
    compute_property_statistic,
    level_cells,
    require_record_count,
)
from flux_engine.concordance.compiler import CompiledFidelity, CompiledProperty, render_exact
from flux_engine.concordance.predicate import PropertyKind
from flux_engine.concordance.verifier import (
    CENSORED,
    ClearProfile,
    FidelityEvaluation,
    GroupOutcome,
    PropertyOutcome,
    Refusal,
    _check_of,
    _unscored,
    width_units_of,
)
from flux_engine.core.errors import FluxError
from flux_engine.generator.declared_distribution import DeclaredDraw, GridPiece
from flux_stats import definition_for_property
from flux_stats.profile import FREE, ProfileGroup

__all__ = ["ClearDeclarations", "DECLARED_KINDS", "floor_sum", "reference_group"]

#: The kinds of property a declaration can fix the statistic of, when it fixes its column's draw.
DECLARED_KINDS = (
    PropertyKind.MEAN,
    PropertyKind.MARGINAL_HISTOGRAM,
    PropertyKind.LEVEL_HISTOGRAM,
    PropertyKind.SUPPORT,
)


def floor_sum(n: int, m: int, a: int, b: int) -> int:
    """``sum(floor((a * i + b) / m) for i in range(n))`` in ``O(log m)``.

    The arguments are integers, with ``m > 0``.

    The Euclid-like recurrence of the AtCoder Library's ``floor_sum`` (CC0), with the slope and the
    offset first brought into ``[0, m)`` so that a negative one is exact too.
    """
    if n <= 0:
        return 0
    total = (n - 1) * n // 2 * (a // m) + n * (b // m)
    a, b = a % m, b % m
    while True:
        top = a * n + b
        if top < m:
            return total
        n, b = divmod(top, m)
        m, a = a, m
        if a >= m:
            total += (n - 1) * n // 2 * (a // m)
            a %= m
        if b >= m:
            total += n * (b // m)
            b %= m


def _units_sum(piece: GridPiece, scale: int) -> int:
    """The sum over a piece's points of ``floor(value * scale)``: the check's encoded sum."""
    start, step = piece.low * scale, piece.step * scale
    modulus = lcm(start.denominator, step.denominator)
    return floor_sum(
        piece.points,
        modulus,
        step.numerator * (modulus // step.denominator),
        start.numerator * (modulus // start.denominator),
    )


def _points_below(piece: GridPiece, edge: int, scale: int) -> int:
    """How many of a piece's points encode below *edge*.

    For an integer edge, ``floor(value * scale) < edge`` is ``value * scale < edge``.
    """
    reach = (Fraction(edge, scale) - piece.low) / piece.step
    wanted = -((-reach.numerator) // reach.denominator)
    return max(0, min(piece.points, wanted))


def _mean_units(draw: DeclaredDraw, scale: int) -> Optional[Fraction]:
    """The mean of the encoded draw, in grid units, exactly."""
    if not draw.pieces:
        return None
    return sum(
        (piece.weight * Fraction(_units_sum(piece, scale), piece.points) for piece in draw.pieces),
        Fraction(0),
    )


def _cell_shares(draw: DeclaredDraw, edges: Sequence[int], scale: int) -> Optional[List[Fraction]]:
    """The share of the encoded draw in each declared bin.

    A value is binned as :func:`flux_stats.definitions.bin_index` bins it.
    """
    if not draw.pieces:
        return None
    cells = len(edges) - 1
    shares = [Fraction(0)] * cells
    for piece in draw.pieces:
        below = [_points_below(piece, edge, scale) for edge in edges[1:-1]]
        bounds = [0, *below, piece.points]
        for index in range(cells):
            shares[index] += piece.weight * Fraction(
                bounds[index + 1] - bounds[index], piece.points
            )
    return shares


def _scaled(shares: Sequence[Fraction]) -> Tuple[int, ...]:
    """*shares* as counts over their common denominator."""
    scale = lcm(*(share.denominator for share in shares)) if shares else 1
    return tuple(int(share * scale) for share in shares)


def reference_group(
    entry: CompiledProperty, compiled: CompiledFidelity, draw: Optional[DeclaredDraw]
) -> Optional[GroupStatistic]:
    """The group the declarations of the property's column describe, or ``None`` when they fix none.

    An ungrouped ``mean``, ``marginalHistogram``, ``levelHistogram`` or ``support`` over a column
    whose draw is *draw*. The group's ``k`` is the common denominator of its shares.
    """
    declaration = entry.declaration
    kind = declaration.kind
    if draw is None or declaration.grouped or kind not in DECLARED_KINDS:
        return None
    block = compiled.block
    column = block.columns[declaration.columns[0]]
    scale = block.grid.scale
    if kind is PropertyKind.MEAN:
        mean = _mean_units(draw, scale)
        if mean is None:
            return None
        return GroupStatistic(group="", k=mean.denominator, sum_x=mean.numerator)
    if kind is PropertyKind.MARGINAL_HISTOGRAM:
        edges = tuple(block.grid.quantise(edge, subject="bin edge") for edge in declaration.bins)
        shares = _cell_shares(draw, edges, scale)
        if shares is None:
            return None
        counts = _scaled(shares)
        return GroupStatistic(group="", k=sum(counts), bin_counts=counts)
    if kind is PropertyKind.LEVEL_HISTOGRAM:
        if draw.levels is None:
            return None
        cells = level_cells(column)
        shares = [draw.levels.get(level, Fraction(0)) for level in cells]
        counts = _scaled(shares)
        if sum(counts) == 0:
            return None
        return GroupStatistic(group="", k=sum(counts), level_counts=counts)
    if draw.levels is None or not column.support_values:
        return None
    return GroupStatistic(group="", k=1, support=tuple(sorted(column.support_values)))


def _labels(entry: CompiledProperty, compiled: CompiledFidelity) -> Tuple[str, ...]:
    """The label of each declared cell of a histogram: a level's name, or a bin's two edges."""
    declaration = entry.declaration
    if declaration.kind is PropertyKind.LEVEL_HISTOGRAM:
        return level_cells(compiled.block.columns[declaration.columns[0]])
    if declaration.kind is PropertyKind.MARGINAL_HISTOGRAM:
        return tuple(
            f"{render_exact(low)} to {render_exact(high)}"
            for low, high in zip(declaration.bins, declaration.bins[1:], strict=False)
        )
    return ()


@dataclass(frozen=True)
class ClearDeclarations:
    """The run's rows of one emit compared with what the emit's declarations describe.

    *draws* holds the distribution of each column the declarations fix by name; a property over any
    other column is censored. The evaluation is the one :class:`ClearProfile` gives a profile's,
    with the declared group in the profile's place.
    """

    compiled: CompiledFidelity
    draws: Mapping[str, DeclaredDraw]
    synthetic_rows: Sequence[Row]

    def evaluate(self) -> FidelityEvaluation:
        """Compare every declared property with its declared statistic, fail-closed."""
        block = self.compiled.block
        try:
            require_record_count(self.synthetic_rows, block, subject="synthetic dataset")
        except FluxError as error:
            return FidelityEvaluation(
                expose_id=block.expose_id,
                outcomes=(),
                refusals=(Refusal(code=error.code.code, reason=error.detail),),
                synthetic_rows=len(self.synthetic_rows),
            )
        outcomes: List[PropertyOutcome] = []
        refusals: List[Refusal] = []
        for entry in self.compiled.properties:
            outcome, held = self._evaluate_property(entry)
            outcomes.append(outcome)
            refusals.extend(held)
        return FidelityEvaluation(
            expose_id=block.expose_id,
            outcomes=tuple(outcomes),
            refusals=tuple(refusals),
            synthetic_rows=len(self.synthetic_rows),
        )

    def _evaluate_property(self, entry: CompiledProperty) -> Tuple[PropertyOutcome, List[Refusal]]:
        base = _unscored(entry)
        declaration = entry.declaration
        draw = self.draws.get(declaration.columns[0]) if declaration.columns else None
        block = self.compiled.block
        property_id = entry.property_id
        try:
            reference = reference_group(entry, self.compiled, draw)
            if reference is None:
                return replace(base, outcome=CENSORED), []
            synthetic = compute_property_statistic(
                self.synthetic_rows, entry, block, subject="synthetic dataset"
            )
            (group,) = synthetic.groups
            outcome, score, widened, sampled, cells = ClearProfile._score(
                definition_for_property(declaration),
                replace(_check_of(entry), reference_side="profile"),
                ProfileGroup(key="", status=FREE, statistic=reference),
                group,
                property_id,
                1,
                width_units_of(self.compiled, entry),
                None,
                None,
                (block, entry),
                _labels(entry, self.compiled),
            )
        except FluxError as error:
            return base, [
                Refusal(code=error.code.code, reason=error.detail, property_id=property_id)
            ]
        return (
            replace(
                base,
                outcome=outcome,
                groups=(
                    GroupOutcome(
                        group="",
                        committed_count=reference.k,
                        synthetic_count=group.k,
                        outcome=outcome,
                        score=score,
                        widening=widened,
                        sampling=sampled,
                        cells=cells,
                    ),
                ),
            ),
            [],
        )
