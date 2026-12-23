# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""``plan.json``'s key for a plan in which a link reads the row it names (ADR 0017 section 8).

``linkedRows: "named"`` says two things. The ``asOf`` entry of an emit with no rule dates what the
rules of other emits read through its link, as the entry of an emit with a rule does. And a version
row of a history reads, through a foreign key the history carries, the row that key names, the one the
entity's first version picked. It is present only when something reads through such a link, so every
other plan keeps its bytes and its planDigest. A recorded plan without it replays the reads it was
made with (:func:`flux_engine.stages.apply.plan_linked_rows`).
"""

from __future__ import annotations

from typing import Any, Dict, Iterable

from flux_engine.generator.relations import reads_carried_key

__all__ = ["LINKED_ROWS_NAMED", "LINKED_ROWS_PLAN_KEY", "linked_row_entries"]

LINKED_ROWS_PLAN_KEY = "linkedRows"
LINKED_ROWS_NAMED = "named"


def linked_row_entries(plans: Iterable[Any]) -> Dict[str, Any]:
    """``linkedRows``, only when something reads through the entry of an emit with no rule, or a carried key.

    The related *plans* keep such an entry, and mark such a key, only then
    (:func:`flux_engine.generator.relations.relate_plans`).
    """
    if any(
        (plan.rules is not None and plan.rules.only_dates) or reads_carried_key(plan)
        for plan in plans
    ):
        return {LINKED_ROWS_PLAN_KEY: LINKED_ROWS_NAMED}
    return {}
