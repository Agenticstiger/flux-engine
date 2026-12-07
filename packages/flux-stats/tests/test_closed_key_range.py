# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""A key's range is closed: ``min == max`` is one key (SEAM-FIDELITY-SPEC section 1).

Pinned here:

* the expose read from a contract names the columns that are a whole key on their own:
  a primary or unique entity's column, the one column a relationship targets, and the one
  column of a ``one_to_one`` relationship, the last two unless the expose keeps a validity
  window;
* a key's range of one value parses, and a range of any other column with ``min == max``
  is still refused, as is an inverted key range.
"""

from __future__ import annotations

import copy
from typing import Any, Dict

import pytest

from flux_stats.errors import FluxError
from flux_stats.fidelity import expose_from_contract, parse_fidelity_block

pytestmark = pytest.mark.unit

#: A gym, its members and their lockers, and a history of the gym's opening hours.
CONTRACT: Dict[str, Any] = {
    "fluidVersion": "0.7.7",
    "exposes": [
        {
            "exposeId": "gym",
            "contract": {
                "schema": [
                    {"name": "gym_id", "type": "INT"},
                    {"name": "code", "type": "STRING"},
                    {"name": "city", "type": "STRING"},
                ]
            },
            "semantics": {
                "entities": [
                    {"name": "gym", "type": "primary", "expr": "gym_id"},
                    {"name": "gym_code", "type": "unique", "expr": "code"},
                ]
            },
        },
        {
            "exposeId": "member",
            "contract": {
                "schema": [
                    {"name": "member_id", "type": "INT"},
                    {"name": "gym_id", "type": "INT"},
                    {"name": "locker_id", "type": "INT"},
                    {"name": "dues", "type": "DECIMAL(8,2)"},
                ]
            },
            "semantics": {
                "entities": [{"name": "member", "type": "primary", "expr": "member_id"}],
                "relationships": [
                    {
                        "name": "gym",
                        "to": "gym",
                        "fromColumns": ["gym_id"],
                        "toColumns": ["gym_id"],
                        "cardinality": "many_to_one",
                    },
                    {
                        "name": "locker",
                        "to": "locker",
                        "fromColumns": ["locker_id"],
                        "toColumns": ["locker_id"],
                        "cardinality": "one_to_one",
                    },
                    {
                        "name": "hours",
                        "to": "hours",
                        "fromColumns": ["gym_id"],
                        "toColumns": ["gym_id"],
                        "cardinality": "many_to_one",
                    },
                ],
            },
        },
        {
            "exposeId": "locker",
            "contract": {"schema": [{"name": "locker_id", "type": "INT"}]},
        },
        {
            "exposeId": "hours",
            "contract": {
                "schema": [
                    {"name": "gym_id", "type": "INT"},
                    {"name": "opens", "type": "STRING"},
                    {"name": "valid_from", "type": "DATE"},
                    {"name": "valid_to", "type": "DATE"},
                ]
            },
            "semantics": {
                "entities": [{"name": "gym", "type": "natural", "expr": "gym_id"}],
                "dimensions": [
                    {"name": "valid_from", "typeParams": {"validityParams": {"isStart": True}}},
                    {"name": "valid_to", "typeParams": {"validityParams": {"isEnd": True}}},
                ],
            },
        },
    ],
}

BLOCK: Dict[str, Any] = {
    "encoding": {"fractionalBits": 4, "rounding": "floor"},
    "records": {"min": 1, "max": 1},
    "columns": {
        "gym_id": {"range": {"min": "7", "max": "7"}},
        "city": {"support": {"values": ["leeds"]}, "maxCardinality": 1},
    },
    "properties": [
        {"property": "support", "column": "city", "tolerance": {"type": "count", "max": 0}},
    ],
    "budget": {"maxChecksPerState": 1, "maxStateAge": "P1D"},
    "failureAction": "withholdBundle",
}


@pytest.mark.parametrize(
    ("expose_id", "keys"),
    [
        ("gym", ("code", "gym_id")),
        ("member", ("locker_id", "member_id")),
        ("locker", ("locker_id",)),
        ("hours", ()),
    ],
)
def test_the_expose_names_the_columns_that_are_a_whole_key(expose_id: str, keys: Any) -> None:
    """A relationship's target column is a key, unless the target keeps a validity window."""
    assert expose_from_contract(CONTRACT, expose_id).key_columns == keys


def test_a_key_range_of_one_value_is_one_key() -> None:
    block = parse_fidelity_block(copy.deepcopy(BLOCK), expose=expose_from_contract(CONTRACT, "gym"))
    declared = block.columns["gym_id"]
    assert declared.lower == declared.upper == 7
    assert declared.interval.width == 0


@pytest.mark.parametrize(
    ("column", "bounds"),
    [
        ("city", {"min": "7", "max": "7"}),  # not a key: a range keeps max above min
        ("gym_id", {"min": "8", "max": "7"}),  # a key range is closed, never inverted
    ],
)
def test_an_empty_or_inverted_range_is_still_refused(column: str, bounds: Any) -> None:
    raw = copy.deepcopy(BLOCK)
    raw["columns"][column] = {"range": bounds}
    raw["properties"] = []
    with pytest.raises(FluxError) as caught:
        parse_fidelity_block(raw, expose=expose_from_contract(CONTRACT, "gym"))
    assert caught.value.code.code == "FLX-5030"
    assert "empty or inverted" in str(caught.value)


def test_an_expose_that_names_no_key_reads_as_before() -> None:
    """A stand-in expose without ``key_columns`` keeps the old rule for every column."""
    from flux_stats.fidelity import DeclaredExpose

    expose = DeclaredExpose(expose_id="gym", column_names=("gym_id", "code", "city"))
    raw = copy.deepcopy(BLOCK)
    with pytest.raises(FluxError) as caught:
        parse_fidelity_block(raw, expose=expose)
    assert caught.value.code.code == "FLX-5030"


def test_a_contract_of_a_fluid_version_that_declares_no_keys_names_none() -> None:
    older = {**copy.deepcopy(CONTRACT), "fluidVersion": "0.7.3"}
    assert expose_from_contract(older, "gym").key_columns == ()


def test_a_repeated_expose_id_is_read_from_its_first_entry() -> None:
    """A later entry of the same id adds no key, as the first of a repeated id wins."""
    repeated = copy.deepcopy(CONTRACT)
    later = copy.deepcopy(repeated["exposes"][2])  # locker, which names no key of its own
    later["semantics"] = {
        "relationships": [
            {
                "name": "gym",
                "to": "gym",
                "fromColumns": ["city"],
                "toColumns": ["city"],
                "cardinality": "one_to_one",
            }
        ]
    }
    repeated["exposes"].append(later)
    assert expose_from_contract(repeated, "gym").key_columns == ("code", "gym_id")


def test_a_key_of_several_columns_names_no_whole_key() -> None:
    several = copy.deepcopy(CONTRACT)
    several["exposes"][2]["contract"]["schema"].append({"name": "", "type": "INT"})
    link = several["exposes"][1]["semantics"]["relationships"][1]
    link["fromColumns"], link["toColumns"] = ["locker_id", ""], ["locker_id", ""]
    assert expose_from_contract(several, "member").key_columns == ("member_id",)
    assert expose_from_contract(several, "locker").key_columns == ()


def test_a_one_to_one_relationship_to_no_expose_names_no_key() -> None:
    dangling = copy.deepcopy(CONTRACT)
    dangling["exposes"][1]["semantics"]["relationships"][1]["to"] = "nowhere"
    assert expose_from_contract(dangling, "member").key_columns == ("member_id",)
