# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""A conditional weight table held as the array it is stored as, read one row at a time (ADR 0021).

A ``levelWeightsGiven`` or ``binWeightsGiven`` table a bundle keeps in its store is an ``int64`` array
over axes (one for each column it is given, then the column itself) and a scale: each cell is the weight
times ``10**scale``. Spelled out as nested mappings of decimal texts it takes about a hundred bytes a
cell, and read into ``Decimal`` values several times that. :class:`DenseTable` keeps the array as it
was read, eight bytes a cell, and the views below hand out a row's texts or values only when a reader
asks for that row:

* :class:`DenseNode` is the nested mapping of texts the inline form holds, one mapping per given column;
* :class:`DenseRows` is the flat mapping the generator reads, keyed by a level, or for several given
  columns by :func:`flux_engine.generator.statistics.joint_level`, whose rows are mappings of
  ``Decimal`` (a list of ``Decimal`` for a binned column).

Every view spells a weight as the nested form spells it, so a reader that takes a row sees what it saw.
This module imports neither NumPy nor the generator: the array is handed in, and the table's name keys
are tested by the caller.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from decimal import Decimal
from itertools import product
from math import prod
from typing import TYPE_CHECKING, Any, Callable, Dict, Iterator, List, Tuple, Union, overload

from flux_engine.store.weights import decimal_text

if TYPE_CHECKING:
    import numpy

__all__ = ["DenseNode", "DenseRows", "DenseTable"]

Convert = Callable[[int], Any]


def _joint(levels: Sequence[str]) -> str:
    """The key of a combination of levels, as ``flux_engine.generator.statistics.joint_level`` writes it."""
    return json.dumps(list(levels), ensure_ascii=False, separators=(",", ":"))


class DenseTable:
    """The axes, the scale and the read-only array of one stored weight table."""

    __slots__ = ("axes", "scale", "array", "binned", "_index", "_texts")

    def __init__(
        self,
        axes: Sequence[Sequence[str]],
        scale: int,
        array: "numpy.ndarray[Any, Any]",
        *,
        binned: bool,
    ) -> None:
        self.axes: Tuple[Tuple[str, ...], ...] = tuple(tuple(axis) for axis in axes)
        self.scale = scale
        self.array = array
        self.binned = binned
        self._index: List[Union[Dict[str, int], None]] = [None] * len(self.axes)
        self._texts: Dict[int, str] = {}

    @property
    def cells(self) -> int:
        """How many cells the table has."""
        return prod(len(axis) for axis in self.axes)

    @property
    def given(self) -> int:
        """How many columns the table is given: every axis but the last."""
        return len(self.axes) - 1

    def position(self, depth: int, name: str) -> int:
        """The index of *name* on the axis at *depth*; ``KeyError`` when it is not one of its names."""
        found = self._index[depth]
        if found is None:
            found = self._index[depth] = {key: place for place, key in enumerate(self.axes[depth])}
        return found[name]

    def text(self, cell: int) -> str:
        """The canonical decimal text of *cell* at this table's scale."""
        found = self._texts.get(cell)
        if found is None:
            if len(self._texts) >= 4096:
                self._texts.clear()
            found = self._texts[cell] = decimal_text(cell, self.scale)
        return found

    def row(self, places: Tuple[int, ...]) -> List[int]:
        """The cells of the row at *places* (one index for each given column), as Python integers."""
        return self.array[places].tolist()

    def nested(self) -> "DenseNode":
        """The nested mapping of decimal texts the inline form of this table holds."""
        return DenseNode(self, 0, ())

    def rows(self) -> "DenseRows":
        """The flat mapping of the generator: a joint key to a row of ``Decimal``."""
        return DenseRows(self)


class _TextRow(Mapping[str, str]):
    """A row of a level table: level to the decimal text of its weight."""

    __slots__ = ("_table", "_places")

    def __init__(self, table: DenseTable, places: Tuple[int, ...]) -> None:
        self._table = table
        self._places = places

    def __getitem__(self, level: str) -> str:
        return self._table.text(
            int(self._table.array[(*self._places, self._table.position(len(self._places), level))])
        )

    def __iter__(self) -> Iterator[str]:
        return iter(self._table.axes[-1])

    def __len__(self) -> int:
        return len(self._table.axes[-1])

    def items(self) -> Any:  # one read of the row, not one for each level
        cells = self._table.row(self._places)
        return list(
            zip(self._table.axes[-1], (self._table.text(cell) for cell in cells), strict=True)
        )

    def values(self) -> Any:
        return [self._table.text(cell) for cell in self._table.row(self._places)]


