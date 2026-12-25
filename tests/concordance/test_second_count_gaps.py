# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""What ``verify`` does not count as the second count does, each held by a test that fails once the
gap is closed."""

from __future__ import annotations

import pytest

from flux_engine.concordance.date_facts import date_shares
from flux_engine.concordance.history_checks import rows_as_of
from flux_engine.concordance.integrity import link_integrity
from flux_engine.concordance.rule_shares import stored_rows
from flux_engine.core.errors import get
from flux_engine.generator.rules import model_from_contract
from flux_engine.seam.date_lines import contract_step, date_lines
from flux_engine.seam.dates import read_lifetimes_block, read_within_block
from flux_engine.seam.keys import compile_keys

from .second_count import date_lines as second_date_lines
from .second_count import period_start_past_end
from .test_second_count_rows import _load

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


def _dated(name, relationships=()):
    columns = {f"{name}_id": "INT", "opened_on": "DATE", "closed_on": "DATE"}
    if relationships:
        columns["bed_id"] = "INT"
    return {
        "exposeId": name,
        "contract": {"schema": [{"name": c, "type": t} for c, t in columns.items()]},
        "semantics": {"relationships": list(relationships)},
    }


@pytest.mark.xfail(
    strict=True,
    raises=AssertionError,
    reason="a period that starts after its parent's end: verify holds it; the decided reading is "
    "that a period's start lies within the parent's lifetime, so the row breaks the line",
)
def test_a_period_that_starts_after_its_parent_s_end_breaks_the_line() -> None:
    link = {
        "name": "bed",
        "to": "bed",
        "fromColumns": ["bed_id"],
        "toColumns": ["bed_id"],
        "cardinality": "many_to_one",
        "joinType": "left",
    }
    contract = {
        "fluidVersion": "0.7.7",
        "kind": "DataProduct",
        "id": "garden.plantings",
        "exposes": [_dated("bed"), _dated("planting", [link])],
    }
    lifetimes = [
        {"emit": name, "start": "opened_on", "end": "closed_on"} for name in ("bed", "planting")
    ]
    within = [{"emit": "planting", "relationship": "bed", "lifetime": True}]
    rows = {
        "bed": [[1, "2023-01-01", "2023-06-30"]],
        "planting": [[1, "2024-01-01", "2023-03-01", 1]],
    }
    emits, code = frozenset(rows), get("FLX-3105")
    planned = date_lines(
        read_lifetimes_block(lifetimes, emits=emits, where="lifetimes", code=code),
        read_within_block(within, emits=emits, where="within", code=code),
        contract_step(contract),
    )
    model = model_from_contract(contract)
    types = {
        expose["exposeId"]: {c["name"]: c["type"] for c in expose["contract"]["schema"]}
        for expose in contract["exposes"]
    }
    stored = {n: stored_rows(model, n, list(types[n]), held) for n, held in rows.items()}
    shares = date_shares(planned, rows_as_of(model, stored, (), ()))
    found = {share.rule_id: share.holds for share in shares if share.expose_id == "planting"}
    held = found.get("within:bed.lifetime")
    # Not assertions: the expected failure below waits for one.
    if held is None or held.total != 1:
        pytest.fail("verify does not cover the row")
    bundle = {
        "kind": "Simulation",
        "spec": {"emits": [{"exposeId": n, "productRef": contract["id"]} for n in rows]},
        "extensions": {"com.agentics.flux/1": {"lifetimes": lifetimes, "within": within}},
    }
    duck = {n: {c: {"INT": "INTEGER"}.get(t, t) for c, t in types[n].items()} for n in types}
    con = _load(rows, duck)
    second = second_date_lines(con, contract, bundle, "planting")["within:bed.lifetime"]
    past = period_start_past_end(con, contract, bundle, "planting")["within:bed.lifetime"]
    if (second, past) != ((0, 0, 1), 1):
        pytest.fail(f"the second count does not break the row: {second}, {past}")
    assert held.satisfied == 0
