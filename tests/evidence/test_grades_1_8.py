# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""How format 1-8-0 grades: the statistics over a relationship's joined rows are the owner's choice.

Format 1-8-0 is 1-7-0 plus a table's ``unit``, a relationship's ``name``, ``rules`` and
``expressions``, and ``withoutNoise``. The rules and expressions are counts released without noise,
read only when ``withoutNoise`` names ``joinedRows``. A profile that holds them is never ``P3``, and
the reasons the evidence prints state the owner's choice and the place of each such statistic. The
unit, the name and the choice itself carry no statistic, so none is an unknown member.
"""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any, Dict

import pytest

from flux_engine.core.grades import Pattern
from flux_engine.evidence.grades import CHOSEN_JOINED_ROWS, grade_profile
from flux_stats.profile import SCHEMA_URL_1_7_0, SCHEMA_URL_1_8_0

pytestmark = pytest.mark.unit

SPEC = Path(__file__).resolve().parents[2] / "docs" / "spec"


def _load(name: str) -> Dict[str, Any]:
    return json.loads((SPEC / name).read_text(encoding="utf-8"))


def _rate() -> Dict[str, Any]:
    return {
        "definition": "levelHistogram/1",
        "levels": ["false", "true"],
        "sampleSize": {"min": 1000, "max": 9999},
        "disclosure": "acro-default",
        "groups": [{"group": "", "k": 1200, "levelCounts": [60, 1140], "status": "F"}],
    }


def _joined_rows(document: Dict[str, Any]) -> Dict[str, Any]:
    chosen = copy.deepcopy(document)
    chosen["_schemaURL"] = SCHEMA_URL_1_8_0
    chosen["withoutNoise"] = ["joinedRows"]
    chosen.pop("queries", None)
    entry = chosen["relationships"][0]
    entry["name"] = "loan"
    entry["rules"] = [{"rule": "return_follows_loan", "statistics": [_rate()]}]
    return chosen


def test_a_1_7_0_document_read_as_1_8_0_grades_as_before() -> None:
    older = _load("profile-1-7-confidentiality-example.json")
    newer = copy.deepcopy(older)
    newer["_schemaURL"] = SCHEMA_URL_1_8_0
    assert older["_schemaURL"] == SCHEMA_URL_1_7_0
    assert grade_profile(newer, pinned=True) == grade_profile(older, pinned=True)


def test_joined_row_statistics_grade_p1_and_the_evidence_states_the_owner_s_choice() -> None:
    graded = grade_profile(_joined_rows(_load("profile-example.json")), pinned=True)
    assert graded.pattern is Pattern.P1
    assert CHOSEN_JOINED_ROWS in graded.reasons
    assert any(reason.endswith("in relationships[0].rules") for reason in graded.reasons)
    assert not [reason for reason in graded.reasons if "does not know" in reason], graded.reasons


def test_withheld_joined_row_statistics_still_state_the_owner_s_choice() -> None:
    # The choice is the owner's whatever the check decided: a document whose joined-row
    # tables are all withheld, each written C, grades as one that publishes them.
    document = _joined_rows(_load("profile-example.json"))
    for statistic in document["relationships"][0]["rules"][0]["statistics"]:
        statistic["groups"] = [{"group": "", "status": "C"}]
    graded = grade_profile(document, pinned=True)
    assert graded.pattern is Pattern.P1
    assert CHOSEN_JOINED_ROWS in graded.reasons


def test_a_profile_without_joined_row_statistics_states_no_choice() -> None:
    document = copy.deepcopy(_load("profile-example.json"))
    document["_schemaURL"] = SCHEMA_URL_1_8_0
    assert CHOSEN_JOINED_ROWS not in grade_profile(document, pinned=True).reasons


def test_a_table_s_unit_and_a_relationship_s_name_are_no_reason_of_their_own() -> None:
    document = copy.deepcopy(_load("profile-example.json"))
    document["_schemaURL"] = SCHEMA_URL_1_8_0
    before = grade_profile(document, pinned=True)
    document["relationships"][0]["name"] = "loan"
    for table in document["tables"].values():
        table["unit"] = next(iter(table["columns"]))
    assert grade_profile(document, pinned=True) == before
