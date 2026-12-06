# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""Scorecard format 1-6-0: a run that pins no profile holds ``reference`` in place of ``profile``."""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

import pytest
from jsonschema import Draft202012Validator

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
