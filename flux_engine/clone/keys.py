# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The keys of a continued row, and how far a continuation may reach (KERNEL-SPEC-2 section 8.8).

**Keys.** A continued row of a stream is row ``N + p``: ``N`` is the stream's genesis rows and ``p``
the row's place among its continued rows in record order. A continued emit's primary key, the
history's and each events emit's, is one of:

* the *version key*, the natural entity's columns and the start, which holds since the starts of an
  entity strictly increase;
* one STRING or uuid identifier column, whose row ``N + p`` takes the identifier ``permute/2`` gives
  that row over the identifier's own space, a bijection, so no continued key meets a genesis key;
* one INT column with neither a declared range nor bins, laid out from 1 as section 8.1's key grid
  lays it out, so row ``N + p`` takes ``N + p + 1``.

Any other primary key is ``FLX-3403``, naming the emit and the key: a key spread over a declared
range or in bins among them, since its grid has no room for another row.

**Reach.** The least declared range end of the history's validity columns and of each events
emit's ``at`` and ``date`` columns, held in milliseconds whatever their types; a DATE end covers its
whole day. A step or a record, in the unit of its own column's type, is compared to it in
milliseconds (:func:`check_reach`), so a TIMESTAMP end keeps its time of day against a DATE chain.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Iterable, Mapping, Optional, Sequence, Tuple

from flux_engine.clone.refusals import refuse
from flux_engine.generator.relations import IdentifierKey
from flux_engine.seam.contract import CompiledColumn, LogicalKind
from flux_engine.seam.coverage import printable

__all__ = [
    "COUNTER",
    "IDENTIFIER",
    "VERSION",
    "KeyColumn",
    "KeyRule",
    "Reach",
    "ReachColumn",
    "check_reach",
    "continued_key",
    "key_rule",
    "reach_column",
    "reach_of",
]

VERSION = "version"
IDENTIFIER = "identifier"
COUNTER = "counter"

_DAY_MS = 86_400_000
#: The largest value of an INT column, a signed 64-bit integer.
_INT_MAX = (1 << 63) - 1


@dataclass(frozen=True)
class KeyColumn:
    """What the key policy reads of one column of a continued emit.

    ``uuid`` is whether a STRING column is a uuid; ``has_range`` and ``has_bins`` whether the column
    declares a range or bins, the statistics a key is spread over.
    """

    name: str
    kind: LogicalKind
    uuid: bool = False
    has_range: bool = False
    has_bins: bool = False


@dataclass(frozen=True)
class KeyRule:
    """How one stream numbers its continued rows: the rule, the key's columns and ``N``, the genesis rows.

    ``identifier`` is the identifier key's layout, which an :data:`IDENTIFIER` rule holds.
    """

    emit: str
    kind: str
    columns: Tuple[str, ...]
    genesis_rows: int
    identifier: Optional[IdentifierKey] = None

    @property
    def room(self) -> Optional[int]:
        """How many continued rows the key has room for: ``space - N`` for an identifier, ``2**63 - 1 - N``
        for an INT key (its 64-bit ceiling), ``None`` for the version key, which sets no limit."""
        if self.kind == COUNTER:
            return _INT_MAX - self.genesis_rows
        if self.identifier is None:
            return None
        return self.identifier.space - self.genesis_rows


def key_rule(
    emit: str,
    primary_key: Sequence[str],
    columns: Mapping[str, KeyColumn],
    *,
    genesis_rows: int,
    entity: Sequence[str] = (),
    start: Optional[str] = None,
    identifier: Optional[IdentifierKey] = None,
) -> KeyRule:
    """The key rule of *emit*'s stream, or ``FLX-3403`` naming the emit and the key.

    *primary_key* is the stream's primary key and *columns* every column it can name. The history's
    emit gives its natural *entity* columns and its *start* column, so a key of exactly those is the
    version key. A STRING key needs *identifier*, the layout genesis laid it out with, which must be
    a counter-based one (kernel ``0.2.0``'s ``permute/2``); without it, or with a layout of kernel
    ``0.1.0``, the key is refused (``FLX-3403``). *genesis_rows* is ``N``.
    """
    key_text = ", ".join(map(printable, primary_key)) if primary_key else "no primary key"
    if not primary_key:
        raise refuse(emit, key_text, "a continued emit needs a primary key")
    if start is not None and entity and set(primary_key) == {*entity, start}:
        return KeyRule(emit, VERSION, tuple(primary_key), genesis_rows)
    if len(primary_key) != 1:
        raise refuse(
            emit,
            key_text,
            "a primary key of several columns is continued only as the natural entity and the "
            "start; the others cannot be laid out past their rows",
        )
    column = columns[primary_key[0]]
    if column.kind is LogicalKind.STRING:
        if identifier is None:
            raise refuse(
                emit,
                printable(column.name),
                "a STRING key is continued only where genesis laid it out as hex digits or a UUID, "
                "whose space has room for another row; a key that follows an identifier format is "
                "not, because its format's values are dealt over the rows genesis has",
            )
        if not identifier.counter_based:
            raise refuse(
                emit,
                printable(column.name),
                "an identifier laid out by kernel 0.1.0's permute cannot be continued; the "
                "continued rows take permute/2's, so only a counter-based layout is continued",
            )
        return KeyRule(emit, IDENTIFIER, (column.name,), genesis_rows, identifier)
    if column.kind is LogicalKind.INT:
        if column.has_range or column.has_bins:
            raise refuse(
                emit,
                printable(column.name),
                "a key spread over a declared range or in bins has no room for another row; "
                "an INT key is continued only with neither",
            )
        return KeyRule(emit, COUNTER, (column.name,), genesis_rows)
    raise refuse(
        emit,
        printable(column.name),
        f"a key of type {column.kind.value} cannot be continued; it is a STRING or uuid "
        "identifier, an INT with no range or bins, or the natural entity and the start",
    )


