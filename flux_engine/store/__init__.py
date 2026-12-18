# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""A content-addressed artefact store laid out as an OCI image layout (ADR 0040).

A blob too big for a bundle's YAML lives in a store, is cited by a
:class:`Descriptor`, and is read by :func:`read_blob` by its size and then its
digest before any parser sees a byte. The media types the store holds are one
closed table, :data:`MEDIA_TYPES`.
"""

from __future__ import annotations

import importlib
from typing import Any

# Each name resolves on first access (PEP 562), so importing one submodule, such as the seam's
# use of ``store.descriptor``, does not load the reader and writer, which open files and name
# temporary files.
_HOMES = {
    "prune_blobs": "blobs",
    "read_blob": "blobs",
    "read_blob_buffer": "blobs",
    "read_document": "blobs",
    "store_files": "blobs",
    "write_blob": "blobs",
    "decode_clique_table": "clique",
    "encode_clique_table": "clique",
    "Descriptor": "descriptor",
    "parse_descriptor": "descriptor",
    "CLIQUE_TABLE": "media",
    "MEDIA_TYPES": "media",
    "MODEL_WEIGHTS": "media",
    "NDJSON_GZIP": "media",
    "RECORD_JSON": "media",
    "TEXT_MARKDOWN": "media",
    "MediaType": "media",
    "inflate_ndjson": "media",
    "read_markdown": "media",
}


def __getattr__(name: str) -> Any:
    home = _HOMES.get(name)
    if home is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    return getattr(importlib.import_module(f"{__name__}.{home}"), name)


__all__ = [
    "CLIQUE_TABLE",
    "MEDIA_TYPES",
    "MODEL_WEIGHTS",
    "NDJSON_GZIP",
    "RECORD_JSON",
    "TEXT_MARKDOWN",
    "Descriptor",
    "MediaType",
    "decode_clique_table",
    "encode_clique_table",
    "inflate_ndjson",
    "parse_descriptor",
    "prune_blobs",
    "read_blob",
    "read_blob_buffer",
    "read_document",
    "read_markdown",
    "store_files",
    "write_blob",
]
