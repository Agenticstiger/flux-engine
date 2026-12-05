# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""How format 1-6-0 grades: the cover of a release, and reference tables the unit does not reach.

A ``covers: partial`` document is P1 and says what its account covers; a ``covers: full`` beside a
statistic the grade counts as exact states the contradiction. A ``references`` entry whose table
the unit does not reach, and that relates into no reached table, no longer keeps a 1-6-0 document
from P3, and the evidence names it as fixed public data (PROFILE-SPEC.md 3a). A document of an
earlier format is graded as before.
"""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any, Callable, Dict, Tuple

import pytest

from flux_engine.core.grades import Pattern
from flux_engine.evidence.grades import ProfileGrade, RunGrade, grade_profile
from flux_engine.evidence.report import render_privacy_section
from flux_stats.profile import SCHEMA_URL_1_5_0, parse_profile

pytestmark = pytest.mark.unit

SPEC = Path(__file__).resolve().parents[2] / "docs" / "spec"
EXAMPLE: Dict[str, Any] = json.loads(
    (SPEC / "profile-1-6-history-example.json").read_text(encoding="utf-8")
)
_REFERENCE_ROWS = "reference rows"
_PARTIAL = "the account covers the noisy parts only"
_CONTRADICTION = "the two contradict"


def _garden(change: Callable[[Dict[str, Any]], None] = lambda _: None) -> Dict[str, Any]:
    """The 1-6-0 example, its tracked status column holding structural pairs."""
    document = copy.deepcopy(EXAMPLE)
    change(document)
    return document


def _graded(change: Callable[[Dict[str, Any]], None] = lambda _: None) -> ProfileGrade:
    return grade_profile(_garden(change), pinned=True)


def _reference(name: str) -> Callable[[Dict[str, Any]], None]:
    """Publish the plant catalogue under *name* instead."""

    def change(document: Dict[str, Any]) -> None:
        document["references"] = {name: document["references"].pop("plant")}

    return change


def _relates(
    parent: Tuple[str, str], child: Tuple[str, str], *tables: Tuple[str, Tuple[str, ...]]
) -> Callable[[Dict[str, Any]], None]:
    """Add *tables* (name, category columns) and a relationship from *parent* to *child*."""

    def change(document: Dict[str, Any]) -> None:
        for name, columns in tables:
            document["tables"].setdefault(
                name, {"columns": {column: {"domain": "category"} for column in columns}}
            )
        document["relationships"].append(
            {
                "parent": {"table": parent[0], "columns": [parent[1]]},
                "child": {"table": child[0], "columns": [child[1]]},
                "statistics": [],
            }
        )

    return change


def _read(document: Dict[str, Any]) -> Dict[str, Any]:
    """The document, once its reader has read it: a refused document is graded P1 for that alone."""
    parse_profile(document, allow_emptied_entries=True)
    return document


def test_a_reference_table_the_unit_does_not_reach_no_longer_keeps_the_profile_from_p3() -> None:
    graded = _graded()
    assert graded.pattern is Pattern.P3, graded.reasons
    assert graded.accounting is not None
    assert graded.accounting.fixed_references == ("plant",)


def test_the_evidence_names_each_reference_table_it_treats_as_fixed() -> None:
    text = render_privacy_section(RunGrade(_graded()))
    assert "Reference tables the unit does not reach: `plant`." in text
    assert "the owner's declaration" in text


def test_a_reference_table_the_unit_reaches_still_keeps_the_profile_from_p3() -> None:
    graded = _graded(_reference("lease"))
    assert graded.pattern is Pattern.P1
    assert any(_REFERENCE_ROWS in reason for reason in graded.reasons)
    assert graded.accounting is not None and graded.accounting.fixed_references == ()


def test_the_expose_published_as_a_reference_table_keeps_the_profile_from_p3() -> None:
    graded = _graded(_reference("gardener"))
    assert graded.pattern is Pattern.P1
    assert any(_REFERENCE_ROWS in reason for reason in graded.reasons)


@pytest.mark.parametrize("parent", [("gardener", "id"), ("lease", "lease_no")])
def test_a_reference_table_that_is_the_child_of_a_reached_table_keeps_the_profile_from_p3(
    parent: Tuple[str, str],
) -> None:
    change = _relates(parent, ("plant", "owner"), ("plant", ("plant_id", "owner")))
    graded = grade_profile(_read(_garden(change)), pinned=True)
    assert graded.pattern is Pattern.P1, graded.reasons
    assert any(_REFERENCE_ROWS in reason for reason in graded.reasons)
    assert graded.accounting is not None and graded.accounting.fixed_references == ()


def test_a_reference_table_that_relates_into_a_reached_table_through_another_keeps_p1() -> None:
    def change(document: Dict[str, Any]) -> None:
        _relates(("lease", "lease_no"), ("bed", "lease_no"), ("bed", ("bed_id", "lease_no")))(
            document
        )
        _relates(("bed", "bed_id"), ("plant", "bed_id"), ("plant", ("plant_id", "bed_id")))(
            document
        )

    graded = grade_profile(_read(_garden(change)), pinned=True)
    assert graded.pattern is Pattern.P1, graded.reasons
    assert any(_REFERENCE_ROWS in reason for reason in graded.reasons)


def test_a_reference_table_that_is_only_the_parent_of_a_reached_table_is_not_reached() -> None:
    # A row of the unit that holds a plant's key references the catalogue: that does not reach it.
    change = _relates(("plant", "plant_id"), ("lease", "plant_id"), ("plant", ("plant_id",)))
    graded = grade_profile(_read(_garden(change)), pinned=True)
    assert graded.pattern is Pattern.P3, graded.reasons
    assert graded.accounting is not None and graded.accounting.fixed_references == ("plant",)


def test_a_document_of_an_earlier_format_keeps_every_reference_table_from_p3() -> None:
    def earlier(document: Dict[str, Any]) -> None:
        document["_schemaURL"] = SCHEMA_URL_1_5_0
        for member in ("records", "covers"):
            del document["privacy"][member]

    graded = _graded(earlier)
    assert graded.pattern is Pattern.P1
    assert any(_REFERENCE_ROWS in reason for reason in graded.reasons)
    assert graded.accounting is not None and graded.accounting.fixed_references == ()


def test_a_profile_its_reader_refuses_treats_no_reference_table_as_fixed() -> None:
    def refused(document: Dict[str, Any]) -> None:
        del document["privacy"]["covers"]

    graded = _graded(refused)
    assert graded.pattern is Pattern.P1
    assert graded.accounting is not None and graded.accounting.fixed_references == ()
    assert "Reference tables the unit does not reach" not in render_privacy_section(
        RunGrade(graded)
    )


def test_a_partial_cover_is_p1_and_says_first_that_the_account_covers_the_noisy_parts_only() -> (
    None
):
    def partial(document: Dict[str, Any]) -> None:
        document["privacy"]["covers"] = "partial"
        document["privacy"]["leavesOut"] = ["tables.lease.periods"]

    graded = _graded(partial)
    assert graded.pattern is Pattern.P1
    assert graded.reasons[0] == _PARTIAL
    assert not any(_CONTRADICTION in reason for reason in graded.reasons)


def test_a_full_cover_beside_an_exact_statistic_states_the_contradiction() -> None:
    def exact(document: Dict[str, Any]) -> None:
        document["tables"]["gardener"]["rowCount"] = 41

    graded = _graded(exact)
    assert graded.pattern is Pattern.P1
    assert graded.reasons[-1].endswith(_CONTRADICTION)
    assert _PARTIAL not in graded.reasons


def test_a_full_cover_that_the_grade_bears_out_states_no_contradiction() -> None:
    graded = _graded()
    assert graded.pattern is Pattern.P3
    assert graded.reasons == ()


def test_a_full_cover_beside_a_missing_declaration_states_no_contradiction() -> None:
    def undeclared(document: Dict[str, Any]) -> None:
        document["privacy"]["publicStructure"] = False

    graded = _graded(undeclared)
    assert graded.pattern is Pattern.P1
    assert not any(_CONTRADICTION in reason for reason in graded.reasons)


_STRUCTURAL = "Structural moves, stated and not checked"


def _without_pairs(document: Dict[str, Any]) -> None:
    del document["tables"]["lease"]["history"]["columns"]["status"]["structural"]


@pytest.mark.parametrize("pairs", [True, False], ids=["pairs", "no-pairs"])
def test_the_report_states_what_the_profiler_owes_for_structural_pairs(pairs: bool) -> None:
    graded = _graded() if pairs else _graded(_without_pairs)
    assert graded.pattern is Pattern.P3, graded.reasons
    text = render_privacy_section(RunGrade(graded))
    assert (_STRUCTURAL in text) is pairs
    assert ("never publishes a structural zero over a real count" in text) is pairs
