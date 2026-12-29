# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0
"""The ``link:``, ``sentinel:``, ``bridge:``, ``asOf:`` and ``association:`` pairs lines.

Written from EXPR-SPEC-2 section 9, ADR 0017 section 8 and ADR 0039 section 4.
``link_lines`` maps a line name to (at least, at most, total) rows that hold. The two bounds
differ only by the rows the documents leave open. Which lines there are is in
``declared.form_lines``; an association's rows per parent are named there and not counted here.
"""

from .declared import declared, form_lines, namespace_of
from .sql_history import _bounds, _window
from .sql_rows import (
    Compiler,
    _predicate,
    _under_both_readings,
    check_link_strings,
    columns,
    fetch,
    literal,
    parse,
    quote,
    relationship,
)

_TEMPORAL = ("DATE", "TIMESTAMP")


def not_before(value, value_type, start, start_type):
    """SQL for ``start <= value``; a DATE and a TIMESTAMP meet as ADR 0024 section 5 says."""
    _temporal(value_type, start_type)
    if value_type == start_type:
        return f"{value} >= {start}"
    return f"{value} >= CAST({start} AS {value_type})"


def not_after(value, value_type, end, end_type):
    """SQL for ``value <= end``; a DATE end holds its whole day."""
    _temporal(value_type, end_type)
    if value_type == end_type:
        return f"{value} <= {end}"
    if value_type == "DATE":
        return f"{value} <= CAST({end} AS DATE)"
    return f"{value} < CAST({end} AS TIMESTAMP) + INTERVAL 1 DAY"


def _temporal(*types):
    if any(t not in _TEMPORAL for t in types):
        raise NotImplementedError(f"a date comparison over {types}")


def _version_on(con, contract, namespace, target, row, date, date_type):
    """SQL that keeps the version of *target* valid on the date (ADR 0017 section 8)."""
    histories = [h for h in namespace.get("history") or [] if h["emit"] == target]
    if len(histories) != 1:
        raise NotImplementedError("an asOf link into a table without one history entry")
    chain = histories[0].get("chain", "nextStart")
    open_end = histories[0].get("openEnd")
    _, start, end = _window(contract, target)
    types = columns(con, target)
    s, u = f"{row}.{quote(start)}", f"{row}.{quote(end)}"
    _temporal(date_type, types[start], types[end])
    moment = f"CAST({date} AS TIMESTAMP)"
    begins = f"CAST({s} AS TIMESTAMP)"
    stops = f"CAST({u} AS TIMESTAMP)"
    if chain == "nextStart":
        inside = f"{moment} < {stops}"
    elif chain == "dayBefore" and types[end] == "DATE":
        inside = f"{moment} < {stops} + INTERVAL 1 DAY"
    else:
        raise NotImplementedError(f"chain {chain} over {types[end]}")
    # An open version's end is NULL or the entry's openEnd, read as the column's type.
    is_open = f"{u} IS NULL"
    if open_end is not None:
        is_open += f" OR {u} = CAST({literal(open_end)} AS {types[end]})"
    return f"{moment} >= {begins} AND ({is_open} OR {inside})"


def follow(con, contract, namespace, expose_id, names, dated=True):
    """A path as left joins from ``e``: (FROM text, last alias, last expose, crosses asOf).

    The last alias has a NULL ``_row`` where the path reaches no row.
    """
    text = f"{quote(expose_id)} AS e"
    at, alias, as_of = expose_id, "e", False
    for number, name in enumerate(names):
        rel = relationship(contract, at, name)
        check_link_strings(con, at, rel)
        target = f"h{number}"
        on = [
            f"{target}.{quote(t)} = {alias}.{quote(f)}"
            for f, t in zip(rel["fromColumns"], rel["toColumns"], strict=True)
        ]
        entries = [
            a
            for a in namespace.get("asOf") or []
            if a["emit"] == at and a["relationship"] == name and dated
        ]
        if len(entries) > 1:
            raise NotImplementedError("two asOf entries for one relationship")
        if entries:
            as_of = True
            date = entries[0]["date"]
            on.append(
                _version_on(
                    con,
                    contract,
                    namespace,
                    rel["to"],
                    target,
                    f"{alias}.{quote(date)}",
                    columns(con, at)[date],
                )
            )
        text += f" LEFT JOIN {quote(rel['to'])} AS {target} ON {' AND '.join(on)}"
        at, alias = rel["to"], target
    return text, alias, at, as_of


