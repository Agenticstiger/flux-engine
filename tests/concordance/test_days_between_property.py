# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""A ``daysBetween`` property: its plan entry, its statistic, its profile reference and its scorecard row (ADR 0046).

The reference counts are formed here by counting the gaps of the rows with the standard library, not
with the code under test. The profile is the document a profiler writes: a table's ``datePairs``.
"""

from __future__ import annotations

import json
from datetime import date
from fractions import Fraction
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

import pytest
from jsonschema import Draft202012Validator

from flux_engine.concordance.boundary.slice import SliceReference, commit_state
from flux_engine.concordance.compiler import CompiledFidelity
from flux_engine.concordance.scorecard import (
    SCHEMA_URL,
    SCHEMA_URL_1_7_0,
    TableInput,
    build_scorecard,
)
from flux_engine.concordance.verifier import (
    CENSORED,
    OUTSIDE,
    WITHIN,
    ClearProfile,
    ClearStatistic,
)
from flux_stats.profile import SCHEMA_URL_1_3_0, parse_profile
from tests.concordance.conftest import build_compiled

pytestmark = pytest.mark.unit

EXPOSE = "orders"
EDGES = [-1, 2, 5, 10, 30, 120]
SPEC_DIR = Path(__file__).resolve().parents[2] / "docs" / "spec"

DAYS_BETWEEN = {
    "property": "daysBetween",
    "columns": ["ordered_on", "delivered_on"],
    "bins": [str(edge) for edge in EDGES],
    "tolerance": {"type": "distance", "measure": "totalVariation", "max": "0.1"},
}
GROUPED = {**DAYS_BETWEEN, "groupBy": "market"}


def _document(properties: List[Dict[str, Any]]) -> Dict[str, Any]:
    return {
        "contract": {
            "fluidVersion": "0.7.5",
            "kind": "DataProduct",
            "id": "test.bakery.orders",
            "exposes": [
                {
                    "exposeId": EXPOSE,
                    "kind": "table",
                    "contract": {
                        "schema": [
                            {"name": "ordered_on", "type": "DATE"},
                            {"name": "delivered_on", "type": "DATE"},
                            {"name": "market", "type": "STRING"},
                            {"name": "amount", "type": "INT"},
                        ]
                    },
                }
            ],
        },
        "emit": {"productRef": "test.bakery.orders", "exposeId": EXPOSE, "fluidVersion": "^0.7.3"},
        "extension": {
            "fidelity": {
                "encoding": {"fractionalBits": 16, "rounding": "floor"},
                "records": {"min": 2, "max": 1_000_000},
                "columns": {
                    "ordered_on": {
                        "range": {"min": "2026-01-01", "max": "2026-12-31"},
                        "null": "exclude",
                    },
                    "delivered_on": {
                        "range": {"min": "2026-01-01", "max": "2027-06-30"},
                        "null": "exclude",
                    },
                    "market": {
                        "support": {"values": ["ie", "uk"]},
                        "maxCardinality": 2,
                        "null": "fail",
                    },
                    "amount": {"range": {"min": "0", "max": "1000"}, "null": "exclude"},
                },
                "properties": properties,
                "budget": {"maxChecksPerState": 20},
                "failureAction": "withholdBundle",
            }
        },
        "expose": {
            "exposeId": EXPOSE,
            "columns": ["ordered_on", "delivered_on", "market", "amount"],
        },
    }


def _compiled(*properties: Dict[str, Any]) -> CompiledFidelity:
    return build_compiled(_document(list(properties)))


def _row(start: str, end: Optional[str], market: str = "ie", amount: int = 1) -> Dict[str, Any]:
    return {"ordered_on": start, "delivered_on": end, "market": market, "amount": amount}


def _gap(row: Dict[str, Any]) -> int:
    return (date.fromisoformat(row["delivered_on"]) - date.fromisoformat(row["ordered_on"])).days


def _counts(rows: Sequence[Dict[str, Any]]) -> List[int]:
    """The count in each bin, by counting: half-open bins, the last closed."""
    counts = [0] * (len(EDGES) - 1)
    for row in rows:
        if row["delivered_on"] is None:
            continue
        gap = _gap(row)
        for index in range(len(EDGES) - 1):
            last = index == len(EDGES) - 2
            if EDGES[index] <= gap and (gap < EDGES[index + 1] or (last and gap == EDGES[-1])):
                counts[index] += 1
                break
        else:
            raise AssertionError(gap)
    return counts


def _rows(gaps: Sequence[int], market: str = "ie") -> List[Dict[str, Any]]:
    found = []
    for position, gap in enumerate(gaps):
        start = date.fromordinal(date(2026, 3, 1).toordinal() + position % 20)
        end = date.fromordinal(start.toordinal() + gap)
        found.append(_row(start.isoformat(), end.isoformat(), market))
    return found


GAPS = [0, 1, 2, 3, 4, 5, 6, 7, 9, 10, 12, 20, 29, 30, 45, 90, 119, 120, -1, 3, 4, 8, 15, 40]


def _profile(
    counts: Optional[Sequence[int]] = None,
    *,
    start: str = "ordered_on",
    end: str = "delivered_on",
    bins: Sequence[int] = tuple(EDGES),
    groups: Optional[List[Dict[str, Any]]] = None,
    group_by: Optional[str] = None,
    with_pair: bool = True,
) -> Dict[str, Any]:
    statistic: Dict[str, Any] = {
        "definition": "marginalHistogram/1",
        "bins": [str(edge) for edge in bins],
        "sampleSize": {"min": 1},
        "disclosure": "none",
        "groups": (
            groups
            if groups is not None
            else [
                {
                    "group": "" if group_by is None else "ie",
                    "k": sum(counts or []),
                    "binCounts": list(counts or []),
                    "status": "F",
                }
            ]
        ),
    }
    if group_by is not None:
        statistic["groupBy"] = group_by
    table: Dict[str, Any] = {
        "columns": {
            "ordered_on": {"domain": "timestamp"},
            "delivered_on": {"domain": "timestamp"},
            "market": {"domain": "category"},
            "amount": {"domain": "number"},
        }
    }
    if with_pair:
        order = {
            "definition": "levelHistogram/1",
            "levels": ["after", "before", "same"],
            "sampleSize": {"min": 1},
            "disclosure": "none",
            "groups": [{"group": "", "k": 10, "levelCounts": [7, 1, 2], "status": "F"}],
        }
        table["datePairs"] = [
            {"start": start, "end": end, "statistics": [statistic], "order": order}
        ]
    return {
        "_producer": "urn:example:flux-test-profiler",
        "_schemaURL": SCHEMA_URL_1_3_0,
        "encoding": {"fractionalBits": 16, "rounding": "floor"},
        "disclosureRules": {"none": {}},
        "tables": {EXPOSE: table},
    }


def _evaluate(compiled: CompiledFidelity, document: Dict[str, Any], rows: Any) -> Any:
    return ClearProfile(
        compiled=compiled, profile=parse_profile(document), synthetic_rows=rows
    ).evaluate()


# ---------------------------------------------------------------------------
# The plan entry
# ---------------------------------------------------------------------------


def test_the_plan_lists_the_property_by_kind_and_columns_with_no_error_to_bound() -> None:
    compiled = _compiled(DAYS_BETWEEN)
    (entry,) = compiled.plan_document()["properties"]
    assert entry["property"] == "daysBetween"
    assert entry["propertyId"] == "000:daysBetween:ordered_on+delivered_on"
    assert entry["columns"] == ["ordered_on", "delivered_on"]
    assert entry["epsilon"] == "0"
    assert sorted(entry["magnitudeBits"]) == ["totalVariationComparison"]
    assert "daysBetween/1" not in json.dumps(compiled.plan_document())
    margin = compiled.properties[0].margin
    assert margin is not None and Fraction(1, 10) - margin < Fraction(1, 2**16)


def test_a_block_without_the_kind_keeps_its_digests() -> None:
    mean = {"property": "mean", "column": "amount", "tolerance": {"type": "absolute", "value": "5"}}
    before = _compiled(mean)
    # Pinned: H and G read the raw contract and block, so a new kind moves neither of a block without it.
    assert (
        before.h.value == "sha256:0012f46859317b6b347ee850b5c3b69ce8c069fd32845400dafb2b1154be9242"
    )
    assert (
        before.g.value == "sha256:bf35d09ed5d883a902b9dd7118d5b41234d42922d12bc426ed28615472b67d36"
    )
    # A block that declares the kind binds it, as it binds every property.
    after = _compiled(mean, DAYS_BETWEEN)
    assert before.h.value != after.h.value and before.g.value != after.g.value


# ---------------------------------------------------------------------------
# The statistic of a committed state
# ---------------------------------------------------------------------------


def test_the_committed_statistic_is_the_count_of_gaps_spelled_as_a_histogram() -> None:
    rows = _rows(GAPS)
    compiled = _compiled(DAYS_BETWEEN)
    state = commit_state(
        rows=rows,
        compiled=compiled,
        ordinal=1,
        committed_at="2026-01-01T00:00:00.000Z",
        blinding=bytes(range(32)),
        slice_reference=SliceReference(
            uri="file:///slice.ndjson", first_line=1, last_line=len(rows)
        ),
    )
    (document,) = state.statistic.to_document()["properties"]
    assert document["property"] == "daysBetween"
    (group,) = document["groups"]
    assert group == {"group": "", "k": len(GAPS), "binCounts": _counts(rows)}
    evaluation = ClearStatistic(compiled=compiled, committed=state, synthetic_rows=rows).evaluate()
    assert evaluation.within and [o.outcome for o in evaluation.outcomes] == [WITHIN]


def test_a_run_whose_gaps_moved_is_outside_a_committed_state() -> None:
    rows = _rows(GAPS)
    compiled = _compiled(DAYS_BETWEEN)
    state = commit_state(
        rows=rows,
        compiled=compiled,
        ordinal=1,
        committed_at="2026-01-01T00:00:00.000Z",
        blinding=bytes(range(32)),
        slice_reference=SliceReference(
            uri="file:///slice.ndjson", first_line=1, last_line=len(rows)
        ),
    )
    moved = _rows([gap + 40 if gap < 100 else gap for gap in GAPS])
    evaluation = ClearStatistic(compiled=compiled, committed=state, synthetic_rows=moved).evaluate()
    assert not evaluation.within and [o.outcome for o in evaluation.outcomes] == [OUTSIDE]


# ---------------------------------------------------------------------------
# The profile reference: a table's datePairs
# ---------------------------------------------------------------------------


def test_a_run_is_within_the_profile_that_holds_the_same_gaps() -> None:
    rows = _rows(GAPS)
    compiled = _compiled(DAYS_BETWEEN)
    evaluation = _evaluate(compiled, _profile(_counts(rows)), rows)
    assert not evaluation.refusals
    (found,) = evaluation.outcomes
    assert found.outcome == WITHIN
    assert [(g.committed_count, g.synthetic_count) for g in found.groups] == [(len(GAPS),) * 2]


def test_a_run_whose_gaps_moved_is_outside_the_profile() -> None:
    reference = _rows(GAPS)
    moved = _rows([gap + 40 if gap < 100 else gap for gap in GAPS])
    evaluation = _evaluate(_compiled(DAYS_BETWEEN), _profile(_counts(reference)), moved)
    assert [o.outcome for o in evaluation.outcomes] == [OUTSIDE]
    assert not evaluation.within


def test_a_grouped_property_reads_the_profiles_grouped_histogram_group_by_group() -> None:
    rows = _rows(GAPS[:12], "ie") + _rows(GAPS[12:], "uk")
    groups = [
        {"group": market, "k": len(part), "binCounts": _counts(part), "status": "F"}
        for market, part in (("ie", rows[:12]), ("uk", rows[12:]))
    ]
    document = _profile(groups=groups, group_by="market")
    evaluation = _evaluate(_compiled(GROUPED), document, rows)
    assert not evaluation.refusals
    assert [g.group for g in evaluation.outcomes[0].groups] == ["ie", "uk"]
    assert evaluation.outcomes[0].outcome == WITHIN


def test_a_profile_cell_that_is_withheld_is_censored_and_never_zero() -> None:
    rows = _rows(GAPS)
    document = _profile(groups=[{"group": "", "status": "C"}])
    evaluation = _evaluate(_compiled(DAYS_BETWEEN), document, rows)
    assert [o.outcome for o in evaluation.outcomes] == [CENSORED]
    assert not evaluation.refusals


def test_a_withheld_cell_is_left_out_of_both_sides_and_the_rest_is_compared() -> None:
    rows = _rows(GAPS)
    counts = _counts(rows)
    withheld = [{"group": "", "k": sum(counts), "binCounts": [None, *counts[1:]], "status": "F"}]
    withheld[0]["cellStatus"] = ["A", "F", "F", "F", "F"]
    evaluation = _evaluate(_compiled(DAYS_BETWEEN), _profile(groups=withheld), rows)
    assert not evaluation.refusals
    (found,) = evaluation.outcomes
    assert found.outcome == WITHIN
    # The first bin is censored on both sides, so the verdict is the other four bins': equal here.
    assert found.groups[0].committed_count == found.groups[0].synthetic_count


@pytest.mark.parametrize(
    ("document", "text"),
    [
        (_profile(with_pair=False), "holds no daysBetween/1 statistic"),
        (
            _profile([1, 1, 1, 1, 1], start="delivered_on", end="ordered_on"),
            "holds no daysBetween/1",
        ),
        (_profile([1, 1, 1, 1, 1], bins=(-1, 2, 5, 10, 30, 119)), "bins"),
        (_profile([1, 1, 1, 1, 1], group_by="market"), "groupBy"),
    ],
)
def test_a_profile_that_does_not_hold_the_statistic_refuses_the_property(
    document: Dict[str, Any], text: str
) -> None:
    evaluation = _evaluate(_compiled(DAYS_BETWEEN), document, _rows(GAPS))
    assert [refusal.code for refusal in evaluation.refusals] == ["FLX-5037"]
    assert text in evaluation.refusals[0].reason


def test_the_profile_need_not_share_the_blocks_grid() -> None:
    rows = _rows(GAPS)
    document = _profile(_counts(rows))
    document["encoding"] = {"fractionalBits": 4, "rounding": "floor"}
    evaluation = _evaluate(_compiled(DAYS_BETWEEN), document, rows)
    assert not evaluation.refusals and evaluation.outcomes[0].outcome == WITHIN


def test_a_run_gap_outside_the_bins_is_refused_naming_no_value() -> None:
    rows = _rows(GAPS) + _rows([400])
    evaluation = _evaluate(_compiled(DAYS_BETWEEN), _profile(_counts(_rows(GAPS))), rows)
    assert [refusal.code for refusal in evaluation.refusals] == ["FLX-5005"]
    assert "2026" not in evaluation.refusals[0].reason


# ---------------------------------------------------------------------------
# The scorecard row and the format it names
# ---------------------------------------------------------------------------


def _scorecard(compiled: CompiledFidelity, evaluation: Any) -> Any:
    return build_scorecard(
        run_id="0" * 16,
        plan_digest="sha256:" + "0" * 64,
        run_digest="sha256:" + "1" * 64,
        profile_digest="sha256:" + "2" * 64,
        tables=[TableInput(expose_id=EXPOSE, compiled=compiled, evaluation=evaluation)],
    )


def test_a_scorecard_with_a_days_between_row_names_1_7_0_and_scores_it_as_temporal() -> None:
    rows = _rows(GAPS)
    compiled = _compiled(DAYS_BETWEEN)
    card = _scorecard(compiled, _evaluate(compiled, _profile(_counts(rows)), rows))
    document = card.to_document()
    assert document["_schemaURL"] == SCHEMA_URL_1_7_0
    (row,) = document["tables"][0]["properties"]
    assert (row["property"], row["statistic"], row["dimension"]) == (
        "daysBetween",
        "daysBetween/1",
        "temporal",
    )
    assert row["columns"] == ["ordered_on", "delivered_on"]
    assert row["outcome"] == "within" and row["score"] == "1"
    schema = json.loads((SPEC_DIR / "scorecard-1-7.schema.json").read_text("utf-8"))
    Draft202012Validator(schema).validate(document)
    temporal = dict(card.dimensions)["temporal"]
    assert (temporal.properties, temporal.scored) == (1, 1)


def test_a_grouped_row_is_temporal_too_and_validates() -> None:
    rows = _rows(GAPS[:12], "ie") + _rows(GAPS[12:], "uk")
    groups = [
        {"group": market, "k": len(part), "binCounts": _counts(part), "status": "F"}
        for market, part in (("ie", rows[:12]), ("uk", rows[12:]))
    ]
    compiled = _compiled(GROUPED)
    card = _scorecard(
        compiled, _evaluate(compiled, _profile(groups=groups, group_by="market"), rows)
    )
    document = card.to_document()
    (row,) = document["tables"][0]["properties"]
    assert row["dimension"] == "temporal" and row["groupBy"] == "market"
    Draft202012Validator(
        json.loads((SPEC_DIR / "scorecard-1-7.schema.json").read_text("utf-8"))
    ).validate(document)


def test_a_scorecard_without_the_row_keeps_the_format_it_named_before() -> None:
    compiled = _compiled(
        {"property": "mean", "column": "amount", "tolerance": {"type": "absolute", "value": "500"}}
    )
    mean = {
        "definition": "mean/1",
        "sampleSize": {"min": 1},
        "disclosure": "none",
        "groups": [{"group": "", "k": 3, "Sx": str(3 << 16), "status": "F"}],
    }
    document = _profile(with_pair=False)
    document["tables"][EXPOSE]["columns"]["amount"]["statistics"] = [mean]
    rows = [_row("2026-03-01", "2026-03-02", amount=1) for _ in range(3)]
    evaluation = _evaluate(compiled, document, rows)
    assert evaluation.within
    assert _scorecard(compiled, evaluation).to_document()["_schemaURL"] == SCHEMA_URL
