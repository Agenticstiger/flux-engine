# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""SDMetrics' fidelity metrics: the first half from the profile S alone, the second from records.

The first half ports SDMetrics 0.33.0 and the second half SDMetrics 0.33.1 (both MIT,
https://github.com/sdv-dev/SDMetrics). The two halves are separate: the first never reads a
record, and the second reads nothing else.

SDMetrics is not a dependency. Its ``copulas`` dependency is under the Business Source License
1.1, which this project cannot depend on, and it reads records through pandas and scikit-learn.

First half: from S alone. SDMetrics 0.33.0 defines the
single-column and column-pair fidelity metrics a synthetic-data practitioner
reads first. It computes them from DataFrames of records. The fidelity check
never holds records on the committed side -- only S
(``flux_engine.concordance.boundary.statistic``: bucket counts, moment sums,
the sorted support, ``n`` and ``k``) -- so the definitions are borrowed and
re-implemented here on those aggregates. No SDMetrics code is copied, and
SDMetrics is not a dependency.

======================  ==================================================
SDMetrics metric        Computed from S as
======================  ==================================================
TVComplement            ``1 - TVD``, ``TVD = 1/2 * sum |c_a/k_a - c_b/k_b|``
                        over a histogram property's bins
KSComplement            ``1 - max_e |F_a(e) - F_b(e)|`` over the declared
                        edges, ``F`` from cumulative bin counts
CorrelationSimilarity   ``1 - |r_a - r_b| / 2``, Pearson's ``r`` from
                        ``k, Sx, Sy, Sxx, Syy, Sxy``
ContingencySimilarity   ``1 - TVD`` over the (group, bin) table of a
                        grouped histogram property, or the (group, level)
                        table of a grouped level histogram
======================  ==================================================

KSComplement is the one that is not equal to its record-level definition:
S keeps counts per bin, so the supremum of the CDF difference can only be
taken at the declared edges. That is a lower bound on the record-level KS
distance, so the aggregate KSComplement is an upper bound on the record-level
one, and it is reported as such.

Exact where the definition allows it: TV, KS and contingency are
``Fraction``\\ s; Pearson's ``r`` needs one square root and is evaluated in
``decimal`` at 50 digits.

Second half: from records. This half scores two worlds of records, a real one and a
synthetic one, the way SDMetrics 0.33.1 (MIT) scores a multi-table quality
report and a diagnostic report. A world is a mapping of table name to a
mapping of column name to a list of values, so the scores need NumPy and
nothing else. The properties are:

=====================  ====================================================
Column Shapes          mean over the number columns of KSComplement and the
                       category columns of TVComplement
Column Pair Trends     mean over the pairs of non-key columns of one table:
                       CorrelationSimilarity for two numbers,
                       ContingencySimilarity for two categories, and for a
                       number with a category the number cut into ten bins
                       of equal width over the real range
Cardinality            mean over the relationships of KSComplement of the
                       children per parent, a parent with none counting 0
Intertable Trends      the pair score again, over the pairs made of one
                       column of a relationship's parent and one of its
                       child, on the join of the child rows to their parent
Data Validity          mean of the primary keys' unique share, each
                       category column's share inside the real categories
                       and each number column's share inside the real range
Data Structure         mean over the tables of the column names both sides
                       hold, over the names either holds
Relationship Validity  mean over the relationships of the child keys that
                       reach a parent row
=====================  ====================================================

A column pair whose correlation is undefined (a constant column) is left out
of its property's mean and listed under ``skipped``, as SDMetrics reports it
as not a number and averages over the rest. A missing value is refused: the
worlds this module is used on hold none, and scoring one silently would be a
choice SDMetrics makes with its own flags. No SDMetrics code is copied.
"""

from __future__ import annotations

import math
from collections import Counter
from dataclasses import dataclass
from decimal import Decimal, localcontext
from fractions import Fraction
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

import numpy as np

from flux_engine.concordance.boundary.statistic import (
    UNGROUPED,
    GroupStatistic,
    PropertyStatistic,
)
from flux_engine.concordance.predicate import PropertyKind

__all__ = [
    "CATEGORICAL",
    "ID",
    "NUMERICAL",
    "DiagnosticScores",
    "PropertyScore",
    "QualityScores",
    "Relationship",
    "TableMeta",
    "WorldMeta",
    "cardinality",
    "column_pair_trends",
    "column_shapes",
    "contingency_similarity",
    "contingency_similarity_records",
    "correlation_similarity",
    "correlation_similarity_records",
    "diagnostic_report",
    "intertable_trends",
    "ks_complement",
    "ks_complement_records",
    "pearson_r",
    "quality_report",
    "tv_complement",
    "tv_complement_records",
]


def _group(statistic: PropertyStatistic, key: str) -> GroupStatistic:
    found = statistic.group(key)
    if found is None:
        raise KeyError(f"{statistic.property_id}: no group {key!r}")
    return found


def _require(statistic: PropertyStatistic, kind: PropertyKind) -> None:
    if statistic.kind is not kind:
        raise ValueError(
            f"{statistic.property_id} is a {statistic.kind.value} property, not {kind.value}"
        )


def _frequencies(group: GroupStatistic) -> Tuple[Fraction, ...]:
    if group.k <= 0:
        raise ValueError("a group with no records has no frequencies")
    return tuple(Fraction(count, group.k) for count in group.bin_counts)


def _tvd(a: Sequence[Fraction], b: Sequence[Fraction]) -> Fraction:
    if len(a) != len(b):
        raise ValueError("the two sides bin differently")
    return Fraction(1, 2) * sum((abs(x - y) for x, y in zip(a, b, strict=True)), Fraction(0))


def tv_complement(a: PropertyStatistic, b: PropertyStatistic, group: str = UNGROUPED) -> Fraction:
    """SDMetrics TVComplement of one histogram property, from its bin counts."""
    _require(a, PropertyKind.MARGINAL_HISTOGRAM)
    _require(b, PropertyKind.MARGINAL_HISTOGRAM)
    return 1 - _tvd(_frequencies(_group(a, group)), _frequencies(_group(b, group)))


def ks_complement(a: PropertyStatistic, b: PropertyStatistic, group: str = UNGROUPED) -> Fraction:
    """SDMetrics KSComplement, with the supremum taken over the declared edges.

    ``F(e)`` at an interior edge is the share of records strictly below it
    (bins are half-open), so it is the cumulative count of the bins before
    the edge. At the outer edges both CDFs are 0 and 1 and contribute
    nothing, so only interior edges are compared.
    """
    _require(a, PropertyKind.MARGINAL_HISTOGRAM)
    _require(b, PropertyKind.MARGINAL_HISTOGRAM)
    left, right = _frequencies(_group(a, group)), _frequencies(_group(b, group))
    if len(left) != len(right):
        raise ValueError("the two sides bin differently")
    cumulative_a = cumulative_b = Fraction(0)
    distance = Fraction(0)
    for x, y in zip(left[:-1], right[:-1], strict=True):
        cumulative_a += x
        cumulative_b += y
        distance = max(distance, abs(cumulative_a - cumulative_b))
    return 1 - distance


def pearson_r(group: GroupStatistic) -> Optional[Decimal]:
    """Pearson's ``r`` from one group's moment sums, or ``None`` when a variance is zero.

    ``r = (k*Sxy - Sx*Sy) / sqrt((k*Sxx - Sx**2) * (k*Syy - Sy**2))``. Every
    term is an integer count of grid units, and ``r`` is invariant to the
    grid's affine encoding, so it is the record-level ``r`` of the encoded
    values.
    """
    k = group.k
    numerator = k * group.sum_xy - group.sum_x * group.sum_y
    qx = k * group.sum_xx - group.sum_x * group.sum_x
    qy = k * group.sum_yy - group.sum_y * group.sum_y
    if qx <= 0 or qy <= 0:
        return None
    with localcontext() as context:
        context.prec = 50
        r = Decimal(numerator) / (Decimal(qx) * Decimal(qy)).sqrt()
        # Cauchy-Schwarz bounds |r| by 1 exactly; the one rounded square
        # root can overshoot it in the last digit for collinear data.
        return max(Decimal(-1), min(Decimal(1), r))


def correlation_similarity(
    a: PropertyStatistic, b: PropertyStatistic, group: str = UNGROUPED
) -> Decimal:
    """SDMetrics CorrelationSimilarity (Pearson) of one correlation property."""
    _require(a, PropertyKind.CORRELATION)
    _require(b, PropertyKind.CORRELATION)
    r_a, r_b = pearson_r(_group(a, group)), pearson_r(_group(b, group))
    if r_a is None or r_b is None:
        raise ValueError("a side has zero variance; Pearson's r is undefined")
    with localcontext() as context:
        context.prec = 50
        return 1 - abs(r_a - r_b) / 2


def contingency_similarity(a: PropertyStatistic, b: PropertyStatistic) -> Fraction:
    """SDMetrics ContingencySimilarity of (group, cell), from a grouped histogram property.

    The cells are a ``marginalHistogram``'s bins or a ``levelHistogram``'s
    declared levels, so the second case is the contingency table of two
    categorical columns. Each side's joint frequency of ``(group g, cell i)``
    is ``c_{g,i} / sum_g k_g``. A group present on one side only contributes
    its whole mass, as a group absent from a contingency table does.
    """
    if a.kind is PropertyKind.LEVEL_HISTOGRAM:
        _require(b, PropertyKind.LEVEL_HISTOGRAM)
    else:
        _require(a, PropertyKind.MARGINAL_HISTOGRAM)
        _require(b, PropertyKind.MARGINAL_HISTOGRAM)

    def joint(statistic: PropertyStatistic) -> Dict[Tuple[str, int], Fraction]:
        total = sum(group.k for group in statistic.groups)
        if total <= 0:
            raise ValueError(f"{statistic.property_id} holds no records")
        return {
            (group.group, index): Fraction(count, total)
            for group in statistic.groups
            for index, count in enumerate(group.cell_counts(statistic.kind))
        }

    left, right = joint(a), joint(b)
    cells = sorted(set(left) | set(right))
    distance = Fraction(1, 2) * sum(
        (abs(left.get(cell, Fraction(0)) - right.get(cell, Fraction(0))) for cell in cells),
        Fraction(0),
    )
    return 1 - distance


# ---------------------------------------------------------------------------
# Worlds of records: the SDMetrics 0.33.1 report properties
# ---------------------------------------------------------------------------

NUMERICAL = "numerical"
CATEGORICAL = "categorical"
ID = "id"

#: Equal-width bins a number takes when it is paired with a category (SDMetrics' default).
_PAIR_BINS = 10

World = Mapping[str, Mapping[str, Sequence[Any]]]


@dataclass(frozen=True)
class TableMeta:
    """One table: its primary key (or ``None``) and the type of each column.

    A column is ``numerical``, ``categorical`` or ``id``. Key columns are ``id``, and no
    property but the diagnostics reads an ``id`` column.
    """

    name: str
    primary_key: Optional[str]
    columns: Mapping[str, str]


@dataclass(frozen=True)
class Relationship:
    """A foreign key: ``child_table.child_key`` names rows of ``parent_table.parent_key``."""

    parent_table: str
    parent_key: str
    child_table: str
    child_key: str


@dataclass(frozen=True)
class WorldMeta:
    """The tables of a world and the relationships between them."""

    tables: Tuple[TableMeta, ...]
    relationships: Tuple[Relationship, ...]

    def table(self, name: str) -> TableMeta:
        for table in self.tables:
            if table.name == name:
                return table
        raise KeyError(name)


@dataclass(frozen=True)
class PropertyScore:
    """A property's score, the mean of its ``parts``, and the parts it left out."""

    parts: Mapping[Tuple[str, ...], float]
    skipped: Tuple[Tuple[str, ...], ...] = ()

    @property
    def score(self) -> Optional[float]:
        if not self.parts:
            return None
        return float(sum(self.parts.values()) / len(self.parts))


@dataclass(frozen=True)
class DiagnosticScores:
    """The three diagnostic properties; 1.0 means no row broke a rule."""

    data_validity: float
    data_structure: float
    relationship_validity: float

    def properties(self) -> Dict[str, float]:
        return {
            "Data Validity": self.data_validity,
            "Data Structure": self.data_structure,
            "Relationship Validity": self.relationship_validity,
        }


@dataclass(frozen=True)
class QualityScores:
    """The four quality properties of a world, and its diagnostics."""

    column_shapes: PropertyScore
    column_pair_trends: PropertyScore
    cardinality: PropertyScore
    intertable_trends: PropertyScore
    diagnostic: DiagnosticScores

    def properties(self) -> Dict[str, Optional[float]]:
        return {
            "Column Shapes": self.column_shapes.score,
            "Column Pair Trends": self.column_pair_trends.score,
            "Cardinality": self.cardinality.score,
            "Intertable Trends": self.intertable_trends.score,
        }


def _clean(values: Sequence[Any]) -> List[Any]:
    out = list(values)
    for value in out:
        if value is None or (isinstance(value, float) and math.isnan(value)):
            raise ValueError("a missing value: these scores are defined for complete columns")
    return out


def _numbers(values: Sequence[Any]) -> "np.ndarray[Any, Any]":
    return np.asarray(_clean(values), dtype=np.float64)


def ks_complement_records(real: Sequence[Any], synthetic: Sequence[Any]) -> float:
    """SDMetrics KSComplement: ``1 - max_x |F_real(x) - F_synthetic(x)|`` on the records."""
    a, b = np.sort(_numbers(real)), np.sort(_numbers(synthetic))
    if a.size == 0 or b.size == 0:
        raise ValueError("a column with no records has no distribution")
    grid = np.concatenate([a, b])
    gap = np.abs(
        np.searchsorted(a, grid, side="right") / a.size
        - np.searchsorted(b, grid, side="right") / b.size
    )
    return float(1.0 - gap.max())


def _record_frequencies(values: Sequence[Any]) -> Dict[Any, float]:
    counted = Counter(_clean(values))
    total = sum(counted.values())
    if total == 0:
        raise ValueError("a column with no records has no frequencies")
    return {key: count / total for key, count in counted.items()}


def tv_complement_records(real: Sequence[Any], synthetic: Sequence[Any]) -> float:
    """SDMetrics TVComplement: ``1 - TVD`` over the categories either side holds."""
    a, b = _record_frequencies(real), _record_frequencies(synthetic)
    gap = sum(abs(a.get(key, 0.0) - b.get(key, 0.0)) for key in set(a) | set(b))
    return float(1.0 - gap / 2)


def _pearson(x: "np.ndarray[Any, Any]", y: "np.ndarray[Any, Any]") -> Optional[float]:
    if x.size < 2 or float(np.ptp(x)) == 0.0 or float(np.ptp(y)) == 0.0:
        return None
    return float(np.corrcoef(x, y)[0, 1])


def correlation_similarity_records(
    real_x: Sequence[Any],
    real_y: Sequence[Any],
    synthetic_x: Sequence[Any],
    synthetic_y: Sequence[Any],
) -> Optional[float]:
    """SDMetrics CorrelationSimilarity (Pearson): ``1 - |r_real - r_synthetic| / 2``.

    ``None`` when either side's ``r`` is undefined.
    """
    r_real = _pearson(_numbers(real_x), _numbers(real_y))
    r_synthetic = _pearson(_numbers(synthetic_x), _numbers(synthetic_y))
    if r_real is None or r_synthetic is None:
        return None
    return float(1.0 - abs(r_real - r_synthetic) / 2)


def contingency_similarity_records(
    real_x: Sequence[Any],
    real_y: Sequence[Any],
    synthetic_x: Sequence[Any],
    synthetic_y: Sequence[Any],
) -> float:
    """SDMetrics ContingencySimilarity: ``1 - TVD`` over the joint (x, y) frequencies."""
    a = _record_frequencies(list(zip(_clean(real_x), _clean(real_y), strict=True)))
    b = _record_frequencies(list(zip(_clean(synthetic_x), _clean(synthetic_y), strict=True)))
    gap = sum(abs(a.get(key, 0.0) - b.get(key, 0.0)) for key in set(a) | set(b))
    return float(1.0 - gap / 2)


def _bin_numbers(real: Sequence[Any], synthetic: Sequence[Any]) -> Tuple[List[int], List[int]]:
    """Cut two number columns into ten equal-width bins over the real range.

    The two end bins are open: a synthetic value below the real minimum lands in the first
    bin and one above the real maximum lands in the last, as SDMetrics bins them.
    """
    a, b = _numbers(real), _numbers(synthetic)
    low, high = float(a.min()), float(a.max())
    if high == low:
        return [0] * a.size, [0] * b.size
    inner = np.linspace(low, high, _PAIR_BINS + 1)[1:-1]
    return (
        [int(i) for i in np.digitize(a, inner)],
        [int(i) for i in np.digitize(b, inner)],
    )


def _pair_score(
    kinds: Tuple[str, str],
    real: Tuple[Sequence[Any], Sequence[Any]],
    synthetic: Tuple[Sequence[Any], Sequence[Any]],
) -> Optional[float]:
    """One column pair's score by the types of its two columns."""
    if kinds == (NUMERICAL, NUMERICAL):
        return correlation_similarity_records(real[0], real[1], synthetic[0], synthetic[1])
    columns: List[List[Any]] = [[], [], [], []]
    for slot, (kind, a, b) in enumerate(
        zip(kinds, (real[0], real[1]), (synthetic[0], synthetic[1]), strict=True)
    ):
        if kind == NUMERICAL:
            real_bins, synthetic_bins = _bin_numbers(a, b)
            columns[slot], columns[slot + 2] = list(real_bins), list(synthetic_bins)
        else:
            columns[slot], columns[slot + 2] = _clean(a), _clean(b)
    return contingency_similarity_records(columns[0], columns[1], columns[2], columns[3])


def _scored(meta: TableMeta) -> List[str]:
    return [name for name, kind in meta.columns.items() if kind in (NUMERICAL, CATEGORICAL)]


def column_shapes(real: World, synthetic: World, meta: WorldMeta) -> PropertyScore:
    """SDMetrics Column Shapes over every non-key column of every table."""
    parts: Dict[Tuple[str, ...], float] = {}
    for table in meta.tables:
        for column in _scored(table):
            a, b = real[table.name][column], synthetic[table.name][column]
            if table.columns[column] == NUMERICAL:
                parts[(table.name, column)] = ks_complement_records(a, b)
            else:
                parts[(table.name, column)] = tv_complement_records(a, b)
    return PropertyScore(parts)


def column_pair_trends(real: World, synthetic: World, meta: WorldMeta) -> PropertyScore:
    """SDMetrics Column Pair Trends over every pair of non-key columns within a table."""
    parts: Dict[Tuple[str, ...], float] = {}
    skipped: List[Tuple[str, ...]] = []
    for table in meta.tables:
        names = _scored(table)
        for i, first in enumerate(names):
            for second in names[i + 1 :]:
                score = _pair_score(
                    (table.columns[first], table.columns[second]),
                    (real[table.name][first], real[table.name][second]),
                    (synthetic[table.name][first], synthetic[table.name][second]),
                )
                key = (table.name, first, second)
                if score is None:
                    skipped.append(key)
                else:
                    parts[key] = score
    return PropertyScore(parts, tuple(skipped))


def _children_per_parent(world: World, relationship: Relationship) -> List[int]:
    parents = list(world[relationship.parent_table][relationship.parent_key])
    counted = Counter(world[relationship.child_table][relationship.child_key])
    return [counted.get(parent, 0) for parent in parents]


def cardinality(real: World, synthetic: World, meta: WorldMeta) -> PropertyScore:
    """SDMetrics Cardinality: KSComplement of the children per parent, per relationship."""
    parts: Dict[Tuple[str, ...], float] = {}
    for relationship in meta.relationships:
        parts[(relationship.parent_table, relationship.child_table)] = ks_complement_records(
            _children_per_parent(real, relationship),
            _children_per_parent(synthetic, relationship),
        )
    return PropertyScore(parts)


def _joined(world: World, meta: WorldMeta, relationship: Relationship) -> Dict[str, List[Any]]:
    """The child rows with the parent's non-key columns beside them, an inner join."""
    parent, child = meta.table(relationship.parent_table), meta.table(relationship.child_table)
    position = {key: index for index, key in enumerate(world[parent.name][relationship.parent_key])}
    keep = [
        index
        for index, key in enumerate(world[child.name][relationship.child_key])
        if key in position
    ]
    out: Dict[str, List[Any]] = {}
    for column in _scored(child):
        values = world[child.name][column]
        out[f"child.{column}"] = [values[i] for i in keep]
    foreign = world[child.name][relationship.child_key]
    for column in _scored(parent):
        values = world[parent.name][column]
        out[f"parent.{column}"] = [values[position[foreign[i]]] for i in keep]
    return out


def intertable_trends(real: World, synthetic: World, meta: WorldMeta) -> PropertyScore:
    """SDMetrics Intertable Trends: pair scores across a relationship, on the join."""
    parts: Dict[Tuple[str, ...], float] = {}
    skipped: List[Tuple[str, ...]] = []
    for relationship in meta.relationships:
        parent, child = meta.table(relationship.parent_table), meta.table(relationship.child_table)
        joined_real = _joined(real, meta, relationship)
        joined_synthetic = _joined(synthetic, meta, relationship)
        for parent_column in _scored(parent):
            for child_column in _scored(child):
                first, second = f"parent.{parent_column}", f"child.{child_column}"
                key = (parent.name, child.name, parent_column, child_column)
                if not joined_real[first] or not joined_synthetic[first]:
                    skipped.append(key)
                    continue
                score = _pair_score(
                    (parent.columns[parent_column], child.columns[child_column]),
                    (joined_real[first], joined_real[second]),
                    (joined_synthetic[first], joined_synthetic[second]),
                )
                if score is None:
                    skipped.append(key)
                else:
                    parts[key] = score
    return PropertyScore(parts, tuple(skipped))


def diagnostic_report(real: World, synthetic: World, meta: WorldMeta) -> DiagnosticScores:
    """SDMetrics DiagnosticReport: Data Validity, Data Structure and Relationship Validity."""
    validity: List[float] = []
    structure: List[float] = []
    for table in meta.tables:
        have = synthetic.get(table.name)
        if have is None:
            structure.append(0.0)
            validity.extend(0.0 for _ in _scored(table))
            if table.primary_key is not None:
                validity.append(0.0)
            continue
        named = set(real[table.name]) | set(have)
        structure.append(len(set(real[table.name]) & set(have)) / len(named))
        if table.primary_key is not None and table.primary_key in have:
            keys = list(have[table.primary_key])
            valid = [key for key in keys if key is not None]
            validity.append(len(set(valid)) / len(keys) if keys else 0.0)
        for column in _scored(table):
            if column not in have:
                validity.append(0.0)
                continue
            observed = _clean(have[column])
            reference = _clean(real[table.name][column])
            if not observed:
                validity.append(0.0)
            elif table.columns[column] == NUMERICAL:
                low, high = min(reference), max(reference)
                validity.append(sum(low <= value <= high for value in observed) / len(observed))
            else:
                allowed = set(reference)
                validity.append(sum(value in allowed for value in observed) / len(observed))
    integrity: List[float] = []
    for relationship in meta.relationships:
        parents = set(synthetic.get(relationship.parent_table, {}).get(relationship.parent_key, ()))
        children = list(synthetic.get(relationship.child_table, {}).get(relationship.child_key, ()))
        integrity.append(
            sum(child in parents for child in children) / len(children) if children else 0.0
        )

    def mean(values: List[float]) -> float:
        return float(sum(values) / len(values)) if values else 1.0

    return DiagnosticScores(mean(validity), mean(structure), mean(integrity))


def quality_report(real: World, synthetic: World, meta: WorldMeta) -> QualityScores:
    """All four quality properties and the diagnostics of one synthetic world against a real one."""
    return QualityScores(
        column_shapes=column_shapes(real, synthetic, meta),
        column_pair_trends=column_pair_trends(real, synthetic, meta),
        cardinality=cardinality(real, synthetic, meta),
        intertable_trends=intertable_trends(real, synthetic, meta),
        diagnostic=diagnostic_report(real, synthetic, meta),
    )
