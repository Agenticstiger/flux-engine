# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""Format 1-6-0's cover of a release: ``records``, ``covers`` and ``leavesOut`` (PROFILE-SPEC.md 3a).

The reader checks their shapes and that ``leavesOut`` is present exactly when ``covers`` is
``partial``; ``covers`` is required in a 1-6-0 document with a ``privacy`` block, and none of the three
may appear in an earlier format. A tracked column's ``structural`` pairs are refused by name: this
reader does not hold them at zero yet.
"""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any, Callable, Dict

import pytest

from flux_stats.errors import FluxError
from flux_stats.profile import SCHEMA_URL_1_5_0, SCHEMA_URL_1_6_0, parse_profile

SPEC = Path(__file__).resolve().parents[3] / "docs" / "spec"
EXAMPLE: Dict[str, Any] = json.loads((SPEC / "profile-1-6-history-example.json").read_text("utf-8"))


def _without_structural(document: Dict[str, Any]) -> Dict[str, Any]:
    del document["tables"]["lease"]["history"]["columns"]["status"]["structural"]
    return document


def _edit(change: Callable[[Dict[str, Any]], None]) -> Dict[str, Any]:
    document = _without_structural(copy.deepcopy(EXAMPLE))
    change(document)
    return document


def _refused(document: Dict[str, Any]) -> str:
    with pytest.raises(FluxError) as caught:
        parse_profile(document)
    assert caught.value.code.code == "FLX-5036"
    return str(caught.value)


def test_the_example_names_1_6_0() -> None:
    assert EXAMPLE["_schemaURL"] == SCHEMA_URL_1_6_0


def test_the_cover_is_read() -> None:
    accounting = parse_profile(_edit(lambda d: None)).accounting
    assert accounting is not None
    assert accounting.records == "allotments/2026"
    assert accounting.covers == "full"
    assert accounting.leaves_out == ()


def test_a_partial_cover_is_read_with_what_it_leaves_out_in_sorted_order() -> None:
    def partial(document: Dict[str, Any]) -> None:
        document["privacy"]["covers"] = "partial"
        document["privacy"]["leavesOut"] = ["the row count", "exact one-way counts"]

    accounting = parse_profile(_edit(partial)).accounting
    assert accounting is not None
    assert accounting.covers == "partial"
    assert accounting.leaves_out == ("exact one-way counts", "the row count")


@pytest.mark.parametrize(
    ("change", "said"),
    [
        (lambda p: p.pop("covers"), "covers"),
        (lambda p: p.update(covers="most"), "covers"),
        (lambda p: p.update(leavesOut=["counts"]), "leavesOut"),
        (lambda p: p.update(covers="partial"), "leavesOut"),
        (lambda p: p.update(covers="partial", leavesOut=[]), "leavesOut"),
        (lambda p: p.update(covers="partial", leavesOut=["a", "a"]), "leavesOut"),
        (lambda p: p.update(covers="partial", leavesOut=["a\u0007b"]), "leavesOut"),
        (lambda p: p.update(covers="partial", leavesOut=["x" * 257]), "leavesOut"),
        (lambda p: p.update(covers="partial", leavesOut=[str(i) for i in range(65)]), "leavesOut"),
        (lambda p: p.update(records="-dash"), "records"),
        (lambda p: p.update(records="récords"), "records"),
        (lambda p: p.update(records="x" * 257), "records"),
        (lambda p: p.update(records=7), "records"),
    ],
)
def test_a_malformed_cover_is_refused(change: Callable[[Dict[str, Any]], Any], said: str) -> None:
    assert said in _refused(_edit(lambda d: change(d["privacy"])))


def test_an_earlier_format_holding_the_cover_is_refused() -> None:
    document = json.loads((SPEC / "profile-1-5-history-example.json").read_text("utf-8"))
    assert document["_schemaURL"] == SCHEMA_URL_1_5_0
    document["privacy"]["covers"] = "full"
    assert "1-6-0" in _refused(document)


def test_structural_pairs_are_refused_by_name_until_this_reader_holds_them() -> None:
    message = _refused(copy.deepcopy(EXAMPLE))
    assert "structural" in message and "not read" in message
