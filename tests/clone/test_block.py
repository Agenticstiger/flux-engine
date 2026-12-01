# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The ``continuation`` block: what it reads, what it refuses and what it leaves out of genesis."""

from __future__ import annotations

import copy
import unicodedata
from dataclasses import replace
from fractions import Fraction
from typing import Any, Dict, List, Optional

import pytest

from flux_engine.clone import (
    CONTINUATION_KEY,
    NAMESPACE,
    ContinuationBlock,
    Hazard,
    continuation_member,
    read_continuation_block,
    without_continuation,
)
from flux_engine.core.errors import FluxError
from flux_engine.seam.dates import MOST_STATES
from flux_engine.seam.history import HistoryEntry
from tests.clone._world import EXPOSE, entry_of

pytestmark = pytest.mark.unit

ENTRY = entry_of()
SECOND = replace(entry_of(), emit="device_version", end=None)


def _read(raw: Any, entries: Optional[List[HistoryEntry]] = None) -> ContinuationBlock:
    return read_continuation_block(
        raw, histories=entries if entries is not None else [ENTRY, SECOND], where="continuation"
    )


def _one(**member: Any) -> Dict[str, Any]:
    return {"histories": [{"emit": EXPOSE, **member}]}


def test_a_block_reads_each_history_once_sorted_by_emit() -> None:
    block = _read(
        {
            "histories": [
                {"emit": "device_version", "dwell": {"mean": "40"}},
                {
                    "emit": EXPOSE,
                    "dwell": {"bins": ["10", "40"], "binWeights": ["1"], "open": "0.1"},
                    "end": {
                        "given": "plan",
                        "states": {"pro": "0.05", "basic": "0.2"},
                        "otherwise": "0.1",
                    },
                },
            ]
        }
    )
    assert [held.emit for held in block.histories] == ["device_version", EXPOSE]
    rule = block.rule_for(EXPOSE)
    assert rule is not None and rule.end is not None and rule.dwell is not None
    assert rule.end.states == (("basic", "0.2"), ("pro", "0.05"))
    assert block.rule_for("customer") is None


def test_a_hazard_is_one_per_level_or_one_for_every_level() -> None:
    flat = Hazard(per_year="0.25")
    by_level = Hazard(given="plan", states=(("basic", "0.2"),), otherwise="0.1")
    assert flat.for_level("basic") == flat.for_level(None) == Fraction("0.25")
    assert by_level.for_level("basic") == Fraction("0.2")
    assert by_level.for_level("pro") == by_level.for_level(None) == Fraction("0.1")
    assert Hazard(given="plan", states=(("basic", "0.2"),)).for_level("pro") == 0


def test_the_block_has_a_canonical_document_and_a_digest_that_follows_it() -> None:
    first = _read(
        {
            "histories": [
                {"emit": EXPOSE, "end": {"hazardPerYear": "0.10"}, "dwell": {"mean": "30"}},
                {"emit": "device_version"},
            ]
        }
    )
    second = _read(
        {
            "histories": [
                {"emit": "device_version"},
                {"dwell": {"mean": "30"}, "end": {"hazardPerYear": "0.10"}, "emit": EXPOSE},
            ]
        }
    )
    assert first.as_document() == second.as_document()
    assert first.as_document() == {
        "histories": [
            {"emit": "device_version"},
            {"emit": EXPOSE, "dwell": {"mean": "30"}, "end": {"hazardPerYear": "0.10"}},
        ]
    }
    assert first.digest() == second.digest() and first.digest().startswith("sha256:")
    other = _read(_one(end={"hazardPerYear": "0.11"}, dwell={"mean": "30"}))
    assert other.digest() != first.digest()
    assert _read({"histories": []}).as_document() == {"histories": []}


def test_the_default_when_a_member_is_absent_is_written_as_absent() -> None:
    document = _read(_one()).as_document()
    assert document == {"histories": [{"emit": EXPOSE}]}


def test_without_continuation_returns_a_deep_copy_without_the_block() -> None:
    simulation = {
        "kind": "Simulation",
        "extensions": {
            NAMESPACE: {
                "history": [{"emit": EXPOSE}],
                CONTINUATION_KEY: {"histories": [{"emit": EXPOSE}]},
            },
            "other/1": {CONTINUATION_KEY: "not ours"},
        },
    }
    held = copy.deepcopy(simulation)
    found = without_continuation(simulation)
    assert simulation == held, "the document it was given is not touched"
    assert CONTINUATION_KEY not in found["extensions"][NAMESPACE]
    assert found["extensions"][NAMESPACE]["history"] == [{"emit": EXPOSE}]
    assert found["extensions"]["other/1"] == {CONTINUATION_KEY: "not ours"}
    found["extensions"][NAMESPACE]["history"].append("changed")
    assert simulation == held, "a deep copy shares nothing"
    assert continuation_member(simulation) == {"histories": [{"emit": EXPOSE}]}
    assert continuation_member(found) is None


