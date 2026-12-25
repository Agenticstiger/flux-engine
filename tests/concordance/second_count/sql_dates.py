# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0
"""The ``lifetime:`` and ``within:`` lines, counted in DuckDB SQL from ADR 0024.

``date_lines`` maps a line name to (at least, at most, total) rows that hold. The two bounds
differ only by the rows the documents leave open: a NULL start of a row's own lifetime beside
an end, and a NULL date under a parent that has a start. Which lines there are is in
``declared.form_lines``. A target changes how a line is judged, never what it counts.
"""

from .declared import declared, form_lines, namespace_of
from .sql_history import _bounds
from .sql_links import follow, has_rows, not_after, not_before, one_per_row
from .sql_rows import columns, fetch, quote


def _life(namespace, expose_id):
    (entry,) = [e for e in namespace["lifetimes"] if e["emit"] == expose_id]
    return entry


def _lifetime(con, expose_id, spec):
    """Every row is covered; an end that is NULL ends nothing."""
    types = columns(con, expose_id)
    start, end = quote(spec["start"]), quote(spec["end"])
    ordered = not_before(end, types[spec["end"]], start, types[spec["start"]])
    sql = f"SELECT CASE WHEN {end} IS NULL THEN TRUE ELSE {ordered} END FROM {quote(expose_id)}"
    return _bounds([row[0] for row in fetch(con, sql)])


def _within(con, contract, namespace, expose_id, spec):
    """A date, or a period, inside the lifetime of the row the path reaches."""
    text, alias, parent, as_of = follow(con, contract, namespace, expose_id, spec["names"])
    life = _life(namespace, parent)
    types, above = columns(con, expose_id), columns(con, parent)
    start = f"{alias}.{quote(life['start'])}"
    start_type = above[life["start"]]
    end, end_type = "NULL", start_type
    if life.get("end") is not None:
        end_type = above[life["end"]]
        raw = f"{alias}.{quote(life['end'])}"
        # An end before its start reads as open.
        end = f"CASE WHEN {not_before(raw, end_type, start, start_type)} THEN {raw} END"
    if spec["date"] is not None:
        first, last = spec["date"], None
    else:
        own = _life(namespace, expose_id)
        first, last = own["start"], own["end"]
    value = f"e.{quote(first)}"
    inside = not_before("p.value", types[first], "p.ps", start_type)
    if last is None:
        until = f"(p.pe IS NULL OR {not_after('p.value', types[first], 'p.pe', end_type)})"
    else:
        closed = not_after("p.last", types[last], "p.pe", end_type)
        until = f"(p.pe IS NULL OR coalesce({closed}, FALSE))"
    ending = f"e.{quote(last)}" if last is not None else "NULL"
    rows = (
        f"SELECT DISTINCT e._row, {value} AS value, {ending} AS last, {start} AS ps, "
        f"{end} AS pe FROM {text} WHERE {alias}._row IS NOT NULL AND {start} IS NOT NULL"
    )
    one_per_row(con, rows)
    flags = fetch(con, f"SELECT {inside} AND {until} FROM ({rows}) AS p")
    if as_of and not flags and has_rows(con, expose_id):
        return None
    return _bounds([row[0] for row in flags])


def date_lines(con, contract, bundle, expose_id):
    """The lifetime and within lines of one emit."""
    called = declared(contract, bundle)
    namespace = namespace_of(bundle)
    result = {}
    for (expose, name), spec in form_lines(contract, bundle)[0].items():
        if expose != expose_id or (expose, name) not in called:
            continue
        if spec["form"] == "lifetime":
            result[name] = _lifetime(con, expose_id, spec)
        elif spec["form"] == "within":
            counted = _within(con, contract, namespace, expose_id, spec)
            if counted is not None:
                result[name] = counted
    return result
