# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The hook through which the bundle loader reads a blob of the artefact store (ADR 0040).

The loader is part of the kernel and so imports neither ``os`` nor ``secrets``, which the store's
reader and writer do. The root package registers the store's reader and its table decoder here
(``flux_engine/__init__.py``), and :mod:`flux_engine.seam.stored_tables` calls them. With none
registered a bundle that holds a stored table is refused; a bundle without one never needs a reader.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Callable, Mapping, Optional, Tuple

if TYPE_CHECKING:
    from pathlib import Path

__all__ = ["BlobReader", "TableDecoder", "register_store_reader", "registered"]

#: ``(store_root, descriptor)`` to the bytes of the blob the descriptor cites, checked.
BlobReader = Callable[["Path", Mapping[str, Any]], bytes]

#: ``(data, shape)`` to the whole-number cells of a clique table of that shape, as a NumPy array.
TableDecoder = Callable[[bytes, Tuple[int, ...]], Any]

_READER: Optional[BlobReader] = None
_DECODER: Optional[TableDecoder] = None


def register_store_reader(reader: BlobReader, decoder: TableDecoder) -> None:
    """Make *reader* and *decoder* the ones the loader uses."""
    global _READER, _DECODER
    _READER, _DECODER = reader, decoder


def registered() -> Optional[Tuple[BlobReader, TableDecoder]]:
    """The registered reader and decoder, or ``None`` when either is missing."""
    if _READER is None or _DECODER is None:
        return None
    return _READER, _DECODER
