# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""A history file that tracks a foreign key into a table the profile releases whole.

``init`` declares the table's keys as the key's levels, as for a history it infers, unless what
keeps an inferred history from tracking the key holds it: a rule sets it, it counts NULL, it is
drawn given another column, or another column is drawn given it. Then the file is refused, and
the message names the history, the column, the table and the reason, and no count.
"""

from __future__ import annotations

from typing import Any, Dict, Optional

import pytest

from flux_engine.author.columns import ColumnPlan
from flux_engine.author.history import DeclaredKeyHeld, declare_tracked_keys

pytestmark = pytest.mark.unit

ENTRY = {"emit": "lease", "tracked": [{"column": "plant_id"}]}
CATALOGUES = {"plant_id": ("plant", ("1", "2", "3"))}


def _plans(
    key: Optional[Dict[str, Any]] = None, other: Optional[Dict[str, Any]] = None
) -> Dict[str, ColumnPlan]:
    return {
        "plant_id": ColumnPlan("plant_id", dict(key or {})),
        "zone": ColumnPlan("zone", dict(other or {})),
    }


def _refusal(plans: Dict[str, ColumnPlan], set_by_rules: frozenset = frozenset()) -> str:
    with pytest.raises(DeclaredKeyHeld) as held:
        declare_tracked_keys(ENTRY, plans, CATALOGUES, set_by_rules)
    message = str(held.value)
    assert "'lease'" in message and "tracks 'plant_id'" in message and "'plant'" in message
    return message


def test_a_free_key_takes_the_tables_keys() -> None:
    plans = _plans({"nullFraction": "0"})
    assert declare_tracked_keys(ENTRY, plans, CATALOGUES)
    declaration = plans["plant_id"].declaration
    assert list(declaration["levels"]) == ["1", "2", "3"] and "nullFraction" not in declaration


def test_a_key_a_rule_sets_is_refused() -> None:
    assert "a rule, a dependency or a copy" in _refusal(_plans(), frozenset({"plant_id"}))


def test_a_key_that_counts_null_is_refused() -> None:
    assert "declares a nullFraction" in _refusal(_plans({"nullFraction": "0.05"}))


def test_a_key_drawn_given_another_column_is_refused() -> None:
    assert "it is drawn given another column" in _refusal(_plans({"given": "zone"}))


def test_a_key_another_column_is_drawn_given_is_refused() -> None:
    message = _refusal(_plans(other={"given": "plant_id"}))
    assert "another column is drawn given it" in message
