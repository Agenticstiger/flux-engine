# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The engine's side of the pipe refuses every reply that is not the one it asked for.

A stand-in worker plays back scripted replies, so each lie a hostile worker could tell is tried
without a process: a chunk of another column or out of order, more or fewer values than the rows
asked for, a shape that does not match, a length that is not a whole number. Frames and values are
also fuzzed: random bytes on the pipe raise only the protocol's own errors.
"""

from __future__ import annotations

import io
from typing import Any, Dict, List

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from flux_engine.consumers import _frames
from flux_engine.core.errors import FluxError
from flux_engine.generators.sandbox import _host, _wire

from .conftest import request


class _Scripted:
    """A worker that answers with *replies*, in order, and records what it was sent."""

    def __init__(self, replies: List[Dict[str, Any]]) -> None:
        self.replies = list(replies)
        self.sent: List[Dict[str, Any]] = []

    def put(self, document: Dict[str, Any]) -> None:
        self.sent.append(document)

    def take(self) -> Dict[str, Any]:
        if not self.replies:
            raise _host._Gone("it closed its pipe")
        return self.replies.pop(0)

    def error_tail(self) -> str:
        return ""

    def stop(self) -> None:
        pass


def _generator(replies: List[Dict[str, Any]]) -> _host.SandboxedGenerator:
    return _host.SandboxedGenerator(_Scripted(replies), "learned (fxgen-plugin 1.0)", "seatbelt")


_SHAPE = {
    "op": "returned",
    "outer": {"class": "list", "length": 2},
    "columns": [{"class": "list", "length": 3}, {"class": "tuple", "length": 3}],
}


def test_a_well_formed_reply_is_rebuilt_as_the_plugin_returned_it() -> None:
    replies = [
        _SHAPE,
        {"op": "chunk", "column": 0, "offset": 0, "kind": "s", "values": ["a", None]},
        {"op": "chunk", "column": 0, "offset": 2, "kind": "s", "values": ["c"]},
        {"op": "chunk", "column": 1, "offset": 0, "kind": "i", "values": [1, 2, 3]},
        {"op": "done"},
    ]
    assert _generator(replies).generate(request(2, 3), 0, 3) == [["a", None, "c"], (1, 2, 3)]


@pytest.mark.parametrize(
    ("replies", "needle"),
    [
        ([{"op": "stated"}], "answered generate with something else"),
        (
            [_SHAPE, {"op": "chunk", "column": 5, "offset": 0, "kind": "s", "values": []}],
            "a column that was not asked for",
        ),
        (
            [_SHAPE, {"op": "chunk", "column": 0, "offset": 1, "kind": "s", "values": ["a"]}],
            "out of order",
        ),
        (
            [_SHAPE, {"op": "chunk", "column": 0, "offset": 0, "kind": "s", "values": ["a"] * 4}],
            "more values than the column has rows",
        ),
        ([_SHAPE, {"op": "done"}], "fewer values than the column has rows"),
        (
            [{"op": "returned", "outer": {"class": "list", "length": 2}}],
            "no columns for a list of the right length",
        ),
        (
            [{"op": "returned", "outer": {"class": "list", "length": -1}, "columns": []}],
            "not a whole number",
        ),
        (
            [{**_SHAPE, "columns": [{"class": "list", "length": 3}]}],
            "a shape that is not the one asked for",
        ),
        (
            [_SHAPE, {"op": "chunk", "column": 0, "offset": 0, "kind": "s", "values": [7]}],
            "values that do not read",
        ),
        ([_SHAPE], "closed its pipe"),
    ],
)
def test_a_reply_that_is_not_the_one_asked_for_ends_the_worker(
    replies: List[Dict[str, Any]], needle: str
) -> None:
    with pytest.raises(FluxError) as refused:
        _generator(replies).generate(request(2, 3), 0, 3)
    assert refused.value.code.code == "FLX-3127"
    assert needle in str(refused.value)


def test_the_shape_alone_answers_a_list_of_the_wrong_length() -> None:
    """The values of a column of the wrong length never cross: the length is what the refusal needs."""
    reply = {
        "op": "returned",
        "outer": {"class": "tuple", "length": 2},
        "columns": [{"class": "list", "length": 10**12}, {"class": "ndarray"}],
    }
    returned = _generator([reply, {"op": "done"}]).generate(request(2, 3), 0, 3)
    assert isinstance(returned, tuple) and len(returned[0]) == 10**12
    assert type(returned[1]).__name__ == "ndarray"


def test_a_plugin_s_exception_crosses_as_its_class() -> None:
    with pytest.raises(_host.PluginRaised) as raised:
        _generator([{"op": "raised", "class": "ValueError"}]).generate(request(1, 1), 0, 1)
    assert type(raised.value).__name__ == "ValueError"
    assert not isinstance(raised.value, ValueError) and isinstance(raised.value, _host.PluginRaised)


def test_the_request_names_the_range_it_asks_for() -> None:
    worker = _Scripted([{"op": "raised", "class": "E"}])
    generator = _host.SandboxedGenerator(worker, "p", "seatbelt")
    with pytest.raises(_host.PluginRaised):
        generator.generate(request(1, 9), 4, 6)
    assert (worker.sent[0]["start"], worker.sent[0]["stop"]) == (4, 6)


@settings(max_examples=400, deadline=None)
@given(st.binary(max_size=256))
def test_random_bytes_on_the_pipe_raise_only_the_protocol_s_errors(data: bytes) -> None:
    stream = io.BytesIO(data)
    try:
        document = _frames.read_header(stream, 1 << 16)
    except (EOFError, _frames.FrameError):
        return
    for value in document.values():
        try:
            _wire.decode_value(value)
        except _wire.WireError:
            pass


_JSON = st.recursive(
    st.one_of(st.none(), st.booleans(), st.integers(), st.text(max_size=8)),
    lambda inner: st.one_of(
        st.lists(inner, max_size=4), st.dictionaries(st.text(max_size=4), inner, max_size=4)
    ),
    max_leaves=12,
)


@settings(max_examples=400, deadline=None)
@given(_JSON)
def test_any_json_is_a_value_or_a_wire_error(document: Any) -> None:
    try:
        _wire.decode_value(document)
    except _wire.WireError:
        pass


@settings(max_examples=200, deadline=None)
@given(st.text(max_size=3), _JSON)
def test_any_chunk_is_values_or_a_wire_error(kind: str, items: Any) -> None:
    try:
        _wire.decode_columns_value(kind, items)
    except _wire.WireError:
        pass