class _TextBins(Sequence[str]):
    """A row of a binned table: the decimal text of each bin's weight."""

    __slots__ = ("_table", "_places")

    def __init__(self, table: DenseTable, places: Tuple[int, ...]) -> None:
        self._table = table
        self._places = places

    @overload
    def __getitem__(self, index: int) -> str: ...
    @overload
    def __getitem__(self, index: slice) -> List[str]: ...
    def __getitem__(self, index: Union[int, slice]) -> Union[str, List[str]]:
        texts = [self._table.text(cell) for cell in self._table.row(self._places)]
        return texts[index]

    def __len__(self) -> int:
        return len(self._table.axes[-1])

    def __iter__(self) -> Iterator[str]:
        return iter([self._table.text(cell) for cell in self._table.row(self._places)])


class DenseNode(Mapping[str, Any]):
    """One level of the nested mapping of texts: a given column's levels to the next level or a row."""

    __slots__ = ("table", "_depth", "_places")

    def __init__(self, table: DenseTable, depth: int, places: Tuple[int, ...]) -> None:
        self.table = table
        self._depth = depth
        self._places = places

    def __getitem__(self, key: str) -> Any:
        if not isinstance(key, str):
            raise KeyError(key)
        places = (*self._places, self.table.position(self._depth, key))
        if self._depth + 2 < len(self.table.axes):
            return DenseNode(self.table, self._depth + 1, places)
        return _TextBins(self.table, places) if self.table.binned else _TextRow(self.table, places)

    def __iter__(self) -> Iterator[str]:
        return iter(self.table.axes[self._depth])

    def __len__(self) -> int:
        return len(self.table.axes[self._depth])


class _DecimalRow(Mapping[str, Decimal]):
    """A row of a level table as the generator reads it: level to ``Decimal``."""

    __slots__ = ("_table", "_places")

    def __init__(self, table: DenseTable, places: Tuple[int, ...]) -> None:
        self._table = table
        self._places = places

    def _values(self) -> List[Decimal]:
        return [Decimal(self._table.text(cell)) for cell in self._table.row(self._places)]

    def __getitem__(self, level: str) -> Decimal:
        place = self._table.position(len(self._places), level)
        return Decimal(self._table.text(int(self._table.array[(*self._places, place)])))

    def __iter__(self) -> Iterator[str]:
        return iter(self._table.axes[-1])

    def __len__(self) -> int:
        return len(self._table.axes[-1])

    def items(self) -> Any:
        return list(zip(self._table.axes[-1], self._values(), strict=True))

    def values(self) -> Any:
        return self._values()


class DenseRows(Mapping[str, Any]):
    """A table as the generator reads it: each combination of the given columns' levels to its row.

    The key is the level for one given column, or the combination's :func:`joint_level` text for
    several. A row is a mapping of ``Decimal`` for a level table and a tuple of ``Decimal`` for a binned one.
    """

    __slots__ = ("table",)

    def __init__(self, table: DenseTable) -> None:
        self.table = table

    def _places(self, key: str) -> Tuple[int, ...]:
        table = self.table
        if not isinstance(key, str):
            raise KeyError(key)
        if table.given == 1:
            return (table.position(0, key),)
        try:
            levels = json.loads(key)
        except ValueError:
            raise KeyError(key) from None
        if (
            not isinstance(levels, list)
            or len(levels) != table.given
            or any(not isinstance(level, str) for level in levels)
            or _joint(levels) != key
        ):
            raise KeyError(key)
        return tuple(table.position(depth, level) for depth, level in enumerate(levels))

    def __getitem__(self, key: str) -> Any:
        places = self._places(key)
        if self.table.binned:
            return tuple(Decimal(self.table.text(cell)) for cell in self.table.row(places))
        return _DecimalRow(self.table, places)

    def __contains__(self, key: object) -> bool:
        try:
            self._places(key)  # type: ignore[arg-type]
        except KeyError:
            return False
        return True

    def __iter__(self) -> Iterator[str]:
        given = self.table.axes[: self.table.given]
        if len(given) == 1:
            return iter(given[0])
        return (_joint(combination) for combination in product(*given))

    def __len__(self) -> int:
        return prod(len(axis) for axis in self.table.axes[: self.table.given])
