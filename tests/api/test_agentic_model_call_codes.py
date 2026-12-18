# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The refusals of the model client: registered, explained, and carrying their code in the text."""

from __future__ import annotations

import pytest

from flux_engine.api.agentic import FLX_4117, FLX_4118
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
    assert "in no release" in text


def test_an_error_of_these_codes_carries_the_code_in_its_text() -> None:
    assert str(FluxError(FLX_4117, "a server did not hold the model to the schema")).startswith(
        "FLX-4117: "
    )
    assert str(FluxError(FLX_4118, "the deadline is not a number")).startswith("FLX-4118: ")