def one_per_row(con, sql):
    """The rows of ``SELECT DISTINCT _row, ...``; a row read two ways is left open."""
    rows = fetch(con, sql)
    if len({row[0] for row in rows}) != len(rows):
        raise NotImplementedError("a link that reaches rows which differ in what is read")
    return rows


def has_rows(con, expose_id):
    return bool(fetch(con, f"SELECT 1 FROM {quote(expose_id)} LIMIT 1"))


def _link(con, contract, namespace, expose_id, spec):
    name = spec["relationship"]
    text, alias, _, _ = follow(con, contract, namespace, expose_id, [name], dated=False)
    keep = _predicate(Compiler(con, contract, False).compile(parse(spec["when"]), (expose_id, "e")))
    sql = f"SELECT DISTINCT e._row, {keep} FROM {text} WHERE {alias}._row IS NOT NULL"
    return _bounds([row[1] for row in one_per_row(con, sql)])


def _sentinel(con, contract, namespace, expose_id, spec):
    text, alias, _, _ = follow(con, contract, namespace, expose_id, spec["path"])
    types = columns(con, expose_id)
    column = spec["column"]
    covered = f"{alias}._row IS NULL"
    for rule in spec["earlier"]:
        if rule.get("when") is None:
            covered = "FALSE"
            continue
        compiler = Compiler(con, contract, "language" in rule)
        taken = _predicate(compiler.compile(parse(rule["when"]), (expose_id, "e")))
        covered += f" AND NOT {taken}"
    value = f"CAST({literal(spec['text'])} AS {types[column]})"
    holds = f"e.{quote(column)} IS NOT DISTINCT FROM {value}"
    sql = f"SELECT DISTINCT e._row, {holds} FROM {text} WHERE {covered}"
    return _bounds([row[1] for row in one_per_row(con, sql)])


def _pairs(con, contract, expose_id, spec):
    keys = []
    for name in spec["relationships"]:
        keys += relationship(contract, expose_id, name)["fromColumns"]
    named = ", ".join(quote(k) for k in keys)
    present = " AND ".join(f"{quote(k)} IS NOT NULL" for k in keys)
    types = columns(con, expose_id)
    normal = ", ".join(
        f"nfc_normalize({quote(k)})" if types[k] == "VARCHAR" else quote(k) for k in keys
    )
    table = quote(expose_id)
    distinct = [
        fetch(con, f"SELECT count(*) FROM (SELECT DISTINCT {chosen} FROM {table})")[0][0]
        for chosen in (named, normal)
    ]
    if distinct[0] != distinct[1]:
        raise NotImplementedError("string keys that differ only in their normal form")
    # A pair with a NULL key: whether it occurs once is not said.
    sql = (
        f"SELECT CASE WHEN {present} THEN count(*) OVER (PARTITION BY {named}) = 1 END "
        f"FROM {table}"
    )
    return _bounds([row[0] for row in fetch(con, sql)])


def _as_of(con, contract, namespace, expose_id, spec):
    name = spec["relationship"]
    text, alias, _, _ = follow(con, contract, namespace, expose_id, [name])
    sql = f"SELECT e._row, {alias}._row IS NOT NULL FROM {text}"
    return _bounds([row[1] for row in one_per_row(con, sql)])


@_under_both_readings
def link_lines(con, contract, bundle, expose_id):
    """The link, sentinel, bridge, asOf and association pairs lines of one emit."""
    called = declared(contract, bundle)
    namespace = namespace_of(bundle)
    result = {}
    for (expose, name), spec in form_lines(contract, bundle)[0].items():
        if expose != expose_id or (expose, name) not in called:
            continue
        if spec["form"] == "link":
            result[name] = _link(con, contract, namespace, expose_id, spec)
        elif spec["form"] == "sentinel":
            result[name] = _sentinel(con, contract, namespace, expose_id, spec)
        elif spec["form"] == "pairs":
            result[name] = _pairs(con, contract, expose_id, spec)
        elif spec["form"] == "asOf":
            result[name] = _as_of(con, contract, namespace, expose_id, spec)
        elif spec["form"] not in ("lifetime", "within", "rows"):
            raise NotImplementedError(f"the form {spec['form']}")
    return result
