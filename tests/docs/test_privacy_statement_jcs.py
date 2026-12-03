# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""``flux_stats.privacy_statement.jcs_bytes`` writes the bytes the engine writes for a jcs-document digest.

The engine forms them with ``flux_engine.core.canonical.canonical_bytes`` (its canonical form, then
``rfc8785``). flux-stats must not depend on either, so the agreement is pinned here, where both are
installed, on every example of the specification and on the edges of the format.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, List

import pytest

from flux_engine.core.canonical import canonical_bytes
from flux_stats.canonical import canonicalise
from flux_stats.privacy_statement import jcs_bytes

pytestmark = pytest.mark.unit

SPEC = Path(__file__).resolve().parents[2] / "docs" / "spec"
EXAMPLES = sorted(SPEC.glob("*example*.json"))

#: Every string here is already in NFC, so the engine's canonical form leaves it as it is.
EDGES: List[Any] = [
    {"\U0001f600": 1, "￿": 2, "": 3, "\U00010000": 4, "z": 5, "": 6},
    ["  ", "\x00\x08\x0b\x0c\x1f", "\x7f\x80\x9f", 'a"b\\c/d'],
    [9007199254740991, -9007199254740991, 0, -1, True, False, None],
    [[], {}, [[]], {"a": {}}, {"a": []}],
    {"nested": {"b": [{"y": 1, "x": [[], {}]}], "a": None}},
    "é is composed, 中文 and \U0001f600 stay as written",
    {"kéy": "vé", "A": "Å"},
]


def test_there_are_examples_to_compare() -> None:
    names = {path.name for path in EXAMPLES}
    assert "privacy-statement-1-0-example.json" in names
    assert any(name.startswith("profile-") for name in names)


@pytest.mark.parametrize("path", EXAMPLES, ids=lambda path: path.name)
def test_every_spec_example_has_the_engine_canonical_bytes(path: Path) -> None:
    document = json.loads(path.read_bytes())
    assert jcs_bytes(canonicalise(document)) == canonical_bytes(document)
    assert jcs_bytes(document) == canonical_bytes(document)


@pytest.mark.parametrize("value", EDGES, ids=lambda value: repr(value)[:40])
def test_the_edges_have_the_engine_canonical_bytes(value: Any) -> None:
    assert jcs_bytes(value) == canonical_bytes(value)


def test_a_string_not_in_nfc_is_the_canonical_forms_business_not_the_serialisers() -> None:
    decomposed = {"é": "é"}
    assert jcs_bytes(canonicalise(decomposed)) == canonical_bytes(decomposed)
    assert jcs_bytes(decomposed) != canonical_bytes(decomposed)
