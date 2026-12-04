# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""Make one sample: check the options, read the contract, make every port's rows in chunks.

The order is fixed, and no row is made before the last check: the options, the contract text
and its read (with its columns bound), the ports, the port asked for, the protected view's
policy for each port sampled (when that view is asked for), the cells bound, every column's own
constraints against the rows asked for, then the bytes the rows can take. Only then are rows
made: a port's columns one at a time, each a chunk of rows at a time, with the deadline checked
between chunks. A column's streams are let go once it is made, so the memory a sample holds
grows with its values, not with its columns. The protected view is applied to the finished rows
and draws nothing from the seed tree's streams, so the same seed gives the same base rows in
both views.
"""

from __future__ import annotations

import dataclasses
import re
import time
import zlib
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple, Union

from flux_engine.core.canonical import canonical_bytes, sha256_hex
from flux_engine.core.errors import FluxError
from flux_engine.core.seedtree import derive_root
from flux_engine.sample.bounds import BOUNDS
from flux_engine.sample.errors import (
    FLX_3411,
    FLX_3413,
    FLX_3414,
    FLX_3417,
    FLX_3418,
    FLX_3419,
    FLX_3420,
)
from flux_engine.sample.model import (
    Contract,
    Field,
    Port,
    contract_bytes,
    read_contract,
    safe_text,
)
from flux_engine.sample.protect import (
    AS_PRODUCED,
    NOTE,
    PROTECTED,
    PortView,
    StandIns,
    plan_ports,
    require_view,
)
from flux_engine.sample.values import (
    Draws,
    Maker,
    Streams,
    cells_of,
    key_member,
    line_bytes,
    maker_for,
    object_bytes,
    pattern_steps_of,
)

__all__ = ["SAMPLE_MODE_VERSION", "SCOPE", "sample_contract"]

#: The version of what a sample makes: every change that moves a sample's bytes bumps it.
SAMPLE_MODE_VERSION = "1"

#: What a sample is, stated in every result.
SCOPE = (
    "Shape only: rows with the contract's columns, types, nesting and constraints, made from "
    "the contract text and a seed. Not realistic data, not evidence about the real world, and "
    "not a privacy tool. For realistic, governed data use profile, init, plan, run and verify."
)

_DOMAIN = f"flux-sample/{SAMPLE_MODE_VERSION}".encode("ascii")
#: Characters of a refusal's detail, at most: the column, the bound and the start of what it quotes.
_MOST_MESSAGE = 2_000
#: Bytes of a stream record's envelope around its key, value and headers in the indented
#: ``--json`` document, at most: six member lines 12 spaces in, the offsets and the timestamp.
_ENVELOPE_BYTES = 256
_HEADER_BYTES = len('\n              "header-0": "0123456789abcdef",')
_SEED = re.compile(r"[\x21-\x7e]+")
_DAY_MS = 86_400_000
_EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)
_FIRST_MS = (datetime(1, 1, 1, tzinfo=timezone.utc) - _EPOCH) // timedelta(milliseconds=1)


def _require_rows(rows: Any) -> int:
    if isinstance(rows, bool) or not isinstance(rows, int):
        raise FluxError(FLX_3419, "rows must be a whole number")
    # A count is shown only while it is short: a host may pass any integer.
    shown = str(rows) if abs(rows) < 10**18 else "a count of more than 18 digits"
    if rows < 1:
        raise FluxError(FLX_3419, f"rows must be at least 1, not {shown}")
    if rows > BOUNDS.max_rows:
        raise FluxError(
            FLX_3414, f"{shown} rows per port, above the {BOUNDS.max_rows} a sample makes"
        )
    return rows


def _require_seed(seed: Any) -> str:
    if not isinstance(seed, str) or not seed:
        raise FluxError(FLX_3419, "seed must be text of printable ASCII characters")
    if len(seed) > BOUNDS.max_seed_characters:
        raise FluxError(
            FLX_3414,
            f"the seed has {len(seed)} characters, above the {BOUNDS.max_seed_characters} a seed may have",
        )
    if _SEED.fullmatch(seed) is None:
        raise FluxError(FLX_3419, "seed must be text of printable ASCII characters, with no space")
    return seed


def _require_as_of(as_of: Any, today: Callable[[], date]) -> date:
    if as_of is None:
        return today()
    if isinstance(as_of, datetime):
        raise FluxError(FLX_3419, "as-of is a date, not a date and time")
    if isinstance(as_of, date):
        return as_of
    if isinstance(as_of, str) and re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", as_of):
        try:
            return date.fromisoformat(as_of)
        except ValueError:
            pass
    raise FluxError(FLX_3419, "as-of must be an ISO date such as 2026-01-31")


def _require_deadline(deadline: Any) -> Optional[Decimal]:
    if deadline is None:
        return None
    if isinstance(deadline, bool) or not isinstance(deadline, (int, float, Decimal)):
        raise FluxError(FLX_3419, "the deadline is a number of seconds")
    value = Decimal(str(deadline)) if isinstance(deadline, float) else Decimal(deadline)
    if not value.is_finite() or value <= 0:
        raise FluxError(FLX_3419, "the deadline is a number of seconds above zero")
    return value


def _utc_today() -> date:
    return datetime.now(timezone.utc).date()


def _seed_integer(seed: str) -> int:
    """The seed tree's int64 seed for a text seed: the first eight bytes of its digest."""
    digest = sha256_hex(_DOMAIN + b"\x00" + seed.encode("ascii"))
    return int.from_bytes(bytes.fromhex(digest[:16]), "big", signed=True)


