# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""Format 1-6-0 holds the ``skipped`` query status; the published schemas 1-4-0 and 1-5-0 do not move."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

import pytest
from jsonschema import Draft202012Validator

pytestmark = pytest.mark.unit

SPEC = Path(__file__).resolve().parents[2] / "docs" / "spec"
URL_1_6 = "https://agenticstiger.github.io/flux/engine/spec/scorecard/1-6-0/FluxScorecard.json"
PUBLISHED = {
    "scorecard-1-4.schema.json": "b35c157d7093bb683a837e8642e097137036d7e6d75e399c4adae4831a899375",
    "scorecard-1-5.schema.json": "4c73e67b8f494cdd7081f8ab66203a3bd2ad15f70239f9b55f9b1d647302e6e5",
}


def _load(name: str) -> Any:
    return json.loads((SPEC / name).read_text(encoding="utf-8"))


@pytest.mark.parametrize("name", sorted(PUBLISHED))
def test_a_published_scorecard_schema_keeps_its_bytes(name: str) -> None:
    found = hashlib.sha256((SPEC / name).read_bytes()).hexdigest()
    assert found == PUBLISHED[name]


def test_the_skipped_example_validates_against_1_6_0_only() -> None:
    example = _load("scorecard-1-6-skipped-example.json")
    assert example["_schemaURL"] == URL_1_6
    Draft202012Validator(_load("scorecard-1-6.schema.json")).validate(example)
    queries = next(item for item in example["dimensions"] if item["dimension"] == "queries")
    rows = queries["queries"]["queries"]
    skipped = [row for row in rows if row["status"] == "skipped"]
    assert skipped and all(row["reason"] and row["met"] is None for row in skipped)
    for name in PUBLISHED:
        assert not Draft202012Validator(_load(name)).is_valid(example)


def test_the_skipped_example_is_written_as_every_scorecard_is() -> None:
    text = (SPEC / "scorecard-1-6-skipped-example.json").read_text(encoding="utf-8")
    assert text == json.dumps(json.loads(text), indent=2, sort_keys=True) + "\n"
