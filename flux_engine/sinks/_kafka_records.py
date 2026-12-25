# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""A stream's rows as Kafka records (ADR 0038 sections 5 to 7 and 11).

:class:`RecordBuilder` turns each rendered row into the record the sink sends: its key
(:func:`encode_key`), its event time in milliseconds (:func:`epoch_ms`), its value (the row, or
Debezium's envelope for a history's events and a snapshot, with a tombstone after each delete)
and the headers that label it synthetic. Everything is a function of the row and the stream's
:class:`~flux_engine.sinks._kafka_shape.StreamShape`, so the same input gives the same bytes at
every pace and every ``--jobs``.

Values stay rendered (text, integers, booleans, null), never converted: the registry
serializers and the JSON writer decide what a value looks like on the wire. A refusal
names a column and a row's position, never a value.

:meth:`RecordBuilder.batch` builds the records of many rows at once, a column at a time, the
way the file sinks render their lines (:func:`flux_engine.seam.emit.frame_rows`): each column's
JSON tokens, keys and event times are worked out once for the batch, through a lookup table
where a column repeats its values, and a record's value is its tokens put into a template
made once for the stream. Its records are the ones :meth:`RecordBuilder.records` builds,
byte for byte; rows it does not take, or would refuse, are built row by row, so a refusal is
always the row builder's own.

Standard library and :mod:`flux_engine` only.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from datetime import date
from functools import lru_cache
from itertools import chain, compress, islice, repeat
from json.encoder import encode_basestring
from operator import itemgetter
from typing import (
    Any,
    Callable,
    Dict,
    Iterable,
    Iterator,
    List,
    Mapping,
    NamedTuple,
    Optional,
    Sequence,
    Tuple,
)

from flux_engine.core.clock import parse_rfc3339_ms
from flux_engine.core.errors import FluxError
from flux_engine.lineage.emitter import holds_credential, job_namespace
from flux_engine.sinks._kafka_shape import Envelope, StreamShape
from flux_engine.sinks.errors import FLX_3513

__all__ = [
    "BATCH_BYTES",
    "BATCH_ROWS",
    "ENVELOPE_SOURCE_FIELDS",
    "KafkaRecord",
    "RecordBatch",
    "RecordBuilder",
    "encode_key",
    "epoch_ms",
    "headers_for",
    "lineage_headers",
    "rows_per_batch",
]

#: The fields of the envelope's ``source`` block that Debezium's connectors share.
ENVELOPE_SOURCE_FIELDS: Tuple[str, ...] = (
    "version",
    "connector",
    "name",
    "ts_ms",
    "snapshot",
    "db",
    "table",
)

