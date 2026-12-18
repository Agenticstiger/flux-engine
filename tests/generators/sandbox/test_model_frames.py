# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""A plugin's model crosses to its worker as one frame, and nothing else crosses with it.

ADR 0042 section 4 step 3, as amended 2026-12-17. The engine sends a ``model`` request naming the
size, then one payload frame holding exactly that many bytes; the worker reads the frame within that
size, hands it to the plugin's ``load_model(data)`` and answers ``loaded``, ``noLoadModel`` or
``raised``. A frame longer than its request, a size out of range or a second model ends the worker.
"""

from __future__ import annotations

import contextlib
from pathlib import Path
from typing import Any, Dict, List

import pytest

from flux_engine.core.errors import FluxError
from flux_engine.generators.sandbox import _host, _limits
from flux_engine.store.descriptor import Descriptor
from flux_engine.store.media import MODEL_WEIGHTS

from .conftest import start

#: A plugin that keeps the model it is handed and reports its length and first byte as values.
_KEEPS = """
class Generator:
    def __init__(self, options):
        self.model = None

    def statement(self, request):
        return {}

    def load_model(self, data):
        if not isinstance(data, bytes):
            raise TypeError("not bytes")
        self.model = data

    def generate(self, request, start, stop):
        return [[len(self.model), self.model[0]] [:stop - start]]


def factory(options):
    return Generator(options)
"""

_DESCRIPTOR = Descriptor(MODEL_WEIGHTS, "sha256:" + "ab" * 32, 3)


class _Scripted:
    """A worker that answers with *replies*, in order, and records the frames it was sent."""

    def __init__(self, replies: List[Dict[str, Any]]) -> None:
        self.replies = list(replies)
        self.sent: List[Any] = []

    def put(self, document: Dict[str, Any]) -> None:
        self.sent.append(document)

    def put_payload(self, data: bytes) -> None:
        self.sent.append(data)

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


def _scripted(replies: List[Dict[str, Any]]) -> _host.SandboxedGenerator:
    return _host.SandboxedGenerator(_Scripted(replies), "learned (fxgen-plugin 1.0)", "seatbelt")


# ----------------------------------------------------------------------------- the engine's side


def test_the_request_names_the_model_and_the_bytes_follow_it() -> None:
    generator = _scripted([{"op": "loaded"}])
    generator.load_model(_DESCRIPTOR, b"abc")
    worker = generator._worker
    assert worker.sent == [  # type: ignore[attr-defined]
        {"op": "model", "mediaType": MODEL_WEIGHTS, "digest": _DESCRIPTOR.digest, "size": 3},
        b"abc",
    ]


def test_a_plugin_without_the_hook_is_told_apart_from_one_that_raised() -> None:
    with pytest.raises(_host.NoModelHook):
        _scripted([{"op": "noLoadModel"}]).load_model(_DESCRIPTOR, b"abc")
    with pytest.raises(_host.PluginRaised) as raised:
        _scripted([{"op": "raised", "class": "ValueError"}]).load_model(_DESCRIPTOR, b"abc")
    assert type(raised.value).__name__ == "ValueError"


@pytest.mark.parametrize("reply", [{"op": "stated"}, {"op": "ready"}, {}])
def test_any_other_answer_to_a_model_ends_the_worker(reply: Dict[str, Any]) -> None:
    with pytest.raises(FluxError) as refused:
        _scripted([reply]).load_model(_DESCRIPTOR, b"abc")
    assert refused.value.code.code == "FLX-3127"
    assert "answered a model with something else" in str(refused.value)


class _Big(bytes):
    """Bytes that say they are one past the bound, so the test holds no gibibyte."""

    def __len__(self) -> int:
        return _limits.MODEL_LIMIT + 1


def test_a_model_past_the_bound_is_refused_before_the_pipe_is_touched() -> None:
    worker = _host._Worker.__new__(_host._Worker)  # no process: the pipe is never reached
    with pytest.raises(_host.RequestNotSent):
        worker.put_payload(_Big())


# ----------------------------------------------------------------------------- the worker's side


def test_the_plugin_takes_the_model_in_its_worker(site: Path) -> None:
    from .conftest import request

    generator = start(site, _KEEPS)
    try:
        generator.load_model(_DESCRIPTOR, b"xyz")
        assert generator.generate(request(1, 1), 0, 1) == [[3]]
    finally:
        generator.close()


def _ended(generator: _host.SandboxedGenerator) -> None:
    with pytest.raises(_host._Gone):
        generator._worker.take()


def test_a_frame_longer_than_its_request_ends_the_worker(site: Path) -> None:
    generator = start(site, _KEEPS)
    try:
        generator._worker.put({"op": "model", "size": 2})
        generator._worker.put_payload(b"xyz")
        _ended(generator)
    finally:
        generator.close()


def test_a_frame_shorter_than_its_request_ends_the_worker(site: Path) -> None:
    generator = start(site, _KEEPS)
    try:
        generator._worker.put({"op": "model", "size": 4})
        generator._worker.put_payload(b"xyz")
        _ended(generator)
    finally:
        generator.close()


@pytest.mark.parametrize("size", [-1, True, "3", _limits.MODEL_LIMIT + 1, None])
def test_a_size_that_is_not_a_whole_number_in_range_ends_the_worker(site: Path, size: Any) -> None:
    generator = start(site, _KEEPS)
    try:
        generator._worker.put({"op": "model", "size": size})
        _ended(generator)
    finally:
        generator.close()


def test_a_second_model_ends_the_worker(site: Path) -> None:
    generator = start(site, _KEEPS)
    try:
        generator.load_model(_DESCRIPTOR, b"xyz")
        # The worker ends on the second request's header, so its payload may meet a closed pipe.
        with contextlib.suppress(_host._Gone):
            generator._worker.put({"op": "model", "size": 3})
            generator._worker.put_payload(b"xyz")
        _ended(generator)
    finally:
        generator.close()


def test_a_payload_sent_after_the_worker_ended_is_the_worker_ending_not_a_broken_pipe(
    site: Path,
) -> None:
    generator = start(site, _KEEPS)
    try:
        generator.load_model(_DESCRIPTOR, b"xyz")
        generator._worker.put({"op": "model", "size": 3})
        generator._worker.process.wait(
            timeout=30
        )  # the worker has refused the second model and left
        with pytest.raises(_host._Gone, match="exit status"):
            generator._worker.put_payload(b"xyz")
    finally:
        generator.close()


def test_a_model_handed_to_a_worker_that_already_ended_is_flx_3127(site: Path) -> None:
    generator = start(site, _KEEPS)
    try:
        generator.load_model(_DESCRIPTOR, b"xyz")
        generator._worker.put({"op": "model", "size": 3})
        generator._worker.process.wait(timeout=30)
        with pytest.raises(FluxError) as refused:
            generator.load_model(_DESCRIPTOR, b"xyz")
        assert refused.value.code.code == "FLX-3127"
    finally:
        generator.close()


_ASYNC = """
class Generator:
    def statement(self, request):
        return {}

    async def load_model(self, data):
        return None

    def generate(self, request, start, stop):
        return [["x"] * (stop - start)]


def factory(options):
    return Generator()
"""


def test_a_load_model_that_only_makes_a_coroutine_is_refused_as_not_taken(site: Path) -> None:
    generator = start(site, _ASYNC)
    try:
        with pytest.raises(_host.PluginRaised) as raised:
            generator.load_model(_DESCRIPTOR, b"xyz")
        assert type(raised.value).__name__ == "TypeError"
    finally:
        generator.close()
