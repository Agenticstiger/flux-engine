# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""What no line of ``verify`` counts, each held by a test that fails once the gap is closed."""

from __future__ import annotations

import importlib

import pytest

from flux_engine.concordance.integrity import link_integrity
from flux_engine.concordance.rule_shares import RuleSource, score_rules, stored_rows
from flux_engine.generator.rules import model_from_contract
from flux_engine.seam.history import history_entries_of
from flux_engine.seam.keys import compile_keys

from .second_count import worlds_history as worlds

#: Registers the error codes the history reader refuses with.
importlib.import_module("flux_engine.stages.verify")

pytestmark = pytest.mark.unit

_PAIR = ["site", "number"]
_SCHEMA = [{"name": name, "type": "INT"} for name in _PAIR]
_CONTRACT = {
    "fluidVersion": "0.7.7",
    "kind": "DataProduct",
    "id": "garden.beds",
    "exposes": [
        {"exposeId": "bed", "contract": {"schema": _SCHEMA}},
        {
            "exposeId": "plant",
            "contract": {"schema": _SCHEMA},
            "semantics": {
                "relationships": [
                    {
                        "name": "bed",
                        "to": "bed",
                        "fromColumns": _PAIR,
                        "toColumns": _PAIR,
                        "cardinality": "many_to_one",
                        "joinType": "left",
                    }
                ]
            },
        },
    ],
}


@pytest.mark.xfail(
    strict=True,
    raises=AssertionError,
    reason="a half filled two-part key under a left join: no check",
)
def test_a_half_filled_key_under_a_left_join_is_counted() -> None:
    (link,) = compile_keys(_CONTRACT).expose("plant").relationships
    found = link_integrity(link, _PAIR, [[1, None]], _PAIR, [[1, 2]])
    assert not found.whole


@pytest.mark.xfail(
    strict=True,
    raises=AssertionError,
    reason="an open last version that carries the end value: the entity passes one_current",
)
def test_an_open_version_that_carries_the_end_value_breaks_one_current() -> None:
    variant = "next start, last version closed"
    tables = worlds.right_rows(0, variant)
    columns = list(worlds.TYPES["vehicle_version"])
    # The first vehicle has ended: its last version carries the value and is closed. Open it.
    last = [row for row in tables["vehicle_version"] if row[columns.index("vehicle_id")] == 0][-1]
    if last[columns.index("status")] != "retired" or not last[columns.index("valid_to")]:
        # Not an assertion: the expected failure below waits for one.
        pytest.fail("the world's first vehicle has not ended")
    last[columns.index("valid_to")] = None
    model = model_from_contract(worlds.CONTRACT)
    stored = {
        name: stored_rows(model, name, list(worlds.TYPES[name]), rows)
        for name, rows in tables.items()
    }
    entry = worlds.history(variant)
    extension = {"history": {key: value for key, value in entry.items() if key != "emit"}}
    source = RuleSource(
        extension=extension, histories=history_entries_of(extension, "vehicle_version")
    )
    found = score_rules(worlds.CONTRACT, "vehicle_version", stored, source)
    (held,) = [s.holds for s in found.shares if s.rule_id == "history:one_current"]
    assert (held.satisfied, held.total) == (7, 8)
