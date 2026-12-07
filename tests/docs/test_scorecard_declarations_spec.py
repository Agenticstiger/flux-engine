# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""Scorecard format 1-6-0: a run that pins no profile holds ``reference`` in place of ``profile``."""

from __future__ import annotations

import copy
import json
from fractions import Fraction
from pathlib import Path
from typing import Any

import pytest
from jsonschema import Draft202012Validator

from flux_stats.spelling import render_exact

pytestmark = pytest.mark.unit

SPEC = Path(__file__).resolve().parents[2] / "docs" / "spec"
URL_1_6 = "https://agenticstiger.github.io/flux/engine/spec/scorecard/1-6-0/FluxScorecard.json"


def _load(name: str) -> Any:
    return json.loads((SPEC / name).read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def schema() -> dict[str, Any]:
    loaded: dict[str, Any] = _load("scorecard-1-6.schema.json")
    return loaded


@pytest.fixture(scope="module")
def validator(schema: dict[str, Any]) -> Draft202012Validator:
    return Draft202012Validator(schema)


@pytest.fixture()
def example() -> dict[str, Any]:
    loaded: dict[str, Any] = _load("scorecard-1-6-declared-example.json")
    return loaded


def _sorted_at_every_level(node: object) -> bool:
    if isinstance(node, dict):
        keys = list(node)
        return keys == sorted(keys) and all(_sorted_at_every_level(v) for v in node.values())
    if isinstance(node, list):
        return all(_sorted_at_every_level(v) for v in node)
    return True


def test_the_schema_is_a_valid_draft_2020_12_schema(schema: dict[str, Any]) -> None:
    Draft202012Validator.check_schema(schema)


def test_the_schema_names_format_1_6_0(schema: dict[str, Any]) -> None:
    assert schema["$id"] == URL_1_6
    assert schema["$id"].endswith("/scorecard/1-6-0/FluxScorecard.json")
    assert schema["properties"]["_schemaURL"]["const"] == URL_1_6
    assert "profile" not in schema["required"]


def test_the_declared_example_validates_and_names_its_format(
    validator: Draft202012Validator, example: dict[str, Any]
) -> None:
    assert example["_schemaURL"] == URL_1_6
    assert example["reference"] == {"kind": "declarations"}
    assert "profile" not in example
    assert list(validator.iter_errors(example)) == []


def test_a_scorecard_scored_against_a_profile_is_valid_with_the_new_label(
    validator: Draft202012Validator,
) -> None:
    doc = _load("scorecard-1-5-example.json")
    assert "profile" in doc
    doc["_schemaURL"] = URL_1_6
    assert list(validator.iter_errors(doc)) == []


def test_the_previous_schema_refuses_the_declared_example(example: dict[str, Any]) -> None:
    previous = Draft202012Validator(_load("scorecard-1-5.schema.json"))
    assert list(previous.iter_errors(example)) != []


def test_a_scorecard_holding_both_references_is_refused(
    validator: Draft202012Validator, example: dict[str, Any]
) -> None:
    doc = copy.deepcopy(example)
    doc["profile"] = _load("scorecard-1-5-example.json")["profile"]
    assert not validator.is_valid(doc)


def test_a_scorecard_holding_neither_reference_is_refused(
    validator: Draft202012Validator, example: dict[str, Any]
) -> None:
    doc = copy.deepcopy(example)
    del doc["reference"]
    assert not validator.is_valid(doc)


@pytest.mark.parametrize(
    "reference",
    [
        {"kind": "profile"},
        {"kind": "declarations", "extra": 1},
        {},
        {"kind": None},
    ],
)
def test_a_malformed_reference_is_refused(
    validator: Draft202012Validator, example: dict[str, Any], reference: dict[str, Any]
) -> None:
    doc = copy.deepcopy(example)
    doc["reference"] = reference
    assert not validator.is_valid(doc)


def test_the_declared_example_is_written_as_every_scorecard_is(example: dict[str, Any]) -> None:
    text = (SPEC / "scorecard-1-6-declared-example.json").read_text(encoding="utf-8")
    assert _sorted_at_every_level(example)
    assert text.endswith("}\n") and not text.endswith("\n\n")
    assert text == json.dumps(example, indent=2, sort_keys=True) + "\n"
    assert text.splitlines()[1].startswith('  "')


def test_the_declared_example_reports_its_shape_flags_as_not_checked(
    example: dict[str, Any],
) -> None:
    assert example["shapeFlags"] == {"status": "not checked"}


def test_the_declared_example_scores_only_the_rows_a_run_scored_against_its_declarations_forms(
    example: dict[str, Any],
) -> None:
    rows = [row for table in example["tables"] for row in table["properties"]]
    outcomes = {row["outcome"] for row in rows}
    assert {"within", "outside", "censored"} <= outcomes
    for row in rows:
        if row["outcome"] == "censored":
            assert row["score"] is None and "rank" not in row
            continue
        assert row["property"] in {"mean", "marginalHistogram", "levelHistogram", "support"}
        assert "groupBy" not in row and "groupByBins" not in row, row["propertyId"]


def test_the_declared_example_counts_agree_with_its_rows(example: dict[str, Any]) -> None:
    for table in example["tables"]:
        rows = table["properties"]
        counted = {
            kind: sum(1 for row in rows if row["outcome"] in names)
            for kind, names in {
                "scored": ("within", "outside"),
                "censored": ("censored",),
                "refused": ("refused",),
            }.items()
        }
        assert table["counts"] == {"properties": len(rows), **counted}
    for dimension in example["dimensions"]:
        rows = [
            row
            for table in example["tables"]
            for row in table["properties"]
            if row["dimension"] == dimension["dimension"]
        ]
        scored = [row for row in rows if row["outcome"] in ("within", "outside")]
        assert dimension["counts"]["properties"] == len(rows)
        assert dimension["counts"]["scored"] == len(scored)
        assert (dimension["status"] == "measured") == bool(scored)
        assert (dimension["score"] is None) == (not scored)


def _share(covered: int, of: int) -> str | None:
    return render_exact(Fraction(covered, of)) if of else None


def test_the_declared_example_coverage_is_recomputed_from_its_scored_rows(
    example: dict[str, Any],
) -> None:
    covered_total = 0
    of_total = 0
    for table in example["tables"]:
        coverage = table["coverage"]
        if coverage is None:
            continue
        named = {
            column
            for row in table["properties"]
            if row["score"] is not None
            for column in row["columns"]
        }
        columns = coverage["columns"]
        assert columns["covered"] == len(named)
        assert columns["share"] == _share(len(named), columns["of"])
        covered_total += columns["covered"]
        of_total += columns["of"]
    run = example["coverage"]["columns"]
    assert (run["covered"], run["of"]) == (covered_total, of_total)
    assert run["share"] == _share(covered_total, of_total)
