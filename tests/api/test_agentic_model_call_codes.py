# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The refusals of the model client and of a model-assisted clone: registered, explained, and carrying their code in the text."""

from __future__ import annotations

import pytest

from flux_engine.api.agentic import (
    FLX_4117,
    FLX_4118,
    FLX_4119,
    FLX_4120,
    FLX_4121,
    FLX_4122,
    FLX_4123,
)
from flux_engine.core.errors import FluxError, ensure_core_codes_loaded, explain, get

pytestmark = pytest.mark.unit


@pytest.mark.parametrize(
    ("code", "entry", "words"),
    [
        (
            "FLX-4117",
            FLX_4117,
            ["response_format", "code fence", "strict", "two fixed", "without quoting"],
        ),
        (
            "FLX-4118",
            FLX_4118,
            ["prompt digest", "token budget", "`$ref`", "never quotes the key", "Nothing was sent"],
        ),
        ("FLX-4119", FLX_4119, ["outcomes.ndjson", "Nothing was changed"]),
        ("FLX-4120", FLX_4120, ["outcome index", "Nothing was sent to a model"]),
        ("FLX-4121", FLX_4121, ["token budget", "records nothing"]),
        ("FLX-4122", FLX_4122, ["clone verify", "No tick was made"]),
        ("FLX-4123", FLX_4123, ["entries log", "No entry was added"]),
    ],
)
def test_the_codes_are_registered_and_say_the_mode_is_planned_and_in_no_release(
    code: str, entry: object, words: list[str]
) -> None:
    ensure_core_codes_loaded()
    assert get(code) is entry
    assert explain(code)
    text = entry.explanation
    for word in words:
        assert word in text
    assert "The model-assisted mode is planned and in no release." in text


def test_an_error_of_these_codes_carries_the_code_in_its_text() -> None:
    assert str(FluxError(FLX_4117, "a server did not hold the model to the schema")).startswith(
        "FLX-4117: "
    )
    assert str(FluxError(FLX_4118, "the deadline is not a number")).startswith("FLX-4118: ")
