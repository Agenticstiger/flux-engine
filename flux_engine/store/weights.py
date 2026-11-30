# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""A conditional weight table as an array of whole numbers, and back (ADR 0040).

A ``levelWeightsGiven`` or ``binWeightsGiven`` table nests one mapping per given column and ends in
the weights of the drawn column: a mapping of level to decimal text, or a list of texts, one per bin.
:func:`flatten` turns a table that is dense and spelled canonically into its axes, a scale and an
``int64`` array holding each text times ``10**scale``; :func:`rebuild` turns those back into the same
nested mapping with the same spellings. A table that is not dense, repeats a key, or holds a text
that is not the canonical spelling of a decimal is not flattened, so nothing is ever stored that
would read back as another table.
"""

from __future__ import annotations

import re
from math import prod
from typing import TYPE_CHECKING, Any, Dict, List, Mapping, Optional, Sequence, Tuple

from flux_engine.core.errors import FluxError
from flux_engine.store.errors import FLX_3803

if TYPE_CHECKING:
    import numpy

__all__ = [
    "MAX_SCALE",
    "WEIGHT_KEYS",
    "decimal_text",
    "flatten",
    "rebuild",
    "shape_of",
]

#: The keys of a column's fidelity declaration that hold a conditional table.
WEIGHT_KEYS: Tuple[str, str] = ("levelWeightsGiven", "binWeightsGiven")

#: The most decimal places a stored table may carry: ``10**18`` is the largest power of ten an
#: ``int64`` holds.
MAX_SCALE = 18

_INT64_MAX = (1 << 63) - 1
_CANONICAL = re.compile(r"\A(0|[1-9][0-9]*)(?:\.([0-9]*[1-9]))?\Z")


def decimal_text(cell: int, scale: int) -> str:
    """*cell* over ``10**scale`` as the canonical decimal text: no trailing zero, no bare point."""
    digits = str(cell).rjust(scale + 1, "0")
    if scale == 0:
        return digits
    whole, fraction = digits[:-scale], digits[-scale:].rstrip("0")
    return f"{whole}.{fraction}" if fraction else whole


def shape_of(table: Any, *, binned: bool) -> Optional[List[List[str]]]:
    """The axes the first path through *table* gives, or ``None`` when it is not a table of this form.

    This is a cheap look (one path), so a caller can leave a small table alone without reading it all.
    """
    axes: List[List[str]] = []
    node = table
    while True:
        if not isinstance(node, dict) or not node:
            return None
        first = next(iter(node.values()))
        if binned:
            axes.append(list(node))
            if isinstance(first, list):
                if not first:
                    return None
                axes.append([str(index) for index in range(len(first))])
                break
            node = first
        elif isinstance(first, str):
            axes.append(list(node))
            break
        else:
            axes.append(list(node))
            node = first
    if len(axes) < 2 or len(axes) > 32:
        return None
    for axis in axes:
        if any(not isinstance(key, str) for key in axis) or len(set(axis)) != len(axis):
            return None
    return axes


def _cell(text: Any, places: int) -> Optional[int]:
    """The integer of *text* at *places* decimal places, or ``None`` if it is not a canonical text."""
    if not isinstance(text, str):
        return None
    found = _CANONICAL.match(text)
    if found is None:
        return None
    fraction = found.group(2) or ""
    if len(fraction) > places:
        return None
    return int(found.group(1) + fraction.ljust(places, "0"))


def _places(text: Any) -> Optional[int]:
    if not isinstance(text, str):
        return None
    found = _CANONICAL.match(text)
    if found is None:
        return None
    return len(found.group(2) or "")


def flatten(
    table: Any, axes: Sequence[Sequence[str]], *, binned: bool
) -> Optional[Tuple[int, "numpy.ndarray[Any, Any]"]]:
    """The scale and the ``int64`` array of *table* over *axes*, or ``None`` when it does not fit.

    Every path of the axes must lead to a weight, in the order of the axes at every node, and every
    weight must be a canonical non-negative decimal text; the scale is the most places any has and
    must be at most :data:`MAX_SCALE`. Nothing is returned that :func:`rebuild` would spell differently.
    """
    parents = [list(axis) for axis in axes[:-1]]
    last = list(axes[-1])
    leaves: List[List[str]] = []

    def visit(node: Any, depth: int) -> bool:
        if not isinstance(node, dict) or list(node) != parents[depth]:
            return False
        for key in parents[depth]:
            child = node[key]
            if depth + 1 < len(parents):
                if not visit(child, depth + 1):
                    return False
            elif binned:
                if not isinstance(child, list) or len(child) != len(last):
                    return False
                leaves.append(child)
            else:
                if not isinstance(child, dict) or list(child) != last:
                    return False
                leaves.append(list(child.values()))
        return True

    if not visit(table, 0):
        return None
    scale = 0
    for row in leaves:
        for text in row:
            places = _places(text)
            if places is None:
                return None
            scale = max(scale, places)
    if scale > MAX_SCALE:
        return None
    rows: List[List[int]] = []
    for row in leaves:
        cells = [_cell(text, scale) for text in row]
        if any(cell is None or cell > _INT64_MAX for cell in cells):
            return None
        rows.append([int(cell) for cell in cells if cell is not None])
    # numpy is imported here, so reading the keys and the stored form of a table loads none.
    import numpy

    shape = tuple(len(axis) for axis in axes)
    return scale, numpy.array(rows, dtype="int64").reshape(shape)


def rebuild(
    axes: Sequence[Sequence[str]], scale: int, array: "numpy.ndarray[Any, Any]", *, binned: bool
) -> Dict[str, Any]:
    """The nested mapping of decimal texts that *array* over *axes* holds, as the inline form spells it."""
    if array.size and int(array.min()) < 0:
        raise FluxError(FLX_3803, "a stored weight is negative")
    names: Dict[int, str] = {}
    last = list(axes[-1])

    def text(cell: int) -> str:
        found = names.get(cell)
        if found is None:
            found = names[cell] = decimal_text(cell, scale)
        return found

    def build(part: Any, depth: int) -> Dict[str, Any]:
        keys = axes[depth]
        if depth == len(axes) - 2:
            if binned:
                return {
                    key: [text(cell) for cell in row] for key, row in zip(keys, part, strict=True)
                }
            return {
                key: dict(zip(last, (text(cell) for cell in row), strict=True))
                for key, row in zip(keys, part, strict=True)
            }
        return {key: build(sub, depth + 1) for key, sub in zip(keys, part, strict=True)}

    return build(array.tolist(), 0)


def cells_of(axes: Sequence[Sequence[Any]]) -> int:
    """How many cells a table over *axes* has."""
    return prod(len(axis) for axis in axes)


def is_stored_form(value: Any) -> bool:
    """Whether *value* is meant as the stored form of a table, as opposed to an inline one.

    An inline table holds a mapping or a list under each of these keys where a stored one holds a
    list, a number and a mapping, so the two are told apart by the types of ``axes`` and ``table``;
    a ``scale`` that is not a whole number is for the reader to refuse.
    """
    return (
        isinstance(value, Mapping)
        and set(value) == {"axes", "scale", "table"}
        and isinstance(value["axes"], list)
        and isinstance(value["table"], Mapping)
    )