def test_without_continuation_leaves_a_document_with_no_block_as_it_is() -> None:
    for document in ({}, {"extensions": {}}, {"extensions": {NAMESPACE: {"history": []}}}):
        assert without_continuation(document) == document
        assert without_continuation(document) is not document
        assert continuation_member(document) is None


_MANY = {str(n): "0.1" for n in range(MOST_STATES + 1)}
_COMPOSED, _DECOMPOSED = "café", unicodedata.normalize("NFD", "café")

#: Each case is a block, the entries it is read against (by name), the key a refusal names.
REFUSED = [
    ("a block that is not a mapping", [], None, "continuation"),
    ("a block with a key it does not carry", {"histories": [], "tempo": 1}, None, "tempo"),
    ("histories that is not a list", {"histories": {"emit": EXPOSE}}, None, "histories"),
    ("an entry that is not a mapping", {"histories": ["x"]}, None, "histories[0]"),
    ("an entry with a key it does not carry", _one(lengths="x"), None, "lengths"),
    ("an entry with no emit", {"histories": [{"dwell": {"mean": "3"}}]}, None, "emit"),
    ("an emit with no history entry", {"histories": [{"emit": "ghost"}]}, None, "ghost"),
    ("an emit listed twice", {"histories": [{"emit": EXPOSE}, {"emit": EXPOSE}]}, None, "twice"),
    ("a dwell that is no mapping", _one(dwell="soon"), None, "dwell"),
    ("a dwell that mixes forms", _one(dwell={"mean": "5", "bins": ["1", "2"]}), None, "mixes"),
    (
        "a dwell with a negative edge",
        _one(dwell={"bins": ["-1", "5"], "binWeights": ["1"]}),
        None,
        "dwell.bins",
    ),
    ("a dwell with a key of none", _one(dwell={"kind": "x"}), None, "dwell"),
    (
        "a family on a column that is not tracked",
        _one(dwell={"given": "channel", "states": {"web": {"mean": "5"}}}),
        None,
        "dwell.given",
    ),
    ("an end that is not a mapping", _one(end="often"), None, "end"),
    ("an end with a key it does not carry", _one(end={"rate": "0.1"}), None, "rate"),
    (
        "an end on a history that declares none",
        {"histories": [{"emit": "device_version", "end": {"hazardPerYear": "0.1"}}]},
        None,
        "end",
    ),
    ("a hazard below zero", _one(end={"hazardPerYear": "-0.1"}), None, "end.hazardPerYear"),
    ("a hazard that is a float", _one(end={"hazardPerYear": 0.1}), None, "end.hazardPerYear"),
    ("a hazard that is an integer", _one(end={"hazardPerYear": 1}), None, "end.hazardPerYear"),
    (
        "a hazard that is not a number",
        _one(end={"hazardPerYear": "often"}),
        None,
        "end.hazardPerYear",
    ),
    ("a hazard of too many digits", _one(end={"hazardPerYear": "0." + "1" * 1001}), None, "digits"),
    (
        "hazardPerYear beside given",
        _one(end={"hazardPerYear": "0.1", "given": "plan"}),
        None,
        "hazardPerYear",
    ),
    (
        "given that names no tracked column",
        _one(end={"given": "channel", "otherwise": "0.1"}),
        None,
        "end.given",
    ),
    (
        "an end with neither hazardPerYear nor given",
        _one(end={"states": {"basic": "0.1"}}),
        None,
        "end",
    ),
    ("given with no states and no otherwise", _one(end={"given": "plan"}), None, "end"),
    (
        "states that is no mapping",
        _one(end={"given": "plan", "states": ["basic"]}),
        None,
        "end.states",
    ),
    (
        "a state with an empty name",
        _one(end={"given": "plan", "states": {"": "0.1"}}),
        None,
        "end.states",
    ),
    (
        "a state whose hazard is not a decimal",
        _one(end={"given": "plan", "states": {"basic": "x"}}),
        None,
        "end.states['basic']",
    ),
    (
        "an otherwise that is not a decimal",
        _one(end={"given": "plan", "otherwise": -1}),
        None,
        "end.otherwise",
    ),
    (
        "one state written twice after NFC",
        _one(end={"given": "plan", "states": {_COMPOSED: "0.1", _DECOMPOSED: "0.2"}}),
        None,
        "twice",
    ),
    (
        "more states than a family lists",
        _one(end={"given": "plan", "states": _MANY}),
        None,
        "states",
    ),
]


