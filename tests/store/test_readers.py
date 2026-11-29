# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The media-type readers refuse what their format does not define, and run no code."""

from __future__ import annotations

import gzip
import hashlib
import io
import zlib
from pathlib import Path
from typing import Any, List

import numpy
import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from flux_engine.core.errors import FluxError
from flux_engine.store import (
    CLIQUE_TABLE,
    decode_clique_table,
    encode_clique_table,
    inflate_ndjson,
    media,
    read_blob,
    read_markdown,
    write_blob,
)

from .conftest import digest_of

FUZZ = settings(max_examples=300, deadline=None, suppress_health_check=[HealthCheck.too_slow])


# ----------------------------------------------------------------- clique table


def table(shape: Any = (3, 4, 2)) -> "numpy.ndarray[Any, Any]":
    return numpy.arange(int(numpy.prod(shape)), dtype=numpy.int64).reshape(shape) - 5


def test_clique_table_round_trip() -> None:
    values = table()
    data = encode_clique_table(values)
    decoded = decode_clique_table(data, values.shape)
    assert decoded.dtype == numpy.dtype("<i8")
    assert decoded.shape == values.shape
    assert (decoded == values).all()
    assert not decoded.flags.writeable


@pytest.mark.parametrize("shape", [(1,), (7,), (1, 1), (5, 3), (2, 3, 4, 5)])
def test_the_rendered_header_is_the_one_numpy_writes(shape: Any) -> None:
    values = table(shape)
    buffer = io.BytesIO()
    numpy.lib.format.write_array(buffer, values, version=(1, 0), allow_pickle=False)
    assert buffer.getvalue() == encode_clique_table(values)
    assert (decode_clique_table(buffer.getvalue(), shape) == values).all()


def test_numpy_load_reads_what_the_encoder_wrote(tmp_path: Path) -> None:
    values = table((4, 6))
    path = tmp_path / "t.npy"
    path.write_bytes(encode_clique_table(values))
    assert (numpy.load(path, allow_pickle=False) == values).all()


def test_clique_table_through_the_store(store: Path) -> None:
    values = table((2, 5))
    descriptor = write_blob(store, CLIQUE_TABLE, encode_clique_table(values))
    assert (decode_clique_table(read_blob(store, descriptor), (2, 5)) == values).all()


@pytest.mark.parametrize(
    "mutate",
    [
        lambda d: d[:-1],
        lambda d: d + b"\x00",
        lambda d: b"X" + d[1:],
        lambda d: d[:20] + b"\x20" + d[21:],
        lambda d: b"",
    ],
)
def test_a_damaged_table_is_refused(mutate: Any) -> None:
    values = table((3, 3))
    with pytest.raises(FluxError) as caught:
        decode_clique_table(mutate(encode_clique_table(values)), (3, 3))
    assert caught.value.code.code == "FLX-3803"


def test_a_table_of_another_shape_dtype_or_order_is_refused() -> None:
    data = encode_clique_table(table((3, 4)))
    for shape in [(4, 3), (12,), (3, 4, 1), (3, 5)]:
        with pytest.raises(FluxError):
            decode_clique_table(data, shape)
    for other in (
        numpy.zeros((3, 4), dtype="<i4"),
        numpy.zeros((3, 4), dtype="<f8"),
        numpy.asfortranarray(table((3, 4))),
    ):
        buffer = io.BytesIO()
        numpy.lib.format.write_array(buffer, other, version=(1, 0), allow_pickle=False)
        with pytest.raises(FluxError):
            decode_clique_table(buffer.getvalue(), (3, 4))


def test_an_object_array_with_a_pickle_is_refused_without_loading_it() -> None:
    buffer = io.BytesIO()
    numpy.lib.format.write_array(buffer, numpy.array([{"a": 1}], dtype=object), allow_pickle=True)
    with pytest.raises(FluxError):
        decode_clique_table(buffer.getvalue(), (1,))


@pytest.mark.parametrize(
    "shape", [(), (0,), (-1,), (2, 0), (True,), (1.0,), ("3",), None, 5, (1,) * 40]
)
def test_a_bad_shape_is_refused(shape: Any) -> None:
    with pytest.raises(FluxError):
        decode_clique_table(b"", shape)


@pytest.mark.parametrize(
    "bad", [[1, 2], numpy.zeros(3, dtype="<i4"), numpy.zeros(0, dtype=numpy.int64)]
)
def test_the_encoder_takes_an_int64_array_only(bad: Any) -> None:
    with pytest.raises(FluxError):
        encode_clique_table(bad)


@FUZZ
@given(st.binary(max_size=300), st.lists(st.integers(-3, 9), max_size=4))
def test_fuzzed_clique_tables_raise_only_flux_errors(data: bytes, shape: List[int]) -> None:
    try:
        decode_clique_table(data, shape)
    except FluxError:
        pass


@FUZZ
@given(st.lists(st.integers(1, 6), min_size=1, max_size=4), st.integers(0, 40), st.integers(0, 255))
def test_a_single_changed_byte_of_a_table_is_refused_or_changes_a_cell(
    shape: List[int], at: int, new: int
) -> None:
    data = bytearray(encode_clique_table(table(tuple(shape))))
    position = at % len(data)
    data[position] = new
    try:
        decode_clique_table(bytes(data), shape)
    except FluxError:
        return
    assert position >= len(data) - 8 * int(numpy.prod(shape)) or bytes(data) == encode_clique_table(
        table(tuple(shape))
    )