def _select(contract: Contract, port: Optional[str]) -> Tuple[Port, ...]:
    if not contract.ports:
        raise FluxError(
            FLX_3418, "the contract has no output port with a schema and no input stream"
        )
    if port is None:
        return contract.ports
    chosen = tuple(p for p in contract.ports if p.id == port)
    if not chosen:
        known = ", ".join(p.id for p in contract.ports)
        shown = port if len(port) <= 80 else port[:80] + "..."
        raise FluxError(FLX_3411, f"no port {shown!r}; the contract's ports are: {known}")
    return chosen


def _cells(ports: Sequence[Port], rows: int) -> int:
    total = 0
    for port in ports:
        per_row = sum(cells_of(c) for c in port.columns + port.key_columns)
        if port.kind == "input-stream":
            per_row += 4 + (BOUNDS.collection_max if port.headers else 0)
        total += rows * per_row
    return total


def _keyed(port: Port, streams: Streams, rows: int) -> Tuple[Field, ...]:
    """The port's columns, one member of each composite key made unique and every member
    made non-null; ``FLX-3413`` names a key none of whose columns holds *rows* values."""
    columns = list(port.columns)
    for key in port.composite_keys:
        chosen = key_member(columns, key, streams, rows)
        if chosen is None:
            raise FluxError(
                FLX_3413,
                f"{port.id}: key ({', '.join(key)}) has no column that holds {rows} different "
                "values, so no sample of that many rows keeps it unique",
            )
        columns = [
            (
                dataclasses.replace(c, unique=c is chosen or c.unique, nullable=False)
                if c.name in key
                else c
            )
            for c in columns
        ]
    return tuple(columns)