@pytest.mark.parametrize(
    ("raw", "key"), [(case[1], case[3]) for case in REFUSED], ids=[case[0] for case in REFUSED]
)
def test_a_refusal_is_flx_3403_and_names_the_emit_and_the_key(raw: Any, key: str) -> None:
    with pytest.raises(FluxError) as caught:
        _read(raw)
    assert caught.value.code.code == "FLX-3403"
    text = str(caught.value)
    assert key in text, text
    listed = raw.get("histories") if isinstance(raw, dict) else None
    if isinstance(listed, list) and listed and isinstance(listed[0], dict):
        named = listed[0].get("emit")
        if named in (EXPOSE, "device_version", "ghost"):
            assert named in text, text


def test_a_hazard_in_a_family_of_states_reads_decimal_texts_up_to_the_most_digits() -> None:
    long = "0." + "1" * 900
    block = _read(_one(end={"given": "plan", "states": {"basic": long}}))
    rule = block.rule_for(EXPOSE)
    assert rule is not None and rule.end is not None and rule.end.states == (("basic", long),)


def test_a_dwell_family_reads_as_a_lifetime_reads_one() -> None:
    block = _read(
        _one(
            dwell={
                "given": "plan",
                "states": {
                    "basic": {"mean": "30"},
                    "pro": {"bins": ["5", "60"], "binWeights": ["1"]},
                },
                "otherwise": {"mean": "90", "open": "0.5"},
            }
        )
    )
    rule = block.rule_for(EXPOSE)
    assert rule is not None and rule.dwell is not None
    assert block.as_document()["histories"][0]["dwell"]["given"] == "plan"


# -- a refusal repeats no declared value at full length -----------------------------------------------

LONG_TEXT = "q" * 500


def _long_cases() -> List[Any]:
    return [
        pytest.param(_one(end={"hazardPerYear": LONG_TEXT}), id="a hazard that is not a decimal"),
        pytest.param(
            _one(end={"hazardPerYear": "9" * 1500}), id="a hazard of more than the most digits"
        ),
        pytest.param(
            _one(end={"hazardPerYear": "0.1", LONG_TEXT: 1}), id="a key the end does not carry"
        ),
        pytest.param(
            _one(end={"given": LONG_TEXT, "states": {"a": "0.1"}}),
            id="an end given that is not tracked",
        ),
        pytest.param(
            _one(end={"given": "plan", "states": {LONG_TEXT: "x" + LONG_TEXT}}),
            id="a state whose hazard is not a decimal",
        ),
        pytest.param(
            _one(dwell={"given": LONG_TEXT, "states": {"a": {"mean": "1"}}}),
            id="a dwell given that is not tracked",
        ),
        pytest.param(_one(**{LONG_TEXT: 1}), id="a key an entry does not carry"),
        pytest.param({"histories": [{"emit": LONG_TEXT}]}, id="an emit with no history entry"),
        pytest.param({LONG_TEXT: 1, "histories": []}, id="a key the block does not carry"),
    ]


@pytest.mark.parametrize("raw", _long_cases())
def test_a_refusal_never_repeats_a_declared_value_at_full_length(raw: Any) -> None:
    with pytest.raises(FluxError) as caught:
        _read(raw)
    message = str(caught.value)
    assert caught.value.code.code == "FLX-3403"
    # Not the whole value, and not even a long run of it: at most sixteen characters of it.
    assert "q" * 17 not in message and "9" * 17 not in message and "x" * 17 not in message
    assert len(message) < 400


def test_a_refusal_keeps_the_first_sixteen_characters_of_a_value_and_says_it_was_cut() -> None:
    with pytest.raises(FluxError) as caught:
        _read(_one(end={"hazardPerYear": LONG_TEXT}))
    assert repr("q" * 16) + "..." in str(caught.value)
    with pytest.raises(FluxError) as caught:
        _read(_one(end={"hazardPerYear": "short"}))
    assert "'short'" in str(caught.value) and "..." not in str(caught.value)
