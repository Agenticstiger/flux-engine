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

Rows = List[Tuple[Any, ...]]


class QueryError(Exception):
    """A query that was refused or did not finish; the message is safe to report."""


def schema_of(document: Mapping[str, Any]) -> BundleSchema:
    """The outputs of the contract, their columns and the keys their entities declare."""
    items = []
    for expose in document["exposes"]:
        entities = (expose.get("semantics") or {}).get("entities") or []
        keys = [e["expr"] for e in entities if e.get("type") in ("primary", "unique")]
        items.append(expose_schema(compile_expose(expose), unique_columns=keys))
    return bundle_schema(items)


def allowed(sql: str, schema: BundleSchema) -> CheckedQuery:
    """Step 1: *sql* checked and rewritten, or :class:`QueryError`."""
    if len(sql) > MAX_SQL_CHARACTERS:
        raise QueryError(f"the query is over {MAX_SQL_CHARACTERS} characters")
    try:
        return check_query(ConsumerRegistry(dialect="duckdb"), ConsumerQuery("q", sql), schema)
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
            rows[expose.expose_id] = [json.loads(line) for line in text.splitlines()]
        return cls(schema, rows)

    def run(self, text: str, seconds: float = SECONDS, max_rows: int = MAX_ROWS) -> Rows:
        """Run one checked text. :class:`QueryError` for an error, the clock or too many rows."""
        with self._lock:
            statements = self._connection.extract_statements(text)
            if len(statements) != 1 or statements[0].type != duckdb.StatementType.SELECT:
                raise QueryError("only one SELECT runs")
            timer = threading.Timer(seconds, self._connection.interrupt)
            timer.start()
            try:
                found = self._connection.execute(statements[0]).fetchmany(max_rows + 1)
            except duckdb.InterruptException:
                raise QueryError(f"the query passed {seconds:g} seconds") from None
            except duckdb.Error as error:
                raise QueryError(f"the query failed: {type(error).__name__}") from None
            finally:
                timer.cancel()
        if len(found) > max_rows:
            raise QueryError(f"the query returns more than {max_rows} rows")
        return found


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
        a, b = float(left), float(right)
        return (math.isnan(a) and math.isnan(b)) or math.isclose(a, b, rel_tol=1e-6, abs_tol=1e-6)
    return type(left) is type(right) and left == right


def same_rows(expected: Rows, found: Rows, ordered: bool) -> bool:
    """Rows compared in order, or else without regard to order (a row twice counts twice).

    Numbers agree within a relative and an absolute tolerance of one millionth. Column names are
    not compared, and columns are compared by position.
    """
    if len(expected) != len(found):
        return False
    if not ordered:
        expected, found = sorted(expected, key=_sort_key), sorted(found, key=_sort_key)
    return all(
        len(a) == len(b) and all(map(_same_value, a, b))
        for a, b in zip(expected, found, strict=True)
    )


def outcome_key(rows: Rows, ordered: bool) -> str:
    """A digest under which two repeats that gave the same answer are the same."""
    if not ordered:
        rows = sorted(rows, key=_sort_key)
    cells = [[f"{float(v):.6g}" if _number(v) else _plain(v) for v in row] for row in rows]
    return hashlib.sha256(json.dumps(cells).encode("utf-8")).hexdigest()[:16]