def continued_key(
    rule: KeyRule,
    position: int,
    *,
    entity_key: Sequence[Any] = (),
    start: Any = None,
) -> Tuple[Any, ...]:
    """The key of the continued row at *position* ``p`` among its stream's continued rows, in record order.

    An identifier key is ``value_at(N + p)``, an INT key is ``N + p + 1``, and the version key is
    *entity_key* and *start*, which the caller holds. A row past an identifier's room is refused.
    """
    if position < 0:
        raise ValueError("a continued row's place is not negative")
    row = rule.genesis_rows + position
    if rule.kind == IDENTIFIER:
        assert rule.identifier is not None
        if row >= rule.identifier.space:
            raise refuse(
                rule.emit,
                printable(rule.columns[0]),
                f"the identifier holds {rule.identifier.space} values and row {row} is past them",
            )
        return (rule.identifier.value_at(row),)
    if rule.kind == COUNTER:
        if row >= _INT_MAX:
            raise refuse(
                rule.emit,
                printable(rule.columns[0]),
                f"row {row} is past the {_INT_MAX} values an INT key holds",
            )
        return (1 + row,)
    return (*entity_key, start)


# -- the reach ----------------------------------------------------------------------------------


@dataclass(frozen=True)
class ReachColumn:
    """One column that bounds the reach: its emit, name and type, and the high end of its declared range.

    ``high_ms`` is the range's inclusive high end in milliseconds since the epoch, or ``None`` when
    the column declares none.
    """

    emit: str
    column: str
    kind: LogicalKind
    high_ms: Optional[int] = None


def reach_column(emit: str, column: CompiledColumn) -> ReachColumn:
    """The :class:`ReachColumn` of a compiled column: its type and the high end of its contract range."""
    declared = column.declared_range
    return ReachColumn(
        emit, column.name, column.logical_type.kind, None if declared is None else declared[1]
    )


@dataclass(frozen=True)
class Reach:
    """How far a continuation may go: the last instant, in milliseconds since the epoch, and the column that sets it."""

    until: int
    emit: str
    column: str


def reach_of(columns: Iterable[ReachColumn]) -> Optional[Reach]:
    """The least declared range end over *columns*, in milliseconds; ``None`` when none declares one.

    A DATE end covers its day, so it is that day's last millisecond; a TIMESTAMP end is itself.
    """
    found: Optional[Reach] = None
    for held in columns:
        if held.high_ms is None:
            continue
        high = (
            (held.high_ms // _DAY_MS + 1) * _DAY_MS - 1
            if held.kind is LogicalKind.DATE
            else held.high_ms
        )
        if found is None or high < found.until:
            found = Reach(high, held.emit, held.column)
    return found


def check_reach(
    reach: Optional[Reach],
    instant: int,
    *,
    kind: LogicalKind,
    emit: str,
    what: str = "a step",
) -> None:
    """Refuse (``FLX-3403``) *instant* when it is past *reach*; no reach refuses nothing.

    *instant* is in the unit of *kind*, the type of the column it belongs to: a day for DATE, a
    millisecond for TIMESTAMP. It is compared in milliseconds, a day as its midnight, so no unit is
    cut to another's and a record is checked as it is written.
    """
    if kind not in (LogicalKind.DATE, LogicalKind.TIMESTAMP):
        raise ValueError(f"check_reach: an instant is DATE or TIMESTAMP, not {kind.value}")
    milliseconds = instant * _DAY_MS if kind is LogicalKind.DATE else instant
    if reach is not None and milliseconds > reach.until:
        raise refuse(
            emit,
            reach.column,
            f"{what} at {instant} ({kind.value}) is past the reach {reach.until} ms, the declared "
            f"range end of {reach.emit}.{reach.column}",
        )
