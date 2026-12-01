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
import subprocess
import sys
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Dict, List

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from flux_engine.consumers import _frames
from flux_engine.core.errors import FluxError
from flux_engine.generators.sandbox import _host, _limits, _wire

from ..conftest import make_distribution
from .conftest import request, start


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

    def idle(self) -> None:
        pass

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
        (
            [_SHAPE, {"op": "chunk", "column": [1], "offset": 0, "kind": "s", "values": []}],
            "a column that was not asked for",
        ),
        (
            [_SHAPE, {"op": "chunk", "column": {}, "offset": 0, "kind": "s", "values": []}],
            "a column that was not asked for",
        ),
        (
            [_SHAPE, {"op": "chunk", "column": True, "offset": 0, "kind": "s", "values": []}],
            "a column that was not asked for",
        ),
        (
            [{"op": "returned", "outer": {"class": "list", "length": 2**70}, "columns": []}],
            "not a whole number",
        ),
        (
            [{**_SHAPE, "columns": [{"class": "list", "length": 2**70}, {"class": "list"}]}],
            "not a whole number",
        ),
    ],
)
def test_a_reply_that_is_not_the_one_asked_for_ends_the_worker(
    replies: List[Dict[str, Any]], needle: str
) -> None:
    with pytest.raises(FluxError) as refused:
        _generator(replies).generate(request(2, 3), 0, 3)
    assert refused.value.code.code == "FLX-3127"
    assert needle in str(refused.value)


def test_a_value_the_worker_could_not_frame_is_refused_naming_the_column_and_the_row() -> None:
    replies = [_SHAPE, {"op": "unreadable", "column": 0, "row": 1}]
    with pytest.raises(FluxError) as refused:
        _generator(replies).generate(request(2, 3), 0, 3)
    assert refused.value.code.code == "FLX-3121"
    assert "column 'c0', row 1" in str(refused.value)
    assert "cannot carry" in str(refused.value)


def test_a_range_that_does_not_start_at_zero_names_the_row_in_the_whole_table() -> None:
    replies = [_SHAPE, {"op": "unreadable", "column": 1, "row": 2}]
    with pytest.raises(FluxError) as refused:
        _generator(replies).generate(request(2, 13), 10, 13)
    assert "column 'c1', row 12" in str(refused.value)


def test_a_request_nested_deeper_than_the_wire_carries_is_refused_and_never_sent() -> None:
    deep: Any = 1
    for _ in range(_wire.MAX_DEPTH + 5):
        deep = [deep]
    worker = _Scripted([{"op": "stated", "value": None}])
    asked = replace(request(1, 3), options={"deep": deep})
    for call in ("generate", "statement"):
        generator = _host.SandboxedGenerator(worker, "learned (fxgen-plugin 1.0)", "seatbelt")
        with pytest.raises(FluxError) as refused:
            if call == "generate":
                generator.generate(asked, 0, 3)
            else:
                generator.statement(asked)
        assert refused.value.code.code == "FLX-3127"
        assert "was not sent" in str(refused.value)
        assert f"nests deeper than {_wire.MAX_DEPTH} levels" in str(refused.value)
    assert worker.sent == [] and worker.replies


