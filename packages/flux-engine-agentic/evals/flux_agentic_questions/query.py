# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""Step 1, running a query, and comparing two results. Every SQL text here is untrusted.

**Allowed** is the engine's own check of consumer SQL (ADR 0028), not a new one: everything it
does not list is refused, so a second statement, a write, a table that is no output of the contract
(also inside a WITH or a subquery), a function that reads a file or the network, a file named as a
string, COPY, ATTACH, INSTALL, LOAD, PRAGMA and SET all end here. What runs is the checked text
the engine wrote, never the text that came in.

The query runs in a DuckDB in memory with the engine's locked settings (no external access,
configuration locked), under a time limit, a memory limit and a row limit.
"""

from __future__ import annotations

import datetime
import decimal
import hashlib
import json
import math
import threading
from pathlib import Path
from typing import Any, List, Mapping, Sequence, Tuple

import duckdb
from sqlglot import exp

from flux_engine.consumers._child import connect_settings
from flux_engine.consumers.check import CheckedQuery, check_query
from flux_engine.consumers.schema import BundleSchema, bundle_schema, expose_schema
from flux_engine.core.errors import FluxError
from flux_engine.seam.consumers import ConsumerQuery, ConsumerRegistry
from flux_engine.seam.contract import compile_expose
from flux_engine.seam.keys import KEYED_FLUID_VERSIONS

__all__ = [
    "MAX_ROWS",
    "SECONDS",
    "Database",
    "QueryError",
    "allowed",
    "is_ordered",
    "outcome_key",
    "same_rows",
    "schema_of",
]

SECONDS = 10.0
MEMORY_BYTES = 512 * 1024 * 1024
MAX_ROWS = 10_000
MAX_SQL_CHARACTERS = 20_000
_MOST_MATCHED = 1000
#: What a result may hold once it is Python values, which DuckDB's memory limit does not count.
MAX_COLUMNS = 32
MAX_RESULT_CHARACTERS = 4 * 1024 * 1024
_SCALARS = (
    bool,
    int,
    float,
    decimal.Decimal,
    str,
    bytes,
    datetime.date,
    datetime.time,
    datetime.timedelta,
)

Rows = List[Tuple[Any, ...]]


class QueryError(Exception):
    """A query that was refused or did not finish; the message is safe to report."""


def schema_of(document: Mapping[str, Any]) -> BundleSchema:
    """The outputs of the contract, their columns and the keys their entities declare.

    A contract of a version whose keys the engine does not read has none here either: the engine
    may repeat such a value.
    """
    keyed = str(document.get("fluidVersion")) in KEYED_FLUID_VERSIONS
    items = []
    for expose in document["exposes"]:
        entities = (expose.get("semantics") or {}).get("entities") or []
        required = {c["name"] for c in expose["contract"]["schema"] if c.get("required")}
        keys = [
            e["expr"]
            for e in entities
            if keyed and e.get("type") in ("primary", "unique") and e.get("expr") in required
        ]
        items.append(expose_schema(compile_expose(expose), unique_columns=keys))
    return bundle_schema(items)


def allowed(
    sql: str, schema: BundleSchema, names: Tuple[Tuple[str, str], ...] = ()
) -> CheckedQuery:
    """Step 1: *sql* checked and rewritten, or :class:`QueryError`.

    *names* are further ``(name, exposeId)`` pairs a table may be written as.
    """
    if len(sql) > MAX_SQL_CHARACTERS:
        raise QueryError(f"the query is over {MAX_SQL_CHARACTERS} characters")
    try:
        registry = ConsumerRegistry(dialect="duckdb", tables=names)
        return check_query(registry, ConsumerQuery("q", sql), schema)
    except FluxError as error:
        raise QueryError(str(error)[:400]) from None


def _quote(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


class Database:
    """The rows of a run in a locked DuckDB, one table per output."""

    def __init__(self, schema: BundleSchema, rows: Mapping[str, Sequence[Sequence[Any]]]) -> None:
        self._connection = duckdb.connect(":memory:", config=connect_settings(MEMORY_BYTES))
        self._lock = threading.Lock()
        for expose in schema.exposes:
            columns = ", ".join(f"{_quote(name)} {kind}" for name, kind in expose.columns)
            table = _quote(expose.expose_id)
            self._connection.execute(f"CREATE TABLE {table} ({columns})")
            if rows[expose.expose_id]:
                marks = ", ".join("?" * len(expose.columns))
                self._connection.executemany(
                    f"INSERT INTO {table} VALUES ({marks})",
                    [list(row) for row in rows[expose.expose_id]],
                )

    @classmethod
    def from_emits(cls, schema: BundleSchema, emits: Path) -> "Database":
        """Read ``<exposeId>.ndjson`` of a run: one row per line, values in the contract's order."""
        rows = {}
        for expose in schema.exposes:
            text = (emits / f"{expose.expose_id}.ndjson").read_text(encoding="utf-8")
            # Only a newline ends a row: a string may hold U+2028 as it is.
            rows[expose.expose_id] = [json.loads(line) for line in text.split("\n") if line]
        return cls(schema, rows)

    def run(self, text: str, seconds: float = SECONDS, max_rows: int = MAX_ROWS) -> Rows:
        """Run one checked text. :class:`QueryError` for an error, the clock or too many rows."""
        with self._lock:
            timer = threading.Timer(seconds, self._connection.interrupt)
            timer.start()
            try:
                statements = self._connection.extract_statements(text)
                if len(statements) != 1 or statements[0].type != duckdb.StatementType.SELECT:
                    raise QueryError("only one SELECT runs")
                cursor = self._connection.execute(statements[0])
                found = _fetch(cursor, max_rows)
            except QueryError:
                raise
            except duckdb.InterruptException:
                raise QueryError(f"the query passed {seconds:g} seconds") from None
            # Also what turning a result into Python values raises, such as OverflowError.
            except Exception as error:  # noqa: BLE001
                raise QueryError(f"the query failed: {type(error).__name__}") from None
            finally:
                timer.cancel()
        return found


