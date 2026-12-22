# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The closed table of media types a store holds, and the readers of their bodies.

One module-level mapping, :data:`MEDIA_TYPES`, names each media type, its cap in
bytes and its reader (ADR 0040 section 5). There is no registration call: adding
a row is a change to this file, which brings the reader and its fuzz test. No
reader runs code from the bytes it reads, and none imports more than the
standard library.
"""

from __future__ import annotations

import re
import unicodedata
import zlib
from dataclasses import dataclass
from types import MappingProxyType
from typing import Any, Callable, List, Mapping

from flux_engine.core.canonical import sha256_hex
from flux_engine.core.errors import FluxError
from flux_engine.store.errors import FLX_3803

__all__ = [
    "CLIQUE_TABLE",
    "MEDIA_TYPES",
    "MODEL_WEIGHTS",
    "NDJSON_GZIP",
    "NDJSON_PLAIN_CAP",
    "RECORD_JSON",
    "TEXT_MARKDOWN",
    "MediaType",
    "inflate_ndjson",
    "read_markdown",
]

KIB = 1024
MIB = 1024 * KIB
GIB = 1024 * MIB

CLIQUE_TABLE = "application/vnd.agentics.flux.clique-table.v1+npy"
TEXT_MARKDOWN = "text/markdown"
RECORD_JSON = "application/vnd.agentics.flux.record.v1+json"
NDJSON_GZIP = "application/vnd.agentics.flux.ndjson.v1+gzip"
#: A generator plugin's model: one uncompressed file whose bytes only the plugin reads, in its
#: sandboxed worker (ADR 0042 section 4 step 3). The name is the one the ModelPack model
#: specification (v0.0.7, Apache-2.0) gives an unarchived, uncompressed weights layer, so the
#: standard tools that copy a store to a registry name the blob as they name model weights.
MODEL_WEIGHTS = "application/vnd.cncf.model.weight.v1.raw"

#: The most plain bytes a compressed record may state.
NDJSON_PLAIN_CAP = GIB

_DIGEST = re.compile(r"\Asha256:[0-9a-f]{64}\Z")
_ALLOWED_CONTROLS = "\n\r\t"
_INFLATE_STEP = 64 * KIB


def _refuse(check: str) -> FluxError:
    return FluxError(FLX_3803, check)


def read_markdown(data: bytes) -> str:
    """*data* as text: UTF-8, in its NFC form, with no control character but ``\\n``, ``\\r`` and ``\\t``."""
    if not isinstance(data, (bytes, bytearray, memoryview)):
        raise _refuse("the body is not bytes")
    if len(data) > MEDIA_TYPES[TEXT_MARKDOWN].cap:
        raise _refuse("the text is longer than its media type allows")
    try:
        text = bytes(data).decode("utf-8")
    except UnicodeDecodeError:
        raise _refuse("the text is not UTF-8") from None
    if not unicodedata.is_normalized("NFC", text):
        raise _refuse("the text is not in its NFC form")
    for character in text:
        if character not in _ALLOWED_CONTROLS and unicodedata.category(character) == "Cc":
            raise _refuse("the text holds a control character")
    return text


def _for_the_plugin_only(data: bytes) -> bytes:
    """Refuse: no reader in the engine parses a model; its bytes go to the plugin's worker only."""
    raise _refuse("a model is read by its plugin in a sandboxed worker, never by the engine")


def _passthrough(data: bytes) -> bytes:
    """The bytes as read; the caller that named the descriptor parses them under its own bounds."""
    return bytes(data)


def inflate_ndjson(data: bytes, *, plain_size: int, plain_digest: str) -> bytes:
    """The plain bytes of a gzip stream, inflated within *plain_size* and checked against *plain_digest*.

    The stream is inflated in bounded steps and refused as soon as its output
    would pass *plain_size*, so a bomb never grows past that bound. One gzip
    member only: trailing bytes are refused. The plain bytes' SHA-256 must equal
    *plain_digest*. Nothing about a line is read here.
    """
    if not isinstance(data, (bytes, bytearray, memoryview)):
        raise _refuse("the body is not bytes")
    if isinstance(plain_size, bool) or not isinstance(plain_size, int):
        raise _refuse("the stated plain size is not a whole number")
    if not 0 <= plain_size <= NDJSON_PLAIN_CAP:
        raise _refuse("the stated plain size is outside the bound")
    if not isinstance(plain_digest, str) or _DIGEST.match(plain_digest) is None:
        raise _refuse("the stated plain digest is not sha256 and 64 lowercase hex digits")
    source = memoryview(data)
    inflater = zlib.decompressobj(wbits=31)
    pieces: List[bytes] = []
    produced = 0
    position = 0
    try:
        while not inflater.eof:
            if inflater.unconsumed_tail:
                step = inflater.unconsumed_tail
            else:
                step = bytes(source[position : position + _INFLATE_STEP])
                position += len(step)
                if not step:
                    raise _refuse("the compressed stream ends early")
            out = inflater.decompress(step, plain_size - produced + 1)
            produced += len(out)
            if produced > plain_size:
                raise _refuse("the stream inflates past the stated plain size")
            pieces.append(out)
    except zlib.error:
        raise _refuse("the compressed stream is not valid gzip") from None
    if inflater.unused_data or position < len(source) or inflater.unconsumed_tail:
        raise _refuse("bytes follow the end of the gzip stream")
    if produced != plain_size:
        raise _refuse("the stream inflates to fewer bytes than the stated plain size")
    plain = b"".join(pieces)
    if "sha256:" + sha256_hex(plain) != plain_digest:
        raise _refuse("the plain bytes do not match the stated plain digest")
    return plain


@dataclass(frozen=True)
class MediaType:
    """One row of the table: a media type, its cap in bytes and its reader of a body."""

    media_type: str
    cap: int
    reader: Callable[[bytes], Any]


def _table() -> Mapping[str, MediaType]:
    rows = (
        # A body is checked against the bound shape by the clique-table codec, which needs
        # that shape; the table's reader hands the bytes on. The cap holds just under 8.4 million
        # cells. A table is held as the array the blob has, eight bytes a cell, and the parameter
        # register lists a table past 4,194,304 cells as blocks, but the digests of a run and its
        # fidelity input still spell every cell, up to 152 bytes a cell at the peak, so the cap also
        # bounds the memory of a run (ADR 0021, second amendment of 2026-12-22).
        MediaType(CLIQUE_TABLE, 64 * MIB, _passthrough),
        MediaType(TEXT_MARKDOWN, 1 * MIB, read_markdown),
        MediaType(RECORD_JSON, 16 * MIB, _passthrough),
        # A compressed body is inflated by its caller through inflate_ndjson, which needs the
        # plain size and digest that caller's own bound record states.
        MediaType(NDJSON_GZIP, 1 * GIB, _passthrough),
        # The engine reads a model by its size and then its digest (read_blob) and hands the
        # bytes to the plugin's worker; nothing in the engine parses them (ADR 0040 section 5).
        MediaType(MODEL_WEIGHTS, 1 * GIB, _for_the_plugin_only),
    )
    return MappingProxyType({row.media_type: row for row in rows})


#: The closed table. Not extensible at run time.
MEDIA_TYPES: Mapping[str, MediaType] = _table()
