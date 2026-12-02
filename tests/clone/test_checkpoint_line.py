# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""A checkpoint body line's quick encoder writes RFC 8785's bytes, by property and on the edge cases."""

from __future__ import annotations

from typing import Any

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from flux_engine.clone.checkpoint import canonical_line
from flux_engine.core.canonical import canonical_bytes
from flux_engine.core.errors import FluxError

_SCALARS = st.one_of(
    st.none(),
    st.booleans(),
    st.integers(min_value=-(2**53) - 3, max_value=2**53 + 3),
    st.text(),
)
_VALUES = st.recursive(
    _SCALARS,
    lambda inner: st.one_of(
        st.lists(inner, max_size=4), st.dictionaries(st.text(max_size=6), inner, max_size=4)
    ),
    max_leaves=12,
)


def _same(document: Any) -> None:
    try:
        wanted = canonical_bytes(document)
    except FluxError as error:
        with pytest.raises(FluxError) as refused:
            canonical_line(document)
        assert refused.value.code is error.code
        return
    assert canonical_line(document) == wanted


@settings(max_examples=400, deadline=None)
@given(st.dictionaries(st.text(max_size=6), _VALUES, max_size=5))
def test_the_quick_line_is_canonical_bytes(document: Any) -> None:
    _same(document)


@pytest.mark.parametrize(
    "document",
    [
        {"a": "é"},  # not NFC: both write the NFC form
        {"é": 1, "z": 2, "a": 3},  # a key outside ASCII goes the long way
        {"\U0001f600": 1, "Ａ": 2},  # UTF-16 order differs from code-point order
        {"a": "\x00\x1f\x7f "},
        {"a": "\ud800"},  # a lone surrogate is refused as canonical_bytes refuses it
        {"a": 2**53},  # outside the JCS domain
        {"a": [True, None, False, 0, -1]},
    ],
)
def test_the_edge_cases_are_canonical_bytes(document: Any) -> None:
    _same(document)