def _fetch(cursor: Any, max_rows: int) -> Rows:
    """The rows, one at a time, so that a result over a limit is stopped before it is all here."""
    if len(cursor.description or ()) > MAX_COLUMNS:
        raise QueryError(f"the query returns more than {MAX_COLUMNS} columns")
    rows: Rows = []
    size = 0
    while (row := cursor.fetchone()) is not None:
        if len(rows) == max_rows:
            raise QueryError(f"the query returns more than {max_rows} rows")
        for value in row:
            if value is not None and not isinstance(value, _SCALARS):
                raise QueryError("the query returns a value that is a list or a structure")
            size += len(value) if isinstance(value, (str, bytes)) else 8
        if size > MAX_RESULT_CHARACTERS:
            raise QueryError(f"the result is over {MAX_RESULT_CHARACTERS} characters")
        rows.append(row)
    return rows


def is_ordered(checked: CheckedQuery) -> bool:
    """Whether the query orders its own rows."""
    return isinstance(checked.tree, exp.Query) and checked.tree.args.get("order") is not None


def _number(value: Any) -> bool:
    return isinstance(value, (int, float, decimal.Decimal)) and not isinstance(value, bool)


def _plain(value: Any) -> str:
    if value is None or isinstance(value, (bool, str)):
        return repr(value)
    if isinstance(value, (datetime.date, datetime.time)):
        return value.isoformat()
    return repr(value)


def _sort_key(row: Sequence[Any]) -> Tuple[Any, ...]:
    words = tuple("" if _number(v) else _plain(v) for v in row)
    return words, tuple(float(v) if _number(v) else 0.0 for v in row)


def _same_value(left: Any, right: Any) -> bool:
    if _number(left) and _number(right):
        if not isinstance(left, float) and not isinstance(right, float):
            return left == right  # whole numbers and decimals are exact
        a, b = float(left), float(right)
        return (math.isnan(a) and math.isnan(b)) or math.isclose(a, b, rel_tol=1e-9, abs_tol=1e-6)
    return type(left) is type(right) and left == right


def _same_row(left: Sequence[Any], right: Sequence[Any]) -> bool:
    return len(left) == len(right) and all(map(_same_value, left, right))


def same_rows(expected: Rows, found: Rows, ordered: bool) -> bool:
    """Rows compared in order, or else without regard to order (a row twice counts twice).

    Whole numbers and decimals must be equal. A number that either side holds as floating point
    agrees within a millionth, or a billionth of its size. Column names are not compared, and
    columns are compared by position.
    """
    if len(expected) != len(found):
        return False
    if not ordered:
        expected, found = sorted(expected, key=_sort_key), sorted(found, key=_sort_key)
    if all(map(_same_row, expected, found)):
        return True
    if ordered or len(expected) > _MOST_MATCHED:
        return False
    # Two floating point values within the tolerance can sort the other way round.
    left = list(found)
    for row in expected:
        match = next((i for i, other in enumerate(left) if _same_row(row, other)), None)
        if match is None:
            return False
        del left[match]
    return True


def _cell(value: Any) -> str:
    if isinstance(value, float):
        return str(int(value)) if value.is_integer() else f"{value:.9g}"
    if isinstance(value, decimal.Decimal) and value == value.to_integral_value():
        return str(int(value))
    return _plain(value)


def outcome_key(rows: Rows, ordered: bool) -> str:
    """A digest under which two repeats that gave the same answer are the same."""
    if not ordered:
        rows = sorted(rows, key=_sort_key)
    cells = [[_cell(v) for v in row] for row in rows]
    return hashlib.sha256(json.dumps(cells).encode("utf-8")).hexdigest()[:16]
