# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The clique-table codec: an ``int64`` array as a NumPy ``.npy`` blob, read without parsing its header.

``numpy.load`` evaluates the header it finds in the file. This reader does not:
it renders the header NumPy's own writer produces for ``<i8``, C order and the
shape the bound document states, requires the blob to start with exactly those
bytes and to be exactly as long as header plus cells, and maps the rest. A
blob this module writes is read by ``numpy.load(path, allow_pickle=False)``.
"""

from __future__ import annotations

import io
from typing import Any, Sequence, Tuple

import numpy
from numpy.lib import format as npy_format

from flux_engine.core.errors import FluxError
from flux_engine.store.errors import FLX_3803

__all__ = ["MAX_AXES", "clique_table_size", "decode_clique_table", "encode_clique_table"]

#: Axes a table may have: a clique joins few columns, and the header stays far inside its limit.
MAX_AXES = 32
_VERSION = (1, 0)
_DTYPE = numpy.dtype("<i8")


def _refuse(check: str) -> FluxError:
    return FluxError(FLX_3803, check)


def encode_clique_table(values: Any) -> bytes:
    """The ``.npy`` (version 1.0) bytes of an ``int64`` array, in C order."""
    if not isinstance(values, numpy.ndarray) or values.dtype != numpy.dtype("int64"):
        raise _refuse("a clique table is an int64 array")
    if values.ndim < 1 or values.ndim > MAX_AXES or values.size == 0:
        raise _refuse("a clique table has between 1 and 32 axes and at least one cell")
    buffer = io.BytesIO()
    npy_format.write_array(
        buffer, numpy.ascontiguousarray(values, dtype=_DTYPE), version=_VERSION, allow_pickle=False
    )
    return buffer.getvalue()


def _shape(shape: Sequence[int]) -> Tuple[int, ...]:
    try:
        axes = tuple(shape)
    except TypeError:
        raise _refuse("the shape is not a sequence") from None
    if not 1 <= len(axes) <= MAX_AXES:
        raise _refuse("the shape has no axis or too many")
    for axis in axes:
        if isinstance(axis, bool) or not isinstance(axis, int) or axis < 1:
            raise _refuse("an axis of the shape is not a positive whole number")
    return axes


def _header(axes: Tuple[int, ...]) -> bytes:
    buffer = io.BytesIO()
    try:
        npy_format.write_array_header_1_0(
            buffer,
            {"descr": npy_format.dtype_to_descr(_DTYPE), "fortran_order": False, "shape": axes},
        )
    except ValueError:
        raise _refuse("the shape cannot be written in a version 1.0 header") from None
    return buffer.getvalue()


def clique_table_size(shape: Sequence[int]) -> int:
    """The length in bytes of the blob that holds a table of *shape*: its header and eight bytes a cell."""
    axes = _shape(shape)
    cells = 1
    for axis in axes:
        cells *= axis
    return len(_header(axes)) + 8 * cells


def decode_clique_table(data: bytes, shape: Sequence[int]) -> "numpy.ndarray[Any, Any]":
    """The read-only ``int64`` array of *shape* that *data* holds, or ``FLX-3803``.

    The bytes must be exactly the header NumPy writes for that shape followed by
    eight bytes a cell. Nothing in them is evaluated.
    """
    if not isinstance(data, (bytes, bytearray, memoryview)):
        raise _refuse("the body is not bytes")
    axes = _shape(shape)
    header = _header(axes)
    cells = 1
    for axis in axes:
        cells *= axis
    if len(data) != len(header) + 8 * cells:
        raise _refuse("the body is not as long as the bound shape states")
    if bytes(data[: len(header)]) != header:
        raise _refuse("the body does not start with the header the bound shape states")
    array = numpy.frombuffer(memoryview(data).toreadonly(), dtype=_DTYPE, offset=len(header))
    return array.reshape(axes)