class _PortMaker:
    """The makers of one port's columns, its key columns and its headers."""

    def __init__(self, port: Port, root: Any, rows: int, as_of_day: int) -> None:
        prefix = ("sample", port.kind, port.id)
        values = Streams(root, prefix + ("value",), as_of_day)
        if port.composite_keys:
            port = dataclasses.replace(port, columns=_keyed(port, values, rows))
        self.port = port
        self.columns: List[Tuple[Field, Maker]] = [
            (c, maker_for(c, values, rows)) for c in port.columns
        ]
        keys = Streams(root, prefix + ("key",), as_of_day)
        self.keys: List[Tuple[Field, Maker]] = [
            (c, maker_for(c, keys, rows)) for c in port.key_columns
        ]
        self.headers: Optional[Draws] = (
            Streams(root, prefix + ("headers",), as_of_day)(("headers",), "v")
            if port.headers
            else None
        )
        self.rows: List[Dict[str, Any]] = []
        self.keys_made: List[Dict[str, Any]] = []
        self.headers_made: List[Dict[str, str]] = []
        #: The protected view's treated columns, by name: the most JSON bytes a treated value
        #: takes, given the most its source takes (a hash is longer than a short text).
        self.growth: Dict[str, Callable[[int], int]] = {}

    def most_bytes(self) -> int:
        """The most bytes one row (or record) of this port takes as JSON, in the compact rows
        or in the ``--json`` document, whose row members sit 12 spaces in (a record's value
        and key members 14)."""
        if self.port.kind != "input-stream":
            return line_bytes(10) + object_bytes(self._named(self.columns), 12) + 1
        row = object_bytes(self._named(self.columns), 14)
        key = object_bytes(self._named(self.keys), 14)
        headers = 2 + BOUNDS.collection_max * _HEADER_BYTES if self.headers is not None else 2
        return line_bytes(10) + _ENVELOPE_BYTES + row + key + headers

    def _named(self, makers: List[Tuple[Field, Maker]]) -> List[Tuple[str, Maker]]:
        return [
            (
                field.name,
                _Grown(maker, self.growth[field.name]) if field.name in self.growth else maker,
            )
            for field, maker in makers
        ]

    def make(self, rows: int, check_deadline: Callable[[], None]) -> None:
        """Every row: a column at a time, a chunk of rows at a time, the deadline checked
        between chunks; a column's maker and its streams are let go once it is made."""
        self.rows = self._columns(self.columns, rows, check_deadline)
        self.columns = []
        if self.keys:
            self.keys_made = self._columns(self.keys, rows, check_deadline)
            self.keys = []
        if self.headers is not None:
            for start in range(0, rows, BOUNDS.chunk_rows):
                check_deadline()
                self._headers(min(BOUNDS.chunk_rows, rows - start))
            self.headers = None

    @staticmethod
    def _columns(
        makers: List[Tuple[Field, Maker]], rows: int, check_deadline: Callable[[], None]
    ) -> List[Dict[str, Any]]:
        made: List[Tuple[str, List[Any]]] = []
        pending = makers[::-1]
        makers.clear()
        while pending:
            field, maker = pending.pop()
            values: List[Any] = []
            # A wide column takes fewer rows to a chunk, so the deadline is checked about
            # every chunk_rows cells whatever the column holds.
            step = max(1, BOUNDS.chunk_rows // cells_of(field))
            for start in range(0, rows, step):
                check_deadline()
                values.extend(maker.make(min(step, rows - start), start))
            made.append((field.name, values))
            del maker
        return [{name: values[i] for name, values in made} for i in range(rows)]

    def _headers(self, count: int) -> None:
        draws = self.headers
        if draws is not None:
            for _ in range(count):
                size = BOUNDS.collection_min + draws.below(
                    BOUNDS.collection_max - BOUNDS.collection_min + 1
                )
                self.headers_made.append(
                    {
                        f"header-{j + 1}": "".join(
                            "0123456789abcdef"[draws.below(16)] for _ in range(16)
                        )
                        for j in range(size)
                    }
                )


class _Grown(Maker):
    """A column's maker, sized for the protected view: its values after treatment, at most."""

    def __init__(self, inner: Maker, bound: Callable[[int], int]) -> None:
        self.field = inner.field
        self._nulls = None
        self._inner = inner
        self._bound = bound

    def most_bytes(self, level: int) -> int:
        return self._bound(self._inner.most_bytes(level))


def _instant_ms(text: Any) -> Optional[int]:
    """Epoch milliseconds of a timestamp this module rendered (UTC, with or without ``Z``)."""
    if not isinstance(text, str):
        return None
    moment = datetime.fromisoformat(text[:-1] if text.endswith("Z") else text)
    return (moment.replace(tzinfo=timezone.utc) - _EPOCH) // timedelta(milliseconds=1)


def _ms_text(ms: int) -> str:
    moment = _EPOCH + timedelta(milliseconds=ms)
    return moment.replace(tzinfo=None).isoformat(timespec="milliseconds") + "Z"


def _stamps(maker: _PortMaker, as_of_ms: int) -> List[int]:
    """Each record's timestamp in epoch milliseconds: the event-time column's value when the
    row holds one, else a second per record back from the as-of day, kept within the calendar
    (at its first day the records count forward from its first instant)."""
    port = maker.port
    first = max(as_of_ms - len(maker.rows) * 1000, _FIRST_MS)
    stamps: List[int] = []
    for i, row in enumerate(maker.rows):
        stamp = _instant_ms(row.get(port.event_time)) if port.event_time else None
        stamps.append(stamp if stamp is not None else first + i * 1000)
    return stamps


def _record_key(maker: _PortMaker, index: int) -> Any:
    """Record *index*'s key: the one value of a raw key, the object of the key's fields, or
    ``None`` when the stream has no key or every key column was withheld."""
    if not maker.keys_made:
        return None
    port = maker.port
    made = maker.keys_made[index]
    prefix_free = {_strip_prefix(port, name): value for name, value in made.items()}
    if not prefix_free:
        return None
    return next(iter(prefix_free.values())) if port.key_format == "raw" else prefix_free


def _offsets(stamps: List[int], partition: List[int]) -> List[int]:
    """Each record's offset: counted up per partition in timestamp order, ties in record order."""
    offsets = [0] * len(stamps)
    next_offset = [0] * BOUNDS.stream_partitions
    for i in sorted(range(len(stamps)), key=lambda i: (stamps[i], i)):
        offsets[i] = next_offset[partition[i]]
        next_offset[partition[i]] += 1
    return offsets


def _records(maker: _PortMaker, as_of_ms: int) -> List[Dict[str, Any]]:
    """An input stream's records, with an illustrative envelope.

    Timestamps come from the build's event-time column where it holds one, else count back a
    second per record from the as-of day. The partition is the CRC-32 of the record's key
    (its canonical JSON), or of its position when it has none, modulo the published count;
    offsets count up per partition in timestamp order, ties kept in record order. Offsets and
    the counted-back timestamps are computed over the whole sample, so they are the one part of
    a record that depends on how many records were asked for.
    """
    rows = maker.rows
    n = len(rows)
    stamps = _stamps(maker, as_of_ms)
    keys = [_record_key(maker, i) for i in range(n)]
    partition = [
        zlib.crc32(canonical_bytes(keys[i]) if keys[i] is not None else str(i).encode("ascii"))
        % BOUNDS.stream_partitions
        for i in range(n)
    ]
    offsets = _offsets(stamps, partition)
    return [
        {
            "key": keys[i],
            "value": rows[i],
            "partition": partition[i],
            "offset": offsets[i],
            "timestamp": _ms_text(stamps[i]),
            "headers": maker.headers_made[i] if maker.headers_made else {},
        }
        for i in range(n)
    ]


def _strip_prefix(port: Port, name: str) -> str:
    return (
        name[len(port.key_prefix) :]
        if port.key_prefix and name.startswith(port.key_prefix)
        else name
    )


def _describe(field: Field, change: Optional[Dict[str, str]] = None) -> Dict[str, Any]:
    """The column's description; *change* is what the protected view did to a top-level one."""
    from flux_engine.sample.model import Array, Empty, MapOf, Struct

    out: Dict[str, Any] = {
        "name": field.name,
        "type": field.declared,
        "nullable": field.nullable and not field.unique,
        "changed": change is not None,
    }
    if change is not None:
        out["change"] = change
    if field.unique:
        out["unique"] = True
    if field.unchecked:
        out["notEvaluated"] = list(field.unchecked)
    node = field.node
    if isinstance(node, Empty):
        out["undeclared"] = True
    elif isinstance(node, Struct):
        out["fields"] = [_describe(m) for m in node.fields]
    elif isinstance(node, Array):
        out["element"] = _describe(node.element)
    elif isinstance(node, MapOf):
        out["key"] = _describe(node.key)
        out["value"] = _describe(node.value)
    return out


def _described(fields: Sequence[Field], view: Optional[PortView]) -> List[Dict[str, Any]]:
    return [_describe(c, None if view is None else view.treatment(c.name)) for c in fields]


def _jcs_bytes(value: Any) -> bytes:
    """The RFC 8785 bytes of *value*, a sample's plain JSON values, as ``canonical_bytes`` makes them.

    A sample holds only text, integers within the JSON safe range, booleans, nulls, lists and
    text-keyed objects. For those, ``json.dumps`` with sorted keys and no spaces writes exactly
    the canonical form whenever its output is ASCII: the text is then NFC already, sorting keys
    by code point is sorting them by UTF-16 unit, and the escapes it writes (``\\b``, ``\\f``,
    ``\\n``, ``\\r``, ``\\t``, and ``\\u00xx`` in lowercase for the other controls) are the
    ones RFC 8785 section 3.2.2.2 asks for. Anything else goes through
    :func:`flux_engine.core.canonical.canonical_bytes`. ``tests/sample`` holds the two equal.
    """
    import json

    text = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    if text.isascii():
        return text.encode("ascii")
    return canonical_bytes(value)


def _digest(value: Any) -> str:
    return "sha256:" + sha256_hex(_jcs_bytes(value))


def sample_contract(
    contract: Union[str, bytes],
    *,
    port: Optional[str] = None,
    rows: int = 100,
    seed: str = "0",
    as_of: Union[date, str, None] = None,
    input_streams: bool = True,
    view: str = AS_PRODUCED,
    principal: Optional[str] = None,
    deadline: Union[int, float, Decimal, None] = None,
    engine_version: str = "",
    clock: Callable[[], float] = time.monotonic,
    today: Callable[[], date] = _utc_today,
) -> Dict[str, Any]:
    """A sample of *contract*'s ports, as plain JSON values; raises ``FluxError`` on a refusal.

    *contract* is FLUID contract text, YAML or JSON; nothing else is read. *port* is one port's
    id (an ``exposeId``, or ``<build id>/stream``); *rows* is the rows of each port; *seed* is
    one to 64 printable ASCII characters; *as_of* is the day dates and timestamps count back
    from (the start of the current UTC day when left out, and recorded either way);
    *input_streams* includes the builds' input streams; *view* is ``"as-produced"`` (the rows as
    made) or ``"protected"`` (the rows as each output port's policy and the columns' sensitivity
    let a reader see them); *principal* names the reader of the protected view, and is accepted
    with that view only; *deadline* is seconds, checked between chunks of rows.
    """
    try:
        return _sample(
            contract,
            port=port,
            rows=rows,
            seed=seed,
            as_of=as_of,
            input_streams=input_streams,
            view=view,
            principal=principal,
            deadline=deadline,
            engine_version=engine_version,
            clock=clock,
            today=today,
        )
    except FluxError as error:
        # A refusal may name a key or a name read from the contract: its message escapes any
        # control, line separator or bidirectional control, so it forges no log line.
        # It is also cut to a bounded length: a 1 MiB type string is named, not echoed.
        safe = safe_text(error.detail)
        if len(safe) > _MOST_MESSAGE:
            safe = safe[:_MOST_MESSAGE] + f" ... (cut at {_MOST_MESSAGE} characters)"
        if safe == error.detail:
            raise
        raise FluxError(error.code, safe) from None


def _deadline_check(
    limit: Optional[Decimal], started: float, clock: Callable[[], float]
) -> Callable[[], None]:
    """The check that raises ``FLX-3417`` once *limit* seconds have passed since *started*."""
    seconds = None if limit is None else float(limit)

    def check_deadline() -> None:
        if seconds is not None and clock() - started > seconds:
            raise FluxError(
                FLX_3417, f"the deadline of {limit} seconds passed before the sample was made"
            )

    return check_deadline


def _check_cells(ports: Sequence[Port], rows: int) -> int:
    """The cells this sample holds, or ``FLX-3414`` past the cells bound."""
    cells = _cells(ports, rows)
    if cells > BOUNDS.max_cells:
        raise FluxError(
            FLX_3414,
            f"this sample holds up to {cells} cells, above the {BOUNDS.max_cells} a sample makes; "
            "ask for fewer rows or one port",
        )
    return cells


def _check_work(ports: Sequence[Port], rows: int, views: Optional[List[PortView]]) -> None:
    """The regex steps, then the protected view's predicate work, against their bounds."""
    work = rows * sum(pattern_steps_of(c) for p in ports for c in p.columns + p.key_columns)
    if work > BOUNDS.max_pattern_work:
        raise FluxError(
            FLX_3420,
            f"this sample's regex values take up to {work} steps, above the "
            f"{BOUNDS.max_pattern_work} a sample spends; ask for fewer rows or one port",
        )
    if views is None:
        return
    predicates = rows * sum(v.predicate_size() for v in views)
    if predicates > BOUNDS.max_predicate_work:
        raise FluxError(
            FLX_3414,
            f"this sample's row policy takes up to {predicates} code points of predicate work, "
            f"above the {BOUNDS.max_predicate_work} a sample spends; ask for fewer rows or "
            "one port",
        )


def _make_makers(
    ports: Sequence[Port],
    views: Optional[List[PortView]],
    root: Any,
    rows: int,
    as_of_day: int,
) -> List[_PortMaker]:
    """One maker per port, each told how far the protected view grows its treated columns."""
    makers = [_PortMaker(p, root, rows, as_of_day) for p in ports]
    if views is not None:
        for maker, planned in zip(makers, views, strict=True):
            maker.growth = {name: c.bound for name, c in planned.columns.items()}
    return makers


def _check_bytes(makers: Sequence[_PortMaker], views: Optional[List[PortView]], rows: int) -> None:
    """The most bytes the rows can take as JSON, or ``FLX-3414`` past the output bound."""
    most = rows * sum(m.most_bytes() for m in makers)
    if views is not None:
        most += sum(v.report_bytes() for v in views)
    if most > BOUNDS.max_output_bytes:
        raise FluxError(
            FLX_3414,
            f"this sample's rows can take up to {most} bytes as JSON, above the "
            f"{BOUNDS.max_output_bytes} bytes a sample makes; ask for fewer rows or one port",
        )


def _generate(
    makers: Sequence[_PortMaker],
    views: Optional[List[PortView]],
    rows: int,
    check_deadline: Callable[[], None],
) -> None:
    """Make every port's rows, then show them through the protected view when it is asked for."""
    check_deadline()
    for maker in makers:
        maker.make(rows, check_deadline)
    check_deadline()
    if views is None:
        return
    for maker, shown in zip(makers, views, strict=True):
        maker.rows = shown.apply(maker.rows, check_deadline)
        if maker.keys_made:
            maker.keys_made = shown.treat(maker.keys_made)


def _port_entry(maker: _PortMaker, treated: Optional[PortView], as_of_ms: int) -> Dict[str, Any]:
    """One port's entry of the result: its columns, its rows or records, and their digest."""
    p = maker.port
    entry: Dict[str, Any] = {
        "id": p.id,
        "kind": p.kind,
        "columns": _described(p.columns, treated),
        "rowCount": len(maker.rows),
    }
    if treated is not None:
        entry["protection"] = treated.protection()
    if p.kind != "input-stream":
        entry["rows"] = maker.rows
        entry["digest"] = _digest(maker.rows)
        return entry
    records = _records(maker, as_of_ms)
    entry["keyColumns"] = _described(p.key_columns, treated)
    entry["envelope"] = {
        "illustrative": True,
        "note": "partition, offset and timestamp are deterministic, not read from a broker",
        "partitions": BOUNDS.stream_partitions,
    }
    entry["records"] = records
    entry["digest"] = _digest(records)
    return entry


def _sample(
    contract: Union[str, bytes],
    *,
    port: Optional[str] = None,
    rows: int = 100,
    seed: str = "0",
    as_of: Union[date, str, None] = None,
    input_streams: bool = True,
    view: str = AS_PRODUCED,
    principal: Optional[str] = None,
    deadline: Union[int, float, Decimal, None] = None,
    engine_version: str = "",
    clock: Callable[[], float] = time.monotonic,
    today: Callable[[], date] = _utc_today,
) -> Dict[str, Any]:
    started = clock()
    rows = _require_rows(rows)
    seed = _require_seed(seed)
    day = _require_as_of(as_of, today)
    limit = _require_deadline(deadline)
    view, principal = require_view(view, principal)
    if port is not None and not isinstance(port, str):
        raise FluxError(FLX_3419, "port is a port's id, as text")
    raw = contract_bytes(contract)
    read = read_contract(raw, input_streams=input_streams)
    ports = _select(read, port)
    check_deadline = _deadline_check(limit, started, clock)

    views: Optional[List[PortView]] = None
    if view == PROTECTED:
        views = plan_ports(ports, principal, StandIns(_seed_integer(seed)), check_deadline)
    cells = _check_cells(ports, rows)
    as_of_day = (datetime(day.year, day.month, day.day, tzinfo=timezone.utc) - _EPOCH).days
    root = derive_root(_DOMAIN, _seed_integer(seed))
    _check_work(ports, rows, views)
    makers = _make_makers(ports, views, root, rows, as_of_day)
    _check_bytes(makers, views, rows)
    _generate(makers, views, rows, check_deadline)

    as_of_ms = as_of_day * _DAY_MS
    out_ports = [
        _port_entry(maker, None if views is None else views[index], as_of_ms)
        for index, maker in enumerate(makers)
    ]
    document: Dict[str, Any] = {
        "sampleModeVersion": SAMPLE_MODE_VERSION,
        "view": view,
        "scope": SCOPE,
        "reproducibility": {
            "seed": seed,
            "asOf": day.isoformat(),
            "engineVersion": engine_version,
            "sampleModeVersion": SAMPLE_MODE_VERSION,
            "fluidVersion": read.fluid_version,
            "contractDigest": "sha256:" + sha256_hex(raw),
            "options": {
                "port": port,
                "inputStreams": input_streams,
                "rows": rows,
                "view": view,
                "principal": principal,
            },
        },
        "parameters": {
            "rows": rows,
            "nullFraction": str(BOUNDS.null_fraction),
            "collection": {"min": BOUNDS.collection_min, "max": BOUNDS.collection_max},
            "streamPartitions": BOUNDS.stream_partitions,
            "cells": cells,
        },
        "ports": out_ports,
    }
    if view == PROTECTED:
        document["principal"] = principal
        document["protection"] = {"illustrative": True, "note": NOTE}
    return document