# --------------------------------------------------------------------- markdown


def test_markdown_accepts_ordinary_text() -> None:
    assert (
        read_markdown("# Roses\r\n\tpruned in March\n".encode()) == "# Roses\r\n\tpruned in March\n"
    )
    assert read_markdown("café".encode()) == "café"
    assert read_markdown(b"") == ""


@pytest.mark.parametrize(
    "body",
    [
        b"\xff\xfe",
        "café".encode(),
        b"bell \x07",
        b"escape \x1b[0m",
        b"nul \x00",
        "next line \u0085".encode(),
        b"\xed\xa0\x80",
    ],
)
def test_markdown_refuses_what_it_does_not_define(body: bytes) -> None:
    with pytest.raises(FluxError) as caught:
        read_markdown(body)
    assert caught.value.code.code == "FLX-3803"


def test_markdown_refuses_more_than_its_cap() -> None:
    with pytest.raises(FluxError):
        read_markdown(b"a" * (media.MEDIA_TYPES[media.TEXT_MARKDOWN].cap + 1))


@FUZZ
@given(
    st.binary(max_size=200) | st.text(max_size=60).map(lambda s: s.encode("utf-8", "surrogatepass"))
)
def test_fuzzed_markdown_raises_only_flux_errors(body: bytes) -> None:
    try:
        text = read_markdown(body)
    except FluxError:
        return
    assert text.encode() == body


# ----------------------------------------------------------------------- ndjson


def gz(data: bytes) -> bytes:
    return gzip.compress(data, mtime=0)


PLAIN = b'{"bed": 1}\n{"bed": 2}\n'


def test_ndjson_inflates_within_its_bound() -> None:
    assert inflate_ndjson(gz(PLAIN), plain_size=len(PLAIN), plain_digest=digest_of(PLAIN)) == PLAIN
    assert inflate_ndjson(gz(b""), plain_size=0, plain_digest=digest_of(b"")) == b""


def test_ndjson_large_stream_in_steps() -> None:
    big = b'{"leaf": 1}\n' * 50_000
    assert inflate_ndjson(gz(big), plain_size=len(big), plain_digest=digest_of(big)) == big


@pytest.mark.parametrize(
    "name",
    [
        "wrong digest",
        "too small",
        "too large",
        "truncated",
        "trailing",
        "two members",
        "not gzip",
        "zlib not gzip",
    ],
)
def test_ndjson_refusals(name: str) -> None:
    size, digest, body = len(PLAIN), digest_of(PLAIN), gz(PLAIN)
    if name == "wrong digest":
        digest = digest_of(b"other")
    elif name == "too small":
        size -= 1
    elif name == "too large":
        size += 1
    elif name == "truncated":
        body = body[:-6]
    elif name == "trailing":
        body += b"\x00"
    elif name == "two members":
        body += gz(PLAIN)
    elif name == "not gzip":
        body = b"plain text, not gzip"
    elif name == "zlib not gzip":
        body = zlib.compress(PLAIN)
    with pytest.raises(FluxError) as caught:
        inflate_ndjson(body, plain_size=size, plain_digest=digest)
    assert caught.value.code.code == "FLX-3803"


@pytest.mark.parametrize(
    "size,digest",
    [
        (True, "sha256:" + "0" * 64),
        (-1, "sha256:" + "0" * 64),
        (2**40, "sha256:" + "0" * 64),
        (1, "sha256:abc"),
        (1, None),
    ],
)
def test_ndjson_refuses_bad_statements(size: Any, digest: Any) -> None:
    with pytest.raises(FluxError):
        inflate_ndjson(gz(b"x"), plain_size=size, plain_digest=digest)


def test_a_gzip_bomb_is_refused_before_inflating_past_the_stated_size(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bomb = gz(b"\x00" * (64 * 1024 * 1024))
    assert len(bomb) < 100_000
    produced: List[int] = []
    real = zlib.decompressobj

    class Watching:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            self.inner = real(*args, **kwargs)

        def decompress(self, data: bytes, limit: int = 0) -> bytes:
            out = self.inner.decompress(data, limit)
            produced.append(len(out))
            return out

        def __getattr__(self, name: str) -> Any:
            return getattr(self.inner, name)

    monkeypatch.setattr(media.zlib, "decompressobj", Watching)
    wrong = hashlib.sha256(b"").hexdigest()
    with pytest.raises(FluxError):
        inflate_ndjson(bomb, plain_size=1000, plain_digest="sha256:" + wrong)
    assert max(produced) <= 1001
    assert sum(produced) <= 1001


@FUZZ
@given(st.binary(max_size=200), st.integers(0, 300))
def test_fuzzed_ndjson_raises_only_flux_errors(body: bytes, size: int) -> None:
    try:
        inflate_ndjson(body, plain_size=size, plain_digest="sha256:" + "0" * 64)
    except FluxError:
        pass


@FUZZ
@given(st.binary(max_size=400), st.integers(0, 600))
def test_fuzzed_valid_gzip_with_any_stated_size_raises_only_flux_errors(
    plain: bytes, size: int
) -> None:
    try:
        out = inflate_ndjson(gz(plain), plain_size=size, plain_digest=digest_of(plain))
    except FluxError:
        assert size != len(plain)
        return
    assert out == plain
