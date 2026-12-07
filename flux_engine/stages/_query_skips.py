# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The consumer questions ``verify`` does not run against a profile whose figures were moved.

A profile that holds a ``confidentiality`` block (PROFILE-SPEC.md section 5c) was released with its
numbers moved: a ``scale`` multiplied a column's amounts, a ``shift`` moved its dates, a ``permute``
renamed its levels, and a perturbed statistic publishes cells that carry noise. A question that asks
for an absolute figure of such a release asks for something the release does not hold, so it is not
run against the profile and the scorecard names it as ``skipped``. The rule is fail-closed:

* a question that references a transformed column is skipped unless it is one of the provably
  relative forms: a count or share of rows (``COUNT``, ``IS NULL``, the rows of the question's own
  select), a ratio of two aggregates over columns of one ``scale`` family, or an order comparison
  between two columns of one ``shift`` family, or a ``scale`` column set against a summary of a
  column of its family (``amount > (SELECT AVG(amount) ...)``). A negation, a function, arithmetic, a case, a cast, a
  window and every form that cannot be resolved to one column of one expose is skipped; and
* a question whose target is a statistic whose pointer the block marks perturbed is skipped when it
  carries no tolerance (its own, or for a held-out query the registry's ``heldOutTolerance``): an
  exact count of a statistic that is published with noise.

A tolerance lifts the second rule only. A skipped question is in no share and neither meets nor
misses a threshold. The note names the column or the pointer and never a value. A profile without
the block skips nothing, and its rows are what they were.
"""

from __future__ import annotations

from dataclasses import replace
from fractions import Fraction
from typing import Dict, Mapping, Optional, Sequence, Tuple

from flux_engine.concordance.queries import _NOT_ANSWERED, QueryRow
from flux_engine.consumers._relative import absolute_value_of
from flux_engine.consumers.check import CheckedQuery
from flux_engine.consumers.outcome import SKIPPED
from flux_engine.consumers.schema import BundleSchema
from flux_engine.seam.consumers import ConsumerQuery, ConsumerRegistry
from flux_stats.confidentiality import Confidentiality
from flux_stats.profile import Profile

__all__ = ["skip_rows", "skipped_queries"]


def _perturbed_target(
    block: Confidentiality, profile: Profile, query: ConsumerQuery
) -> Optional[str]:
    """The pointer of the first statistic that is *query*'s target and is marked perturbed."""
    perturbed = block.perturbed_at()
    for position, entry in enumerate(profile.queries):
        if entry.name != query.id:
            continue
        for index in range(len(entry.statistics)):
            pointer = f"/queries/{position}/statistics/{index}"
            if pointer in perturbed:
                return pointer
    return None


def _tolerance_of(registry: ConsumerRegistry, query: ConsumerQuery) -> Optional[Fraction]:
    if query.tolerance is None and query.held_out:
        return registry.calibration.held_out_tolerance
    return query.tolerance


def _note(
    registry: ConsumerRegistry,
    query: ConsumerQuery,
    profile: Profile,
    checked: Optional[CheckedQuery],
    schema: BundleSchema,
) -> Optional[str]:
    block = profile.confidentiality
    if block is None:
        return None
    if checked is not None:
        column = absolute_value_of(block, checked, schema)
        if column is not None:
            return f"names an absolute value of a transformed column {column}"
    if _tolerance_of(registry, query) is None:
        pointer = _perturbed_target(block, profile, query)
        if pointer is not None:
            return f"names an exact figure of a perturbed statistic {pointer}"
    return None


def skipped_queries(
    registry: ConsumerRegistry,
    checked: Sequence[CheckedQuery],
    schema: BundleSchema,
    pinned: Optional[Profile],
    held_out: Optional[Profile],
) -> Dict[str, str]:
    """The note of each query that is not run against its profile, by query id.

    A calibration query reads the pinned profile's block and a held-out query the held-out
    profile's, as each takes its target from that profile.
    """
    by_id = {item.id: item for item in checked}
    skipped: Dict[str, str] = {}
    for query in registry.queries:
        profile = held_out if query.held_out else pinned
        if profile is None:
            continue
        note = _note(registry, query, profile, by_id.get(query.id), schema)
        if note is not None:
            skipped[query.id] = note
    return skipped


def skip_rows(rows: Tuple[QueryRow, ...], skipped: Mapping[str, str]) -> Tuple[QueryRow, ...]:
    """*rows* with each skipped query's row holding no count, rate or target, and its note.

    A row that failed to run (``crashed``, ``timedOut``, ``error`` and the like) stays as it was.
    """
    if not skipped:
        return rows
    return tuple(
        (
            replace(
                row,
                rows=None,
                unit_rows=None,
                rate=None,
                target=None,
                gap=None,
                status=SKIPPED,
                met=None,
                reason=skipped[row.name],
                groups=(),
            )
            if row.name in skipped and row.status not in _NOT_ANSWERED
            else row
        )
        for row in rows
    )
