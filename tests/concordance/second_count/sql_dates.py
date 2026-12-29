# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0
"""The ``lifetime:`` and ``within:`` lines, counted in DuckDB SQL from ADR 0024.

``date_lines`` maps a line name to (at least, at most, total) rows that hold. Which lines there
are is in ``declared.form_lines``. A target changes how a line is judged, never what it counts.

A ``lifetime:`` line covers the rows with a start and an end. A ``within:`` line covers the rows
whose path reaches a row with a start and whose own date, or a period's start, is not NULL. A
period with no end is covered: it breaks under a parent that has ended, and under an open one it
holds if its start does.
"""

from .declared import declared, form_lines, namespace_of
from .sql_history import _bounds
from .sql_links import follow, has_rows, not_after, not_before, one_per_row
from .sql_rows import columns, fetch, quote


def _life(namespace, expose_id):
    (entry,) = [e for e in namespace["lifetimes"] if e["emit"] == expose_id]
    return entry


def _lifetime(con, expose_id, spec):
    """The rows with a start and an end."""
    types = columns(con, expose_id)
    start, end = quote(spec["start"]), quote(spec["end"])
    ordered = not_before(end, types[spec["end"]], start, types[spec["start"]])
    sql = (
        f"SELECT {ordered} FROM {quote(expose_id)} WHERE {start} IS NOT NULL AND {end} IS NOT NULL"
    )
    return _bounds([row[0] for row in fetch(con, sql)])


def _within(con, contract, namespace, expose_id, spec):
    """Per covered row, (holds, breaks only by a period's start after the parent's end).

    The fact is a date, or a period, inside the lifetime of the row the path reaches. None for a
    line over an asOf link that covers no row of an emit with rows.
    """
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
    # The date, or the period's start, is not after the parent's end.
    until = f"(p.pe IS NULL OR {not_after('p.value', types[first], 'p.pe', end_type)})"
    ended = "TRUE"
    if last is not None:
        closed = not_after("p.last", types[last], "p.pe", end_type)
        ended = f"(p.pe IS NULL OR coalesce({closed}, FALSE))"
    ending = f"e.{quote(last)}" if last is not None else "NULL"
    rows = (
        f"SELECT DISTINCT e._row, {value} AS value, {ending} AS last, {start} AS ps, "
        f"{end} AS pe FROM {text} WHERE {alias}._row IS NOT NULL AND {start} IS NOT NULL "
        f"AND {value} IS NOT NULL"
    )
    one_per_row(con, rows)
    others = f"{inside} AND {ended}"
    only = "FALSE" if last is None else f"{others} AND NOT {until}"
    flags = fetch(con, f"SELECT {others} AND {until}, {only} FROM ({rows}) AS p")
    if as_of and not flags and has_rows(con, expose_id):
        return None
    return flags


def _forms(contract, bundle, expose_id):
    """(line name, spec) of each lifetime and within line of one emit."""
    called = declared(contract, bundle)
    for (expose, name), spec in form_lines(contract, bundle)[0].items():
        if expose == expose_id and (expose, name) in called:
            if spec["form"] in ("lifetime", "within"):
                yield name, spec


def date_lines(con, contract, bundle, expose_id):
    """The lifetime and within lines of one emit."""
    namespace = namespace_of(bundle)
    result = {}
    for name, spec in _forms(contract, bundle, expose_id):
        if spec["form"] == "lifetime":
            result[name] = _lifetime(con, expose_id, spec)
        else:
            flags = _within(con, contract, namespace, expose_id, spec)
            if flags is not None:
                result[name] = _bounds([holds for holds, _ in flags])
    return result


def period_start_past_end(con, contract, bundle, expose_id):
    """Each period line to the rows that break it only by a start after the parent's end."""
    namespace = namespace_of(bundle)
    result = {}
    for name, spec in _forms(contract, bundle, expose_id):
        if spec["form"] != "within" or spec["date"] is not None:
            continue
        flags = _within(con, contract, namespace, expose_id, spec)
        if flags is not None:
            result[name] = sum(only is True for _, only in flags)
    return result