_COMPACT = json.JSONEncoder(ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode
_DATE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", re.ASCII)
_EPOCH_ORDINAL = date(1970, 1, 1).toordinal()
_DAY_MS = 86_400_000
_OPS = ("c", "u", "d")
_OP_SET = frozenset(_OPS)
_INSTANT_KINDS = ("DATE", "TIMESTAMP")

#: The most rows the sink hands :meth:`RecordBuilder.batch` at once: lookup tables and
#: templates pay off over a few thousand rows.
BATCH_ROWS = 4096
#: About how much text a batch's rows may hold, so wide rows come in fewer at a time and a
#: batch, with the lists built from it, stays a few tens of megabytes.
BATCH_BYTES = 4 << 20

#: A JSON string's text exactly as the compact encoder writes it (``ensure_ascii=False``).
_TEXT = encode_basestring
_NONE = type(None)
_ROW_HEADER = "flux.row"


class RecordBatch(NamedTuple):
    """The records of consecutive rows, as parallel lists in the order they are sent.

    ``values`` holds each record's value object, or the bytes of its compact JSON when the batch
    was built as text; ``None`` is a tombstone. ``rows`` is the row each record comes from.
    """

    keys: List[bytes]
    values: List[Any]
    timestamps: List[int]
    headers: List[Tuple[Tuple[str, bytes], ...]]
    rows: List[int]


class KafkaRecord(NamedTuple):
    """One record to send: ``value`` is ``None`` for a tombstone.

    A named tuple, not a dataclass: a stream builds one for every record, and a tuple is built
    several times faster. It is as immutable, and equal to another with the same fields.
    """

    key: bytes
    value: Optional[Dict[str, Any]]
    timestamp_ms: int
    headers: Tuple[Tuple[str, bytes], ...]
    row: int
    entity: bytes


@lru_cache(maxsize=65536)
def _instant_ms(kind: str, text: str) -> int:
    """Milliseconds of a rendered DATE or TIMESTAMP, cached by text; ``ValueError`` when invalid."""
    if kind == "DATE":
        if _DATE.fullmatch(text) is None:
            raise ValueError(kind)
        return (date.fromisoformat(text).toordinal() - _EPOCH_ORDINAL) * _DAY_MS
    try:
        return parse_rfc3339_ms(text)
    except FluxError:
        raise ValueError(kind) from None


def epoch_ms(rendered: object, logical_type: str, *, column: str, row: int) -> int:
    """Milliseconds since 1970 (UTC) of a rendered DATE or TIMESTAMP, exactly.

    A DATE is its midnight. ``FLX-3513`` for a null, a value that is not a date or an RFC 3339
    instant, and a column of any other type; a time before 1970 is returned negative. A text's
    milliseconds are remembered, since a stream repeats its dates.
    """
    kind = logical_type.upper()
    if rendered is None:
        raise FluxError(
            FLX_3513, f"column {column!r} is null at row {row}, so the row has no event time"
        )
    if kind not in ("DATE", "TIMESTAMP"):
        raise FluxError(
            FLX_3513,
            f"column {column!r} is a {logical_type}, and an event time must be a DATE or a TIMESTAMP",
        )
    if not isinstance(rendered, str):
        raise FluxError(FLX_3513, f"column {column!r} at row {row} is not a rendered {kind}")
    try:
        return _instant_ms(kind, rendered)
    except ValueError:
        raise FluxError(
            FLX_3513, f"column {column!r} at row {row} is not a rendered {kind}"
        ) from None


def encode_key(
    values: Sequence[object], columns: Sequence[str], key_format: str, *, row: int
) -> bytes:
    """The key bytes of one row: its text (``string``) or its compact JSON object (``json``).

    A JSON key lists the key columns in the order given.
    ``FLX-3513`` for a null value, naming the column and the row.
    """
    for column, value in zip(columns, values, strict=True):
        if value is None:
            raise FluxError(FLX_3513, f"key column {column!r} is null at row {row}")
    if key_format == "json":
        return _COMPACT(dict(zip(columns, values, strict=True))).encode("utf-8")
    if key_format != "string" or len(values) != 1:
        raise FluxError(
            FLX_3513,
            f"a key of {len(values)} columns needs key-format=json; key-format {key_format!r} "
            "writes one column",
        )
    value = values[0]
    if isinstance(value, bool):
        return b"true" if value else b"false"
    if isinstance(value, (int, str)):
        return str(value).encode("utf-8")
    raise FluxError(FLX_3513, f"key column {columns[0]!r} at row {row} has no text form")


def _constant_headers(
    run_id: str, expose_id: str, output_digest: str
) -> Tuple[Tuple[str, bytes], ...]:
    return (
        ("flux.synthetic", b"true"),
        ("flux.run-id", run_id.encode("utf-8")),
        ("flux.expose", expose_id.encode("utf-8")),
        ("flux.output-digest", output_digest.encode("utf-8")),
    )


def lineage_headers(shape: StreamShape) -> Tuple[Tuple[str, bytes], ...]:
    """The headers ``lineage-headers=true`` adds to each of *shape*'s records.

    They name what the run's own OpenLineage event names (ADR 0038's amendment of 2026-12-22): the
    job (``flux://`` and the Simulation's id, and that id) and the expose's dataset, which
    :func:`~flux_engine.lineage.emitter.dataset_for_expose` names without the credentials its
    location may hold. Each value is checked for a credential again here, and one that holds one,
    or is empty, is left out: the check fails closed.
    """
    namespace, name = shape.dataset
    values = (
        ("flux.lineage.job-namespace", job_namespace(shape.simulation_id)),
        ("flux.lineage.job-name", shape.simulation_id),
        ("flux.lineage.dataset-namespace", namespace),
        ("flux.lineage.dataset-name", name),
    )
    kept = []
    for header, value in values:
        if not value or holds_credential(value):
            continue
        try:
            kept.append((header, value.encode("utf-8")))
        except UnicodeEncodeError:  # a lone surrogate has no UTF-8 form: left out, like the rest
            continue
    return tuple(kept)


def rows_per_batch(row: Sequence[object]) -> int:
    """How many rows as wide as *row* make a batch: :data:`BATCH_ROWS`, fewer for wide rows.

    A row's width is its texts' length plus 16 for each value, so a batch of such rows holds
    about :data:`BATCH_BYTES` of text.
    """
    width = 16 * len(row) + sum(len(value) for value in row if type(value) is str)
    return max(1, min(BATCH_ROWS, BATCH_BYTES // max(width, 1)))


def headers_for(
    *, run_id: str, expose_id: str, output_digest: str, row: int
) -> Tuple[Tuple[str, bytes], ...]:
    """The headers every record carries: it is synthetic, and which run, stream and row it is."""
    return (*_constant_headers(run_id, expose_id, output_digest), ("flux.row", str(row).encode()))


def _instant_kind(text: str) -> str:
    return "DATE" if _DATE.fullmatch(text) is not None else "TIMESTAMP"


class _Instant(NamedTuple):
    """Where a row holds an instant: its position, its type and the column's name."""

    position: int
    kind: str
    column: str


Sources = Tuple[Tuple[str, Optional[int]], ...]


class RecordBuilder:
    """Builds the records of one stream: row by row, or a batch of rows a column at a time.

    Everything that depends on the stream and not on the row (where each column sits, which
    column fills each field of the envelope, the headers every record shares) is worked out
    once, here.
    """

    def __init__(
        self,
        shape: StreamShape,
        *,
        run_id: str,
        output_digest: str,
        engine_version: str,
        extra_headers: Tuple[Tuple[str, bytes], ...] = (),
    ) -> None:
        self._shape = shape
        self._columns = shape.columns
        position = {column: index for index, column in enumerate(shape.columns)}
        kind = {
            column: logical.upper()
            for column, logical in zip(shape.columns, shape.types, strict=True)
        }
        self._constant = (
            *_constant_headers(run_id, shape.expose_id, output_digest),
            *extra_headers,
        )
        self._key_positions = tuple(position[column] for column in shape.key_columns)
        self._timestamp: Optional[_Instant] = None
        self._default_ms: Optional[int] = None
        if shape.timestamp_column is not None:
            column = shape.timestamp_column
            self._timestamp = _Instant(position[column], kind[column], column)
        self._envelope_plan: Optional[_EnvelopePlan] = None
        if shape.envelope is not None:
            self._envelope_plan = _EnvelopePlan(
                shape, shape.envelope, position, kind, engine_version
            )
        self._by_column = _ColumnBuilder(self, self._envelope_plan)

    def records(self, row: Sequence[object], index: int, *, last: bool) -> List[KafkaRecord]:
        """The records of *row* (the stream's *index*-th): one, and a tombstone after a delete.

        *last* marks the stream's final row, which a snapshot's ``source.snapshot`` reports.
        """
        shape = self._shape
        positions = self._key_positions
        if len(positions) == 1 and shape.key_format == "string":
            first = row[positions[0]]
            if isinstance(first, str) and type(first) is str:
                key = first.encode("utf-8")
            elif isinstance(first, int) and type(first) is int:
                key = b"%d" % first
            else:
                key = encode_key([first], shape.key_columns, "string", row=index)
        else:
            key = encode_key(
                [row[position] for position in positions],
                shape.key_columns,
                shape.key_format,
                row=index,
            )
        timestamp = self._timestamp_of(row, index)
        headers = (*self._constant, ("flux.row", b"%d" % index))
        plan = self._envelope_plan
        if plan is None:
            value: Dict[str, Any] = dict(zip(self._columns, row, strict=True))
            return [KafkaRecord(key, value, timestamp, headers, index, key)]
        op, body = plan.build(row, index, timestamp, last=last)
        records = [KafkaRecord(key, body, timestamp, headers, index, key)]
        if op == "d":
            records.append(KafkaRecord(key, None, timestamp, headers, index, key))
        return records

    def batch(
        self, rows: Sequence[Sequence[object]], first: int, *, last: int, text: bool = False
    ) -> RecordBatch:
        """The records of *rows*, the stream's rows from its *first*-th on.

        *last* is the index of the stream's final row. With *text* each value is the bytes of its
        compact JSON, as :func:`~flux_engine.sinks._kafka_serdes.plain_json` writes them;
        otherwise it is the value's object, for a registry serializer. The records are the ones
        :meth:`records` builds for each row, in order and byte for byte. Rows the column builder
        does not take (a value of a class it does not write, a row of another length), and rows
        holding anything :meth:`records` refuses, are built by :meth:`records`, so a refusal is
        always its own, naming the row and the column.
        """
        if not rows:
            return RecordBatch([], [], [], [], [])
        try:
            return self._by_column.build(rows, first, last, text)
        except (MemoryError, RecursionError):
            raise
        except Exception:  # noqa: BLE001 - whatever the column builder meets is the row builder's
            return self._by_row(rows, first, last, text)

    def event_times(
        self,
        rows: Iterable[Sequence[Any]],
        skip: int = 0,
        *,
        fits: Optional[Callable[[int, int], bool]] = None,
    ) -> Iterator[Tuple[List[int], Sequence[int]]]:
        """The event times of the stream *rows*, a batch at a time, each with the row it is of.

        *rows* is the stream from its first row. The rows whose records are all among the
        stream's first *skip* records are left out. The times are the ones :meth:`batch` gives
        the rows' records, and a time it would refuse is refused here in the same words, in a
        batch that is not left out by *fits*. Nothing else is built: a row's event time is read,
        and its op while records are left out.

        With *fits*, a batch is left out when *fits* says so of its earliest and latest time,
        which are read off its texts: the engine writes the dates of a column, and its
        timestamps, all in one form, whose order as text is their order in time.
        """
        rows = iter(rows)
        first = 0
        plan = self._envelope_plan
        op = None if plan is None or plan._op is None else plan._op[0]
        while skip > 0:
            row = next(rows, None)
            if row is None:
                return
            records = 2 if op is not None and row[op] == "d" else 1
            if skip < records:
                rows = chain((row,), rows)
                break
            skip -= records
            first += 1
        at = self._timestamp
        if at is None:
            # Every row has the one time the stream's shape gives them.
            if next(rows, None) is not None:
                yield [self._default_timestamp(first)], (first,)
            return
        cells = map(itemgetter(at.position), rows)
        while texts := list(islice(cells, BATCH_ROWS)):
            bounds = None if fits is None else _bounds(texts, at.kind)
            if fits is not None and bounds is not None and fits(*bounds):
                first += len(texts)
                continue
            try:
                stamps = _Times((texts,)).ms(at._replace(position=0))
            except (TypeError, ValueError):
                stamps = [
                    epoch_ms(text, at.kind, column=at.column, row=first + offset)
                    for offset, text in enumerate(texts)
                ]
            yield stamps, range(first, first + len(texts))
            first += len(texts)

    def _by_row(
        self, rows: Sequence[Sequence[object]], first: int, last: int, text: bool
    ) -> RecordBatch:
        batch = RecordBatch([], [], [], [], [])
        for offset, row in enumerate(rows):
            index = first + offset
            for record in self.records(row, index, last=index == last):
                body = record.value
                batch.keys.append(record.key)
                batch.values.append(
                    _COMPACT(body).encode("utf-8") if text and body is not None else body
                )
                batch.timestamps.append(record.timestamp_ms)
                batch.headers.append(record.headers)
                batch.rows.append(index)
        return batch

    def _timestamp_of(self, row: Sequence[object], index: int) -> int:
        at = self._timestamp
        if at is not None:
            found = row[at.position]
            if type(found) is str and at.kind in _INSTANT_KINDS:
                try:
                    return _instant_ms(at.kind, found)
                except ValueError:
                    pass  # the call below says what is wrong, naming the column and the row
            return epoch_ms(found, at.kind, column=at.column, row=index)
        return self._default_timestamp(index)

    def _default_timestamp(self, index: int) -> int:
        if self._default_ms is None:
            shape = self._shape
            default = shape.timestamp_default
            if default is None:
                raise FluxError(
                    FLX_3513,
                    f"expose {shape.expose_id!r} has no column or default for its event time",
                )
            self._default_ms = epoch_ms(default, _instant_kind(default), column="until", row=index)
        return self._default_ms


class _EnvelopePlan:
    """Debezium's envelope for one stream: which column fills each field, worked out once."""

    def __init__(
        self,
        shape: StreamShape,
        envelope: Envelope,
        position: Mapping[str, int],
        kind: Mapping[str, str],
        engine_version: str,
    ) -> None:
        names = tuple(name for name, _ in envelope.fields)
        copied, after, before = dict(envelope.copied), dict(envelope.after), dict(envelope.before)
        keys = {name: copied[name] for name in envelope.key_fields if name in copied}

        def sources(*maps: Mapping[str, str]) -> Sources:
            found = []
            for name in names:
                column = next((m[name] for m in maps if m.get(name) is not None), None)
                found.append((name, None if column is None else position[column]))
            return tuple(found)

        self._after = sources(after, copied)
        self._before_update = sources(before, keys)
        self._before_delete = sources(before, copied)
        self._op: Optional[Tuple[int, str]] = None
        self._date: Optional[_Instant] = None
        self._at: Optional[_Instant] = None
        if envelope.op_column is not None:
            self._op = (position[envelope.op_column], envelope.op_column)
            date_column = envelope.date_column or ""
            self._date = _Instant(position[date_column], kind[date_column], date_column)
            if envelope.at_column is not None:
                at = envelope.at_column
                self._at = _Instant(position[at], kind[at], at)
        self._snapshot = envelope.op_column is None
        self._extra = tuple((column, position[column]) for column, _ in envelope.extra)
        self._constant = {
            "version": engine_version,
            "connector": "flux",
            "name": shape.simulation_id,
        }
        self._db, self._table = shape.product_ref, envelope.table

    def build(
        self, row: Sequence[object], index: int, timestamp: int, *, last: bool
    ) -> Tuple[str, Dict[str, Any]]:
        """The op of *row* and its envelope: ``before``, ``after``, ``source``, ``op``, ``ts_ms``."""
        if self._op is None:
            op = "r"
        else:
            found = row[self._op[0]]
            if not isinstance(found, str) or found not in _OPS:
                raise FluxError(
                    FLX_3513,
                    f"column {self._op[1]!r} at row {index} is not one of c, u or d, so the "
                    "change it records is not known",
                )
            op = found
        after: Optional[Dict[str, Any]] = None
        before: Optional[Dict[str, Any]] = None
        if op != "d":
            after = {name: None if at is None else row[at] for name, at in self._after}
        if op == "u":
            before = {name: None if at is None else row[at] for name, at in self._before_update}
        elif op == "d":
            before = {name: None if at is None else row[at] for name, at in self._before_delete}
        date_at, at_at = self._date, self._at
        if date_at is None:
            happened = source_ms = timestamp
        else:
            happened = epoch_ms(
                row[date_at.position], date_at.kind, column=date_at.column, row=index
            )
            source_ms = (
                happened
                if at_at is None
                else epoch_ms(row[at_at.position], at_at.kind, column=at_at.column, row=index)
            )
        source: Dict[str, Any] = {
            **self._constant,
            "ts_ms": source_ms,
            "snapshot": ("last" if last else "true") if self._snapshot else "false",
            "db": self._db,
            "table": self._table,
        }
        for column, at in self._extra:
            source[column] = row[at]
        return op, {
            "before": before,
            "after": after,
            "source": source,
            "op": op,
            "ts_ms": happened,
        }


# -- a batch, a column at a time --------------------------------------------------------------

#: The slots of a value's template that are not a column: the envelope's two times, and
#: ``source.snapshot`` of a snapshot stream. A column's slot is its position, from 0.
_SOURCE_MS = -1
_HAPPENED_MS = -2
_SNAPSHOT = -3


class _Template(NamedTuple):
    """The JSON text of a record with ``%s`` where each slot's token goes, and the slots in order."""

    text: str
    slots: Tuple[int, ...]

    def fill(self, tokens: Mapping[int, Sequence[str]]) -> List[str]:
        """The text of each row, from each slot's tokens (one per row)."""
        return list(
            map(self.text.__mod__, zip(*[tokens[slot] for slot in self.slots], strict=True))
        )


@dataclass
class _Writer:
    """Writes a template: constant JSON text, and slots."""

    parts: List[str] = field(default_factory=list)
    slots: List[int] = field(default_factory=list)

    def constant(self, text: str) -> None:
        self.parts.append(text.replace("%", "%%"))

    def slot(self, slot: int) -> None:
        self.parts.append("%s")
        self.slots.append(slot)

    def fields(self, sources: Sequence[Tuple[str, Optional[int]]]) -> None:
        """A JSON object: each field's name, and the slot that fills it or ``null``."""
        self.constant("{")
        for number, (name, at) in enumerate(sources):
            self.constant(("," if number else "") + _TEXT(name) + ":")
            if at is None:
                self.constant("null")
            else:
                self.slot(at)
        self.constant("}")

    def done(self) -> _Template:
        return _Template("".join(self.parts), tuple(self.slots))


def _object_template(names: Sequence[str], positions: Sequence[int]) -> Optional[_Template]:
    """The template of a JSON object of *names* filled from the columns at *positions*.

    ``None`` when there is no name, or a name repeats: the row builder writes those, as a dict
    would.
    """
    if not names or len(set(names)) != len(names):
        return None
    writer = _Writer()
    writer.fields(list(zip(names, positions, strict=True)))
    return writer.done()


def _tokens(values: Sequence[Any], *, nullable: bool = True) -> List[str]:
    """Each rendered value as the compact JSON encoder writes it: text, integer, boolean, null.

    ``ValueError`` for a value of any other class (a subclass included), or a null where
    *nullable* is off: the row builder decides what those become.
    """
    classes = set(map(type, values))
    if classes == {str}:
        return list(map(_TEXT, values))
    if classes == {int}:
        return list(map(str, values))
    if not classes <= {str, int, bool, _NONE} or (not nullable and _NONE in classes):
        raise ValueError("a value of another class is the row builder's")
    if classes == {str, _NONE}:
        table = {value: _TEXT(value) for value in set(values) if value is not None}
        table[None] = "null"
        return list(map(table.__getitem__, values))
    return [_token(value) for value in values]


def _key_text(value: Any) -> bytes:
    """A key's text as :func:`encode_key` writes it, for a text, an integer or a boolean."""
    if value is True:
        return b"true"
    if value is False:
        return b"false"
    if type(value) is int:
        return b"%d" % value
    return str(value).encode("utf-8")


def _token(value: Any) -> str:
    if value is None:
        return "null"
    if value is True:
        return "true"
    if value is False:
        return "false"
    if type(value) is int:
        return str(value)
    return _TEXT(value)


def _bounds(texts: Sequence[Any], kind: str) -> Optional[Tuple[int, int]]:
    """The earliest and the latest instant of *texts*, or ``None`` when they are not all texts of
    one length, so their order as text may not be their order in time."""
    if (
        kind not in _INSTANT_KINDS
        or set(map(type, texts)) != {str}
        or len(set(map(len, texts))) > 1
    ):
        return None
    try:
        return _instant_ms(kind, min(texts)), _instant_ms(kind, max(texts))
    except ValueError:
        return None


class _Times:
    """The instants of a batch's DATE and TIMESTAMP columns, each column worked out once.

    A column's distinct texts are read once into a table, which gives each row its milliseconds
    and the JSON token of them. ``ValueError`` for a column holding anything :func:`epoch_ms`
    refuses, which then says what is wrong.
    """

    def __init__(self, columns: Sequence[Sequence[Any]]) -> None:
        self._columns = columns
        self._tables: Dict[int, Dict[str, int]] = {}
        self._made: Dict[Tuple[int, bool], List[Any]] = {}

    def ms(self, at: _Instant) -> List[int]:
        """Each row's milliseconds in the column *at*."""
        return self._column(at, spelled=False)

    def tokens(self, at: _Instant) -> List[str]:
        """Each row's milliseconds in the column *at*, as JSON text."""
        return self._column(at, spelled=True)

    def _column(self, at: _Instant, *, spelled: bool) -> List[Any]:
        found = self._made.get((at.position, spelled))
        if found is None:
            table: Mapping[str, Any] = self._table(at)
            if spelled:
                table = {text: str(ms) for text, ms in table.items()}
            found = list(map(table.__getitem__, self._columns[at.position]))
            self._made[(at.position, spelled)] = found
        return found

    def _table(self, at: _Instant) -> Dict[str, int]:
        table = self._tables.get(at.position)
        if table is None:
            distinct = set(self._columns[at.position])
            if at.kind not in _INSTANT_KINDS or set(map(type, distinct)) != {str}:
                raise ValueError("an event time the row builder decides")
            table = {text: _instant_ms(at.kind, text) for text in distinct}
            self._tables[at.position] = table
        return table


class _View(NamedTuple):
    """A batch's rows as columns, and where the batch sits in its stream."""

    columns: List[Tuple[Any, ...]]
    times: _Times
    first: int
    last: int
    size: int


class _ColumnBuilder:
    """Builds a batch of one stream's records a column at a time, for :meth:`RecordBuilder.batch`.

    Its records are the row builder's, byte for byte. It raises (``ValueError`` or whatever a value
    meets) for anything it does not take, and the row builder then builds the batch.
    """

    def __init__(self, rows: RecordBuilder, envelope: Optional[_EnvelopePlan]) -> None:
        shape = rows._shape
        self._shape = shape
        self._rows = rows
        self._envelope = envelope
        self._texts = None if envelope is None else _EnvelopeTexts(envelope)
        self._row_template = _object_template(shape.columns, range(len(shape.columns)))
        self._key_template = _object_template(shape.key_columns, rows._key_positions)

    def build(
        self, rows: Sequence[Sequence[object]], first: int, last: int, text: bool
    ) -> RecordBatch:
        if text and self._envelope is None and self._row_template is None:
            raise ValueError("a stream with repeated column names is the row builder's")
        count = len(rows)
        columns = list(zip(*rows, strict=True))
        if len(columns) != len(self._shape.columns):
            raise ValueError("a row of another length is the row builder's")
        keys = self._keys_of(columns)
        view = _View(columns, _Times(columns), first, last, count)
        stamps = self._stamps(view, spelled=False)
        numbers = list(range(first, first + count))
        headers = list(
            map(
                self._rows._constant.__add__,
                zip(zip(repeat(_ROW_HEADER), map(b"%d".__mod__, numbers))),
            )
        )
        ops, values = self._values_of(rows, view, stamps, text)
        batch = RecordBatch(keys, values, stamps, headers, numbers)
        if "d" not in ops:
            return batch
        return _with_tombstones(batch, list(compress(range(count), map("d".__eq__, ops))))

    def _keys_of(self, columns: Sequence[Sequence[Any]]) -> List[bytes]:
        shape = self._shape
        positions = self._rows._key_positions
        if shape.key_format == "string" and len(positions) == 1:
            values = columns[positions[0]]
            classes = set(map(type, values))
            if classes == {str}:
                return list(map(str.encode, values))
            if classes == {int}:
                return list(map(b"%d".__mod__, values))
            if not classes <= {str, int, bool}:
                raise ValueError("a null key, or a key of another class, is the row builder's")
            return [_key_text(value) for value in values]
        template = self._key_template
        if shape.key_format != "json" or template is None:
            raise ValueError("this key is the row builder's")
        tokens = {at: _tokens(columns[at], nullable=False) for at in positions}
        return _encoded(template.fill(tokens))

    def _stamps(self, view: _View, *, spelled: bool) -> List[Any]:
        """Each row's event time: milliseconds, or with *spelled* their JSON text."""
        at = self._rows._timestamp
        if at is None:
            default = self._rows._default_timestamp(view.first)
            return [str(default) if spelled else default] * view.size
        return view.times.tokens(at) if spelled else view.times.ms(at)

    def _values_of(
        self, rows: Sequence[Sequence[object]], view: _View, stamps: List[int], text: bool
    ) -> Tuple[Sequence[str], List[Any]]:
        """The op of each row (none for a stream of rows) and each record's value."""
        envelope = self._envelope
        if envelope is None:
            if not text:
                names = self._shape.columns
                return (), [dict(zip(names, row, strict=True)) for row in rows]
            template = self._row_template
            if template is None:
                raise ValueError("a stream with repeated column names is the row builder's")
            tokens = {at: _tokens(values) for at, values in enumerate(view.columns)}
            return (), _encoded(template.fill(tokens))
        if not text:
            built = [
                envelope.build(
                    row, view.first + offset, stamp, last=view.first + offset == view.last
                )
                for offset, (row, stamp) in enumerate(zip(rows, stamps, strict=True))
            ]
            return [op for op, _ in built], [body for _, body in built]
        assert self._texts is not None
        ops, texts = self._texts.texts(view, lambda: self._stamps(view, spelled=True))
        return ops, _encoded(texts)


class _EnvelopeTexts:
    """The compact JSON text of a batch's envelopes, from one template per op.

    A template is the text :meth:`_EnvelopePlan.build`'s envelope encodes to, with a slot for
    each value that changes from row to row.
    """

    def __init__(self, plan: _EnvelopePlan) -> None:
        self._plan = plan
        # A dict keeps one field for a repeated name, which a template cannot: such an envelope is
        # the row builder's.
        self._distinct = len({name for name, _ in plan._after}) == len(plan._after)
        self._templates = {op: self._template(op) for op in (("r",) if plan._snapshot else _OPS)}

    def _template(self, op: str) -> _Template:
        plan = self._plan
        writer = _Writer()
        writer.constant('{"before":')
        if op == "u":
            writer.fields(plan._before_update)
        elif op == "d":
            writer.fields(plan._before_delete)
        else:
            writer.constant("null")
        writer.constant(',"after":')
        if op == "d":
            writer.constant("null")
        else:
            writer.fields(plan._after)
        # The source block in the order build() fills it: an extra column named like one of its
        # fields takes that field's place, as it does in a dict.
        source: Dict[str, Tuple[Optional[str], int]] = {
            name: (_COMPACT(value), 0) for name, value in plan._constant.items()
        }
        source["ts_ms"] = (None, _SOURCE_MS)
        source["snapshot"] = (None, _SNAPSHOT) if plan._snapshot else (_COMPACT("false"), 0)
        source["db"] = (_COMPACT(plan._db), 0)
        source["table"] = (_COMPACT(plan._table), 0)
        for column, at in plan._extra:
            source[column] = (None, at)
        writer.constant(',"source":{')
        for number, (name, (constant, slot)) in enumerate(source.items()):
            writer.constant(("," if number else "") + _TEXT(name) + ":")
            if constant is None:
                writer.slot(slot)
            else:
                writer.constant(constant)
        writer.constant('},"op":' + _TEXT(op) + ',"ts_ms":')
        writer.slot(_HAPPENED_MS)
        writer.constant("}")
        return writer.done()

    def texts(
        self, view: _View, stamp_tokens: Callable[[], List[str]]
    ) -> Tuple[List[str], List[str]]:
        """The op of each row and the text of its envelope.

        *stamp_tokens* gives the rows' event times as JSON text, the envelope's times when the
        stream has no date column. ``ValueError`` for anything :meth:`_EnvelopePlan.build`
        decides on its own terms: an op that is not ``c``, ``u`` or ``d``, a time that is not a
        rendered date or timestamp, a value of another class.
        """
        if not self._distinct:
            raise ValueError("an envelope with repeated field names is the row builder's")
        ops = self._ops_of(view)
        tokens = self._time_tokens(view, stamp_tokens)
        present = set(ops)
        for op in present:
            for slot in self._templates[op].slots:
                if slot >= 0 and slot not in tokens:
                    tokens[slot] = _tokens(view.columns[slot])
        if len(present) == 1:
            return ops, self._templates[ops[0]].fill(tokens)
        # Each op's rows are filled from its own template, then put back in the rows' order.
        texts = [""] * view.size
        for op in present:
            where = list(compress(range(view.size), map(op.__eq__, ops)))
            template = self._templates[op]
            pick = _picker(where)
            picked = {slot: pick(tokens[slot]) for slot in template.slots}
            for at, text in zip(where, template.fill(picked), strict=True):
                texts[at] = text
        return ops, texts

    def _ops_of(self, view: _View) -> List[str]:
        op = self._plan._op
        if op is None:
            return ["r"] * view.size
        ops = list(view.columns[op[0]])
        if not set(ops) <= _OP_SET:
            raise ValueError("an op the row builder decides")
        return ops

    def _time_tokens(
        self, view: _View, stamp_tokens: Callable[[], List[str]]
    ) -> Dict[int, List[str]]:
        plan = self._plan
        if plan._date is None:
            happened = source = stamp_tokens()
        else:
            happened = view.times.tokens(plan._date)
            source = happened if plan._at is None else view.times.tokens(plan._at)
        tokens = {_HAPPENED_MS: happened, _SOURCE_MS: source}
        if plan._snapshot:
            snapshot = ['"true"'] * view.size
            if view.first <= view.last < view.first + view.size:
                snapshot[view.last - view.first] = '"last"'
            tokens[_SNAPSHOT] = snapshot
        return tokens


def _picker(where: Sequence[int]) -> Callable[[Sequence[str]], Sequence[str]]:
    """What takes the items at *where*, in order, from a sequence, in one call."""
    if len(where) == 1:
        at = where[0]
        return lambda items: (items[at],)
    return itemgetter(*where)


def _encoded(texts: Sequence[str]) -> List[bytes]:
    return list(map(str.encode, texts))


def _with_tombstones(batch: RecordBatch, deletes: Sequence[int]) -> RecordBatch:
    """*batch* with a tombstone after the record at each of *deletes*: its key, time and row."""
    picks: List[int] = []
    start = 0
    for at in deletes:
        picks.extend(range(start, at + 1))
        picks.append(at)
        start = at + 1
    picks.extend(range(start, len(batch.keys)))
    values = list(map(batch.values.__getitem__, picks))
    for number, at in enumerate(deletes):
        values[at + number + 1] = None
    return RecordBatch(
        list(map(batch.keys.__getitem__, picks)),
        values,
        list(map(batch.timestamps.__getitem__, picks)),
        list(map(batch.headers.__getitem__, picks)),
        list(map(batch.rows.__getitem__, picks)),
    )
