# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The bounds of a sample, published by ``self_describe()`` and checked before anything is made.

A host reads these instead of hard-coding them. Every bound a request can pass is checked when
a request is read, before a row is allocated, and the refusal states the value and the limit:
``FLX-3414``, except the document's depth and values (``FLX-3410``, from the bounded read) and
a regex's text and match length (``FLX-3413``). The rows, cells, columns and output bounds come from a measured memory budget: a
request at the cells bound, and one at the columns bound, each holds well under 256 MiB of
Python objects while it is made (the measurements are in ``tests/sample/test_budget.py``), and
the JSON it writes, compact or as the indented ``--json`` document, is at most the output bound.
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
    #: Columns of every sampled port, each struct member, element, key and value counted.
    max_columns: int = 10_000
    #: Bytes the sample's rows may take as JSON, at most, estimated from the declarations.
    max_output_bytes: int = 64 * 1024 * 1024
    #: Characters a column name or a port id may have.
    max_name_characters: int = 1024
    #: Levels of a column's type, its scalar counted: ``INT`` is one, ``ARRAY<INT>`` two,
    #: a struct of ints in an array in a map four.
    max_type_depth: int = 16
    #: Levels the contract document may nest.
    max_document_depth: int = 64
    #: Values the contract document may hold, its aliases written out.
    max_document_values: int = 250_000
    #: Bytes of contract text: a quarter of a bundle file's cap, since reading the text is
    #: the one step no deadline interrupts and it takes time in proportion to the bytes.
    max_text_bytes: int = 1024 * 1024
    #: Allowed values one column may list.
    max_allowed_values: int = 1_000
    #: Characters a seed may have.
    max_seed_characters: int = 64
    #: The smallest and largest size of an array or a map.
    collection_min: int = 1
    collection_max: int = 3
    #: The longest text a sample makes from a type alone, whatever length the type allows; a
    #: regex's values are bounded by ``max_pattern_length`` and allowed values are as listed.
    max_text_length: int = 64
    #: Characters a regex may match at its longest, and characters its text may have.
    max_pattern_length: int = 256
    #: Steps a regex may take to make one value: what nested repeats multiply out to.
    max_pattern_steps: int = 1024
    #: Steps every regex value of one request may take together: rows times each port's
    #: regex steps per row, a collection counted at its largest.
    max_pattern_work: int = 16_000_000
    #: The most characters a masking rule's ``keepFirst`` or ``keepLast`` may keep: the bound
    #: FLUID 0.7.6 declares for both.
    max_keep_characters: int = 64
    #: Entries of one policy list of one port (masking rules, column restrictions, row
    #: filters), at most: each is applied to every row, so the list is bounded like the rows.
    max_policy_entries: int = 1_000
    #: Code points of predicate text (a row filter's ``where``, a row-level policy's expression),
    #: each distinct text of a port counted once, summed over the ports sampled: parsed and
    #: checked before any row is made.
    max_predicate_text: int = 200_000
    #: Rows times the code points of the distinct predicate texts one row is judged by, summed
    #: over the ports sampled: what evaluating the row policy costs, bounded like regex work.
    max_predicate_work: int = 10_000_000
    #: The share of a nullable column's values that are null (a fixed fraction).
    null_fraction: Decimal = Decimal("0.1")
    #: Partitions an input stream's illustrative envelope spreads its records over.
    stream_partitions: int = 3
    #: Cells made between two deadline checks: rows of a scalar column, fewer of a wide one.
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
