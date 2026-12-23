# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""``plan.json``'s key for a plan in which a link reads the row it names (ADR 0017 section 8).

``linkedRows: "named"`` says that the ``asOf`` entry of an emit with no rule dates what the rules of
other emits read through its link, as the entry of an emit with a rule does. It is present only when
a rule reads through such a link, so every other plan keeps its bytes and its planDigest. A recorded
plan without it replays the reads it was made with
(:func:`flux_engine.stages.apply.plan_linked_rows`).
"""

from __future__ import annotations

from typing import Any, Dict, Iterable

__all__ = ["LINKED_ROWS_NAMED", "LINKED_ROWS_PLAN_KEY", "linked_row_entries"]

LINKED_ROWS_PLAN_KEY = "linkedRows"
LINKED_ROWS_NAMED = "named"


def linked_row_entries(plans: Iterable[Any]) -> Dict[str, Any]:
    """``linkedRows``, only when a rule reads through the entry of an emit with no rule.

    The related *plans* keep such an entry only then
    (:func:`flux_engine.generator.relations.relate_plans`).
    """
    if any(plan.rules is not None and plan.rules.only_dates for plan in plans):
        return {LINKED_ROWS_PLAN_KEY: LINKED_ROWS_NAMED}
    return {}
