# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""Make one sample: check the options, read the contract, make every port's rows in chunks.

The order is fixed, and nothing is allocated before the last check: the options, the contract
text and its read, the ports, the port asked for, the cells bound, then every column's own
constraints against the rows asked for. Only then are rows made, a chunk at a time, with the
deadline checked between chunks (the order follows the engine's earlier sample work, which
checked the view and the rows before it read any port).
"""

from __future__ import annotations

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
from flux_engine.sample.errors import FLX_3411, FLX_3414, FLX_3417, FLX_3418, FLX_3419
from flux_engine.sample.model import Contract, Field, Port, read_contract
from flux_engine.sample.values import Draws, Maker, Streams, cells_of, maker_for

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
_SEED = re.compile(r"[\x21-\x7e]+")
_DAY_MS = 86_400_000
_EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)


def _require_rows(rows: Any) -> int:
    if isinstance(rows, bool) or not isinstance(rows, int):
        raise FluxError(FLX_3419, "rows must be a whole number")
    if rows < 1:
        raise FluxError(FLX_3419, f"rows must be at least 1, not {rows}")
    if rows > BOUNDS.max_rows:
        raise FluxError(
            FLX_3414, f"{rows} rows per port, above the {BOUNDS.max_rows} a sample makes"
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


class _PortMaker:
    """The makers of one port's columns, its key columns and its headers."""

    def __init__(self, port: Port, root: Any, rows: int, as_of_day: int) -> None:
        self.port = port
        prefix = ("sample", port.kind, port.id)
        values = Streams(root, prefix + ("value",), as_of_day)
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

    def chunk(self, start: int, count: int) -> None:
        made = [(c.name, m.make(count, start)) for c, m in self.columns]
        self.rows.extend({name: values[i] for name, values in made} for i in range(count))
        if self.keys:
            keyed = [(c.name, m.make(count, start)) for c, m in self.keys]
            self.keys_made.extend({name: values[i] for name, values in keyed} for i in range(count))
        if self.headers is not None:
            draws = self.headers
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


def _instant_ms(text: Any) -> Optional[int]:
    """Epoch milliseconds of a timestamp this module rendered (UTC, with or without ``Z``)."""
    if not isinstance(text, str):
        return None
    moment = datetime.fromisoformat(text[:-1] if text.endswith("Z") else text)
    return (moment.replace(tzinfo=timezone.utc) - _EPOCH) // timedelta(milliseconds=1)


def _ms_text(ms: int) -> str:
    moment = _EPOCH + timedelta(milliseconds=ms)
    return moment.replace(tzinfo=None).isoformat(timespec="milliseconds") + "Z"


def _records(maker: _PortMaker, as_of_ms: int) -> List[Dict[str, Any]]:
    """An input stream's records, with an illustrative envelope.

    Timestamps come from the build's event-time column where it holds one, else count back a
    second per record from the as-of day. The partition is the CRC-32 of the record's key
    (its canonical JSON), or of its position when it has none, modulo the published count;
    offsets count up per partition in timestamp order, ties kept in record order. Adapted from
    the engine's earlier sample work, without its float path.
    """
    port = maker.port
    rows = maker.rows
    n = len(rows)
    stamps: List[int] = []
    for i, row in enumerate(rows):
        stamp = _instant_ms(row.get(port.event_time)) if port.event_time else None
        stamps.append(stamp if stamp is not None else as_of_ms - (n - i) * 1000)
    partitions = BOUNDS.stream_partitions
    keys: List[Any] = []
    for i in range(n):
        key: Any = None
        if maker.keys_made:
            made = maker.keys_made[i]
            prefix_free = {_strip_prefix(port, name): value for name, value in made.items()}
            key = next(iter(prefix_free.values())) if port.key_format == "raw" else prefix_free
        keys.append(key)
    partition = [
        zlib.crc32(canonical_bytes(keys[i]) if keys[i] is not None else str(i).encode("ascii"))
        % partitions
        for i in range(n)
    ]
    offsets = [0] * n
    next_offset = [0] * partitions
    for i in sorted(range(n), key=lambda i: (stamps[i], i)):
        offsets[i] = next_offset[partition[i]]
        next_offset[partition[i]] += 1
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


def _describe(field: Field) -> Dict[str, Any]:
    from flux_engine.sample.model import Array, Empty, MapOf, Struct

    out: Dict[str, Any] = {
        "name": field.name,
        "type": field.declared,
        "nullable": field.nullable and not field.unique,
        "changed": False,
    }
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
    *input_streams* includes the builds' input streams; *deadline* is seconds, checked between
    chunks of rows.
    """
    started = clock()
    rows = _require_rows(rows)
    seed = _require_seed(seed)
    day = _require_as_of(as_of, today)
    limit = _require_deadline(deadline)
    if port is not None and not isinstance(port, str):
        raise FluxError(FLX_3419, "port is a port's id, as text")
    raw = contract.encode("utf-8") if isinstance(contract, str) else bytes(contract)
    read = read_contract(raw, input_streams=input_streams)
    ports = _select(read, port)
    cells = _cells(ports, rows)
    if cells > BOUNDS.max_cells:
        raise FluxError(
            FLX_3414,
            f"this sample holds up to {cells} cells, above the {BOUNDS.max_cells} a sample makes; "
            "ask for fewer rows or one port",
        )
    as_of_day = (datetime(day.year, day.month, day.day, tzinfo=timezone.utc) - _EPOCH).days
    root = derive_root(_DOMAIN, _seed_integer(seed))
    makers = [_PortMaker(p, root, rows, as_of_day) for p in ports]

    def check_deadline() -> None:
        if limit is not None and Decimal(str(clock() - started)) > limit:
            raise FluxError(
                FLX_3417, f"the deadline of {limit} seconds passed before the sample was made"
            )

    for start in range(0, rows, BOUNDS.chunk_rows):
        count = min(BOUNDS.chunk_rows, rows - start)
        for maker in makers:
            check_deadline()
            maker.chunk(start, count)
    check_deadline()

    as_of_ms = as_of_day * _DAY_MS
    out_ports: List[Dict[str, Any]] = []
    for maker in makers:
        p = maker.port
        entry: Dict[str, Any] = {
            "id": p.id,
            "kind": p.kind,
            "columns": [_describe(c) for c in p.columns],
            "rowCount": rows,
        }
        if p.kind == "input-stream":
            records = _records(maker, as_of_ms)
            entry["keyColumns"] = [_describe(c) for c in p.key_columns]
            entry["envelope"] = {
                "illustrative": True,
                "note": "partition, offset and timestamp are deterministic, not read from a broker",
                "partitions": BOUNDS.stream_partitions,
            }
            entry["records"] = records
            entry["digest"] = _digest(records)
        else:
            entry["rows"] = maker.rows
            entry["digest"] = _digest(maker.rows)
        out_ports.append(entry)

    return {
        "sampleModeVersion": SAMPLE_MODE_VERSION,
        "view": "as-produced",
        "scope": SCOPE,
        "reproducibility": {
            "seed": seed,
            "asOf": day.isoformat(),
            "engineVersion": engine_version,
            "sampleModeVersion": SAMPLE_MODE_VERSION,
            "fluidVersion": read.fluid_version,
            "contractDigest": "sha256:" + sha256_hex(raw),
            "options": {"port": port, "inputStreams": input_streams, "rows": rows},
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
