# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""A delivery's line reader against the call it replaced, over lines Hypothesis builds and breaks."""

from __future__ import annotations

import json

import pytest

hypothesis = pytest.importorskip("hypothesis")

from hypothesis import HealthCheck, given, settings  # noqa: E402
from hypothesis import strategies as st  # noqa: E402

from .test_deliver_row_decoder import _both  # noqa: E402

pytestmark = [pytest.mark.unit, pytest.mark.property]

_VALUES = st.recursive(
    st.one_of(
        st.none(),
        st.booleans(),
        st.integers(-(2**70), 2**70),
        st.text(max_size=12),
        st.floats(allow_nan=True, allow_infinity=True),
    ),
    lambda inner: st.lists(inner, max_size=4)
    | st.dictionaries(st.text(max_size=4), inner, max_size=3),
    max_leaves=12,
)


@st.composite
def _lines(draw: st.DrawFn) -> bytes:
    """A line: usually the JSON of a list, sometimes cut, spaced, doubled or with bytes changed."""
    row = draw(st.lists(_VALUES, max_size=6))
    text = json.dumps(row, ensure_ascii=draw(st.booleans()), allow_nan=True)
    line = text.encode("utf-8")
    for change in draw(
        st.lists(st.sampled_from(["cut", "pad", "double", "flip", "bom", "tail"]), max_size=2)
    ):
        if change == "cut" and line:
            line = line[: draw(st.integers(0, len(line)))]
        elif change == "pad":
            line = (
                draw(st.sampled_from([b" ", b"\t", b"\r"]))
                + line
                + draw(st.sampled_from([b"", b" ", b"\r"]))
            )
        elif change == "double":
            line = line + b"," + line
        elif change == "flip" and line:
            at = draw(st.integers(0, len(line) - 1))
            line = line[:at] + bytes([draw(st.integers(0, 255))]) + line[at + 1 :]
        elif change == "bom":
            line = b"\xef\xbb\xbf" + line
        elif change == "tail":
            line = line + draw(st.sampled_from([b"x", b"]", b"\x00", b"\xff"]))
    return line


@pytest.mark.property
@settings(
    max_examples=1500,
    deadline=None,
    suppress_health_check=[HealthCheck.too_slow, HealthCheck.data_too_large],
)
@given(line=_lines())
def test_any_line_gives_what_the_call_it_replaced_gives(line: bytes) -> None:
    line = line.replace(b"\n", b" ").replace(b"\r", b" ")  # a line holds no line break
    old, from_file, from_run = _both([line])
    assert from_file == old == from_run
