# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The bounds of a sample, published by ``self_describe()`` and checked before anything is made.

A host reads these instead of hard-coding them. Every bound a request can pass is checked when
a request is read, before a row is allocated, and the refusal (``FLX-3414``) states the value
and the limit. The rows and cells bounds come from a measured memory budget: a request at the
cells bound holds well under 256 MiB of Python objects while it is made (the measurement is in
``tests/sample/test_bounds.py``).
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from decimal import Decimal
from typing import Any, Dict, Tuple

__all__ = ["BOUNDS", "FLUID_VERSIONS", "SampleBounds", "published_bounds"]

#: The FLUID versions whose contracts a sample reads: the versions the engine's schemas cover.
FLUID_VERSIONS: Tuple[str, ...] = ("0.7.3", "0.7.4", "0.7.5", "0.7.6", "0.7.7")


@dataclass(frozen=True)
class SampleBounds:
    """What one sample request may ask for, and the fixed parameters every sample uses."""

    #: Rows per port, at most.
    max_rows: int = 10_000
    #: Rows times the leaf columns of every sampled port, a collection counted at its largest.
    max_cells: int = 1_000_000
    #: Levels a column's type may nest (a struct in an array in a map is three).
    max_type_depth: int = 16
    #: Levels the contract document may nest.
    max_document_depth: int = 64
    #: Values the contract document may hold, its aliases written out.
    max_document_values: int = 1_000_000
    #: Bytes of contract text, the cap a bundle file has.
    max_text_bytes: int = 4 * 1024 * 1024
    #: Characters a seed may have.
    max_seed_characters: int = 64
    #: The smallest and largest size of an array or a map.
    collection_min: int = 1
    collection_max: int = 3
    #: The longest text a sample makes, whatever length a type allows.
    max_text_length: int = 64
    #: Characters a regex may match at its longest.
    max_pattern_length: int = 256
    #: The share of a nullable column's values that are null (a fixed fraction).
    null_fraction: Decimal = Decimal("0.1")
    #: Partitions an input stream's illustrative envelope spreads its records over.
    stream_partitions: int = 3
    #: Rows made between two deadline checks.
    chunk_rows: int = 256


BOUNDS = SampleBounds()


def published_bounds() -> Dict[str, Any]:
    """The bounds as plain JSON values, the shape ``self_describe()["sample"]["bounds"]`` has."""
    out: Dict[str, Any] = {}
    for name, value in asdict(BOUNDS).items():
        head, *rest = name.split("_")
        key = head + "".join(part.capitalize() for part in rest)
        out[key] = str(value) if isinstance(value, Decimal) else value
    return out