def test_a_request_larger_than_one_frame_is_refused_and_the_worker_is_not_blamed(
    site: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = """
class Generator:
    def statement(self, request):
        return {}

    def generate(self, request, start, stop):
        return [["x"] * (stop - start) for _ in request.columns]


def factory(options):
    return Generator()
"""
    worker = start(site, source)
    try:
        assert worker.generate(request(1, 2), 0, 2) == [["x", "x"]]
        with monkeypatch.context() as small:
            small.setattr(_limits, "REQUEST_LIMIT", 2048)
            with pytest.raises(FluxError) as refused:
                worker.generate(request(200, 2), 0, 2)
        assert refused.value.code.code == "FLX-3127"
        assert "was not sent" in str(refused.value)
        assert "the plugin's sandboxed worker failed" not in str(refused.value)
        assert "one frame to the worker may carry" in str(refused.value)
        with pytest.raises(FluxError) as closed:
            worker.generate(request(1, 2), 0, 2)
        assert closed.value.code.code == "FLX-3127"
    finally:
        worker.close()


@pytest.mark.parametrize("value", ["a\ud800", 10**5000], ids=["not-unicode", "many-digits"])
def test_a_request_holding_a_value_no_frame_carries_is_refused_as_not_sent(
    site: Path, value: Any
) -> None:
    source = """
class Generator:
    def statement(self, request):
        return {}

    def generate(self, request, start, stop):
        return []


def factory(options):
    return Generator()
"""
    worker = start(site, source)
    try:
        asked = replace(request(), options={"k": value})
        with pytest.raises(FluxError) as refused:
            worker.statement(asked)
        assert refused.value.code.code == "FLX-3127"
        assert "was not sent" in str(refused.value)
        assert "the plugin's sandboxed worker failed" not in str(refused.value)
    finally:
        worker.close()


def test_a_worker_whose_watch_cannot_start_is_refused_as_not_started(
    site: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse(self: Any) -> None:
        raise RuntimeError("can't start new thread")

    monkeypatch.setattr(_host.threading.Thread, "start", refuse)
    with pytest.raises(FluxError) as refused:
        start(site, "def factory(options):\n    return None\n")
    assert refused.value.code.code == "FLX-3127"
    assert "could not be started" in str(refused.value)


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


# ----------------------------------------------------------------------------- the first reply


class _Handshake:
    """A worker that answers ``init`` with one scripted reply, built from the token the engine sent."""

    reply: Any = None

    def __init__(self, argv: Any, limits: Any) -> None:
        self.sent: List[Dict[str, Any]] = []

    def put(self, document: Dict[str, Any]) -> None:
        self.sent.append(document)

    def take(self) -> Dict[str, Any]:
        token = self.sent[0]["token"]
        return {key: (token if value == "<token>" else value) for key, value in self.reply.items()}

    def error_tail(self) -> str:
        return ""

    def idle(self) -> None:
        pass

    def stop(self) -> None:
        pass

    def end(self) -> None:
        pass


def _started(site: Path, monkeypatch: pytest.MonkeyPatch, reply: Dict[str, Any]) -> Any:
    from flux_engine.generators import registry

    make_distribution(site, plugin_source="def factory(options):\n    return object()\n")
    resolved = registry.resolve("learned", "fxgen-plugin", "1.0", generator_path=site)
    monkeypatch.setattr(_Handshake, "reply", reply)
    monkeypatch.setattr(_host, "_Worker", _Handshake)
    return _host.start(
        resolved,
        expose_id="e",
        options={},
        name="learned (fxgen-plugin 1.0)",
        mechanism="landlock",
    )


_READY = {"op": "ready", "protocol": _limits.PROTOCOL, "token": "<token>", "file": "/x"}


@pytest.mark.parametrize(
    "reply",
    [
        {**_READY, "token": "0" * 64},
        {**_READY, "protocol": "flux-generator-worker/2"},
        {**_READY, "protocol": None},
        {"op": "failed", "phase": "import", "token": "0" * 64, "error": {}},
        {"op": "stray"},
    ],
)
def test_a_first_reply_with_another_token_or_protocol_ends_the_worker(
    site: Path, monkeypatch: pytest.MonkeyPatch, reply: Dict[str, Any]
) -> None:
    with pytest.raises(FluxError) as refused:
        _started(site, monkeypatch, reply)
    assert refused.value.code.code == "FLX-3127"
    assert "its first answer is not this protocol's ready, with this run's token" in str(
        refused.value
    )


def test_a_failed_reply_for_the_confine_phase_is_a_refusal_naming_the_sandbox(
    site: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    reply = {
        "op": "failed",
        "phase": "confine",
        "error": {
            "class": "ConfineError",
            "text": "landlock_restrict_self failed",
            "missing": None,
        },
    }
    with pytest.raises(FluxError) as refused:
        _started(site, monkeypatch, reply)
    assert refused.value.code.code == "FLX-3126"
    assert "could not confine itself under landlock" in str(refused.value)
    assert "nothing of the plugin was imported" in str(refused.value)


def test_a_failed_reply_for_the_origin_phase_is_checked_against_the_record(
    site: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    reply = {"op": "failed", "phase": "origin", "token": "<token>", "origin": "/elsewhere/x.py"}
    with pytest.raises(FluxError) as refused:
        _started(site, monkeypatch, reply)
    assert refused.value.code.code == "FLX-3118"


def test_a_float_in_a_header_is_refused_by_the_engine_reading_it() -> None:
    worker = _host._Worker.__new__(_host._Worker)
    worker.process = SimpleNamespace(stdout=io.BytesIO(_frame(b'{"op":"ready","n":1.5}')))  # type: ignore[assignment]
    worker.end = lambda: None  # type: ignore[method-assign]
    with pytest.raises(_host._Gone) as refused:
        worker.take()
    assert "broke the protocol" in str(refused.value)


def test_a_float_in_a_header_is_refused_by_the_worker_reading_it() -> None:
    frame = _frame(b'{"op":"init","protocol":"' + _limits.PROTOCOL.encode() + b'","n":0.5}')
    done = subprocess.run(
        [sys.executable, "-I", "-S", "-B", str(_host._WORKER)],
        input=frame,
        capture_output=True,
        timeout=60,
        check=False,
    )
    assert done.returncode == 2 and done.stdout == b""


def _frame(data: bytes) -> bytes:
    return len(data).to_bytes(4, "big") + data


# ----------------------------------------------------------------------------- a value no frame carries

_UNFRAMEABLE = """
class Generator:
    def __init__(self, options):
        self.bad = options["bad"]
        self.asked = 0

    def statement(self, request):
        return {"text": "a\\ud800"} if self.bad == "text" else {"fine": True}

    def generate(self, request, start, stop):
        self.asked += 1
        rows = stop - start
        if self.asked == 1 and self.bad == "digits":
            return [[0] * rows, [0, 10 ** 5000] + [0] * (rows - 2)]
        if self.asked == 1 and self.bad == "text":
            return [["a"] * rows, ["a\\ud800"] * rows]
        return [["ok"] * rows, ["ok"] * rows]


def factory(options):
    return Generator(options)
"""


@pytest.mark.parametrize(("bad", "row"), [("digits", 1), ("text", 0)])
def test_a_column_value_no_frame_carries_is_refused_naming_the_column_and_the_row(
    site: Path, bad: str, row: int
) -> None:
    worker = start(site, _UNFRAMEABLE, options={"bad": bad})
    try:
        with pytest.raises(FluxError) as refused:
            worker.generate(request(2, 3), 0, 3)
        assert refused.value.code.code == "FLX-3121"
        assert f"column 'c1', row {row}" in str(refused.value)
        assert "cannot carry" in str(refused.value)
        assert "Traceback" not in str(refused.value)
        # The worker ended no call: it answers the next request, which holds no such value.
        assert worker.generate(request(2, 3), 0, 3) == [["ok"] * 3, ["ok"] * 3]
    finally:
        worker.close()


def test_a_statement_holding_text_no_frame_carries_does_not_end_the_worker(site: Path) -> None:
    worker = start(site, _UNFRAMEABLE, options={"bad": "text"})
    try:
        stated = worker.statement(request())
        assert type(stated).__name__ == "value that does not cross"
        assert type(worker.statement(request())).__name__ == "value that does not cross"
        with pytest.raises(FluxError) as refused:
            worker.generate(request(2, 2), 0, 2)
        assert refused.value.code.code == "FLX-3121"
        assert worker.generate(request(2, 2), 0, 2) == [["ok", "ok"], ["ok", "ok"]]
    finally:
        worker.close()
