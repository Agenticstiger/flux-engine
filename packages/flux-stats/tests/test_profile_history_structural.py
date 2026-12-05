# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""A tracked column's ``structural`` pairs (format 1-6-0, PROFILE-SPEC.md sections 3a and 5).

A pair names a move the source rules out. The reader reads the pairs, refuses a malformed one, and
holds each pair's cell at zero: an exact published group states it as the count 0 with status
``F``, and a noisy one as the text ``0``, which the point estimate keeps at zero.
"""

from __future__ import annotations

import copy
import json
import random
from fractions import Fraction
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

import pytest

from flux_stats.errors import FluxError
from flux_stats.noise import point_estimate
from flux_stats.profile import SCHEMA_URL_1_5_0, parse_profile

pytestmark = pytest.mark.unit

SPEC = Path(__file__).resolve().parents[3] / "docs" / "spec"
EXAMPLE: Dict[str, Any] = json.loads((SPEC / "profile-1-6-history-example.json").read_text("utf-8"))
OTHERS = {"ACTIVE": [0, 1190, 611], "PAUSED": [588, 99, 0]}


def _with_status(change: Callable[[Dict[str, Any]], None]) -> Dict[str, Any]:
    """The example, its status column (the one that holds structural pairs) changed by *change*."""
    document = copy.deepcopy(EXAMPLE)
    change(document["tables"]["lease"]["history"]["columns"]["status"])
    return document


def _refused(document: Dict[str, Any]) -> str:
    with pytest.raises(FluxError) as caught:
        parse_profile(document)
    assert caught.value.code.code == "FLX-5036"
    return str(caught.value)


def _exact(closed: Optional[List[Any]]) -> Callable[[Dict[str, Any]], None]:
    """Release the status column's transitions exactly, the CLOSED group as *closed* (None withholds it)."""

    def change(column: Dict[str, Any]) -> None:
        transitions = column["transitions"]
        transitions.pop("noise")
        transitions["disclosure"] = "none"
        rows = {"ACTIVE": OTHERS["ACTIVE"], "CLOSED": closed, "PAUSED": OTHERS["PAUSED"]}
        transitions["groups"] = [
            {"group": group, "status": "C"} if counts is None else _published(group, counts)
            for group, counts in rows.items()
        ]

    return change


def _published(group: str, counts: List[Any]) -> Dict[str, Any]:
    found: Dict[str, Any] = {
        "group": group,
        "status": "F",
        "k": sum(count or 0 for count in counts),
        "levelCounts": counts,
    }
    if any(count is None for count in counts):
        found["cellStatus"] = ["C" if count is None else "F" for count in counts]
    return found


def _columns(document: Dict[str, Any]) -> Any:
    history = parse_profile(document).tables["lease"].history
    assert history is not None
    return history.columns


def test_the_pairs_are_read_in_the_order_written() -> None:
    columns = _columns(copy.deepcopy(EXAMPLE))
    assert columns["status"].structural == (("CLOSED", "ACTIVE"), ("CLOSED", "PAUSED"))
    assert columns["plant_id"].structural == ()


def test_a_noisy_structural_cell_stays_zero_in_the_point_estimate() -> None:
    transitions = _columns(copy.deepcopy(EXAMPLE))["status"].transitions
    closed = {group.key: group for group in transitions.groups}["CLOSED"]
    assert closed.statistic.level_counts == (0, 1, 0)


def test_the_rule_over_the_other_cells_is_the_rule_over_all_of_them() -> None:
    """The projection never moves mass onto a zero cell, so leaving the structural cells out of
    the rule and reading them as zero gives the counts the rule gives over every cell."""
    draw = random.Random(20261205)
    for _ in range(2000):
        others = [Fraction(draw.randint(-400, 900), 10) for _ in range(draw.randint(1, 6))]
        size = len(others) + 3
        zeros = set(draw.sample(range(size), 3))
        rest = iter(others)
        cells = [Fraction(0) if position in zeros else next(rest) for position in range(size)]
        whole, kept = point_estimate(cells), point_estimate(others)
        assert [whole.counts[i] for i in range(size) if i not in zeros] == list(kept.counts)
        assert all(whole.counts[i] == 0 for i in zeros)
        assert whole.records == kept.records


@pytest.mark.parametrize("text", ["0.0", "-0", "1", "0.4", "-0.3"])
def test_a_noisy_structural_cell_is_the_text_0(text: str) -> None:
    def change(column: Dict[str, Any]) -> None:
        groups = column["transitions"]["groups"]
        {group["group"]: group for group in groups}["CLOSED"]["noisyCounts"][0] = text

    message = _refused(_with_status(change))
    assert "structural" in message and "'0'" in message, message


@pytest.mark.parametrize("closed", [[0, 1, 0], None], ids=["published", "withheld"])
def test_an_exact_group_states_its_structural_cells_as_0_or_none_of_them(
    closed: Optional[List[int]],
) -> None:
    column = _columns(_with_status(_exact(closed)))["status"]
    assert column.structural == (("CLOSED", "ACTIVE"), ("CLOSED", "PAUSED"))


@pytest.mark.parametrize(
    "closed", [[1, 1, 0], [None, 1, 0], [0, 1, None]], ids=["counted", "withheld", "last-withheld"]
)
def test_an_exact_structural_cell_counted_or_withheld_is_refused(closed: List[Any]) -> None:
    message = _refused(_with_status(_exact(closed)))
    assert "structural" in message and "count 0 with status F" in message, message


@pytest.mark.parametrize(
    ("pairs", "said"),
    [
        ([], "non-empty"),
        ({"from": "CLOSED", "to": "ACTIVE"}, "expected a list"),
        ([{"from": "CLOSED", "to": "CLOSED"}], "two different levels"),
        ([{"from": "CLOSED", "to": "GONE"}], "levels of transitions"),
        ([{"from": "GONE", "to": "CLOSED"}], "levels of transitions"),
        ([{"from": "CLOSED", "to": "ACTIVE"}] * 2, "named twice"),
        ([{"from": "CLOSED", "to": "ACTIVE", "why": "closed for good"}], "unknown key 'why'"),
        ([{"from": "CLOSED"}], "missing key 'to'"),
        ([{"from": "CLOSED", "to": 1}], "levels of transitions"),
        ([["CLOSED", "ACTIVE"]], "expected an object"),
        ([{"from": "CLOSED", "to": "ACTIVE"}] * 65537, "65536"),
    ],
)
def test_a_malformed_pair_list_is_refused(pairs: Any, said: str) -> None:
    message = _refused(_with_status(lambda column: column.update(structural=pairs)))
    assert "structural" in message and said in message, message


def test_pairs_in_an_earlier_format_are_refused() -> None:
    document = json.loads((SPEC / "profile-1-5-history-example.json").read_text("utf-8"))
    assert document["_schemaURL"] == SCHEMA_URL_1_5_0
    column = document["tables"]["card_version"]["history"]["columns"]["tier"]
    levels = column["transitions"]["levels"]
    column["structural"] = [{"from": levels[0], "to": levels[1]}]
    message = _refused(document)
    assert "structural" in message and "1-6-0" in message, message


def test_the_reader_does_not_change_the_document() -> None:
    document = copy.deepcopy(EXAMPLE)
    parse_profile(document)
    assert document == EXAMPLE
