# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0
"""The `history:` and `counts:` rule lines, counted in DuckDB SQL from ADR 0016 and ADR 0017.

Both public functions map a line name to (at least, at most, total) satisfied: entities for the
chain lines, parents for the minimum and the condition. The two bounds differ only by the
entities the documents leave open, such as an end written two ways. Which lines a bundle calls
for is in ``declared.layout_lines``. Where a whole line is left open for the rows given, the
functions raise NotImplementedError.
"""

from .declared import layout_lines, namespace_of, within_is_lifetime
from .sql_rows import (
    Compiler,
    _predicate,
    _under_both_readings,
    check_link_strings,
    columns,
    expose_of,
    fetch,
    literal,
    parse,
    quote,
    relationship,
    versioned,
)


def _window(contract, expose_id):
    """(natural entity column, start column, end column) as the contract declares them."""
    semantics = expose_of(contract, expose_id)["semantics"]
    natural = [e for e in semantics["entities"] if e["type"] == "natural"]
    ends = {}
    for dimension in semantics.get("dimensions") or []:
        params = (dimension.get("typeParams") or {}).get("validityParams") or {}
        for flag in ("isStart", "isEnd"):
            if params.get(flag):
                ends[flag] = dimension.get("expr") or dimension["name"]
    if len(natural) != 1 or len(ends) != 2:
        raise NotImplementedError("a history without one natural entity and one validity window")
    return natural[0].get("expr") or natural[0]["name"], ends["isStart"], ends["isEnd"]


def _cast(text, duck_type):
    return f"CAST({literal(text)} AS {duck_type})"


def _bounds(flags):
    """(TRUE, not FALSE, all): a NULL is an entity the documents leave open."""
    return sum(flag is True for flag in flags), sum(flag is not False for flag in flags), len(flags)


def _decided(con, sql):
    return _bounds([row[0] for row in fetch(con, sql)])


class _Chain:
    """One history entry's rows: a CTE `v` per version and `a` per entity."""

    def __init__(self, con, contract, entry, lifetime):
        self.emit, self.lifetime = entry["emit"], lifetime
        natural, start, end = _window(contract, self.emit)
        types = columns(con, self.emit)
        self.unit = types[start]
        self.end = entry.get("end") or {}
        self.chain = entry.get("chain", "nextStart")
        self.until = _cast(entry["until"], self.unit)
        self.open_end = _cast(entry["openEnd"], types[end]) if "openEnd" in entry else None
        self.natural = quote(natural)
        marker = "FALSE"
        if self.end.get("column") and self.end.get("value") is not None:
            column = self.end["column"]
            value = _cast(self.end["value"], types[column])
            marker = f"coalesce({quote(column)} = {value}, FALSE)"
        value = "FALSE"
        if self.open_end:
            value = f"coalesce({quote(end)} = {self.open_end}, FALSE)"
        self.v = (
            f"v AS (SELECT *, {self.natural} AS id, {quote(start)} AS s, {quote(end)} AS u, "
            f"{value} AS at_value, {quote(end)} IS NULL OR {value} AS is_open, "
            f"{marker} AS marked FROM {quote(self.emit)})"
        )
        counts = ", ".join(
            f"count_if({flag}) AS n_{name}, count_if(({flag}) AND s = m) AS max_{name}"
            for name, flag in (
                ("open", "is_open"),
                ("closed", "NOT is_open"),
                ("marked", "marked"),
                ("value", "at_value"),
            )
        )
        self.a = (
            f"a AS (SELECT id, min(s) AS first, max(s) AS latest, count_if(s = m) AS n_max, "
            f"max(u) FILTER (WHERE NOT is_open) AS closed_to, count_if(u IS NULL) AS n_null, "
            f"count(*) FILTER (WHERE year(u) >= 9999) AS n_far, {counts} "
            f"FROM (SELECT *, max(s) OVER (PARTITION BY id) AS m FROM v) GROUP BY id)"
        )
        if fetch(con, f"WITH {self.v} SELECT 1 FROM v WHERE id IS NULL OR s IS NULL LIMIT 1"):
            raise NotImplementedError("a version with a NULL natural key or start")

    def entities(self, con, flag):
        return _decided(con, f"WITH {self.v}, {self.a} SELECT {flag} FROM a")


def _last(name):
    """TRUE, FALSE or, when the rows sharing the latest start differ, NULL."""
    return f"CASE WHEN max_{name} = n_max THEN TRUE WHEN max_{name} = 0 THEN FALSE END"


def _nowhere_else(name):
    """No row but the last one has the flag."""
    return (
        f"CASE WHEN n_{name} > max_{name} THEN FALSE WHEN max_{name} = 0 OR n_max = 1 THEN TRUE "
        f"WHEN max_{name} = n_max THEN FALSE END"
    )


def _no_gaps(con, chain):
    # An openEnd value that also reads as a closed end is left open.
    odd = "FALSE"
    if chain.open_end:
        step = "nxt" if chain.chain == "nextStart" else "nxt - 1"
        odd = f"coalesce(at_value AND (u = {step} OR s >= u), FALSE)"
    if chain.chain == "nextStart":
        holds = "s < u AND (nxt IS NULL OR u = nxt)"
    elif chain.chain == "dayBefore":
        holds = "s <= u AND (nxt IS NULL OR u = nxt - 1)"
    else:
        raise NotImplementedError(f"chain {chain.chain}")
    sql = (
        f"WITH {chain.v}, w AS (SELECT *, lead(s) OVER "
        f"(PARTITION BY id ORDER BY s, u NULLS LAST) AS nxt FROM v) "
        f"SELECT CASE WHEN NOT bool_or({odd}) THEN "
        f"bool_and(CASE WHEN is_open THEN nxt IS NULL ELSE coalesce({holds}, FALSE) END) END "
        f"FROM w GROUP BY id"
    )
    return _decided(con, sql)


def _one_current(con, chain):
    one = (
        "CASE WHEN n_open <> 1 OR max_open <> 1 THEN FALSE WHEN n_max = 1 THEN TRUE "
        "ELSE CAST(NULL AS BOOLEAN) END"
    )
    none = "n_open = 0"
    mode = chain.end.get("mode")
    if mode == "closeLast" and chain.end.get("column"):
        # An entity has ended when its last version carries the value, and that version is then
        # closed: an open one that carries it breaks the line (``ended_but_open``).
        either = (
            f"CASE WHEN {none} OR ({one}) IS NOT FALSE THEN CAST(NULL AS BOOLEAN) ELSE FALSE END"
        )
        open_and_ended = f"CASE WHEN ({one}) IS NULL THEN CAST(NULL AS BOOLEAN) ELSE FALSE END"
        flag = (
            f"CASE {_last('marked')} WHEN TRUE THEN CASE WHEN {none} THEN TRUE "
            f"ELSE {open_and_ended} END WHEN FALSE THEN {one} ELSE {either} END"
        )
    elif mode == "closeLast" or (not chain.end and chain.lifetime):
        flag = f"({none}) OR ({one})"
    else:
        flag = one
    return chain.entities(con, flag)


def _ended_is_last(con, chain):
    return chain.entities(con, _nowhere_else("marked"))


def _open_end(con, chain):
    """None when the line is absent: no openEnd and no end in the year 9999."""
    if chain.open_end:
        flag = f"CASE WHEN n_null > 0 THEN FALSE ELSE {_nowhere_else('value')} END"
        return chain.entities(con, flag)
    if not fetch(con, f"WITH {chain.v} SELECT 1 FROM v WHERE year(u) >= 9999 LIMIT 1"):
        return None
    return chain.entities(con, "n_far = 0")


def _lifetime_bounds(con, chain, table, life):
    """SQL for the parent's first and last unit, read in the chain's unit (ADR 0024)."""
    types = columns(con, table)
    start, end = life["start"], life.get("end")

    def unit(name, last):
        value = f"p.{quote(name)}"
        if chain.unit == "DATE":
            return f"CAST({value} AS DATE)"
        if types[name] == "DATE" and last:
            return f"CAST({value} AS TIMESTAMP) + INTERVAL 1 DAY - INTERVAL 1 MILLISECOND"
        return f"CAST({value} AS TIMESTAMP)"

    if end is None:
        return unit(start, False), f"CAST(NULL AS {chain.unit})"
    cut = f"CASE WHEN p.{quote(end)} >= p.{quote(start)} THEN {unit(end, True)} END"
    return unit(start, False), cut


def _within_parent(con, chain, rel, life):
    check_link_strings(con, chain.emit, rel)
    ps, pe = _lifetime_bounds(con, chain, rel["to"], life)
    to = ", ".join(f"p.{quote(t)} AS k{i}" for i, t in enumerate(rel["toColumns"]))
    keys = [f"k{i}" for i in range(len(rel["toColumns"]))]
    parents = f"SELECT DISTINCT {to}, {ps} AS ps, {pe} AS pe FROM {quote(rel['to'])} AS p"
    repeated = f"SELECT 1 FROM ({parents}) GROUP BY {', '.join(keys)} HAVING count(*) > 1"
    if fetch(con, repeated):
        raise NotImplementedError("one parent key with two lifetimes")
    fk = ", ".join(f"{quote(f)} AS k{i}" for i, f in enumerate(rel["fromColumns"]))
    on = " AND ".join(f"l.{k} = p.{k}" for k in keys)
    gone = f"coalesce(p.pe <= {chain.until}, FALSE)"
    closed = _last("closed")
    ended = f"({closed})"
    if chain.end.get("mode") == "finalVersion":
        # Under finalVersion the value says that an entity has ended, closed or not.
        ended = f"({_last('marked')})"
    holds = [
        "a.first >= p.ps",
        "(p.pe IS NULL OR (a.latest <= p.pe AND coalesce(a.closed_to <= p.pe, TRUE)))",
        f"(NOT {gone} OR {ended})",
    ]
    if not chain.end:
        holds.append(f"({gone} OR NOT ({closed}))")
    sql = (
        f"WITH {chain.v}, {chain.a}, l AS (SELECT DISTINCT id, {fk} FROM v), "
        f"p AS ({parents}), o AS (SELECT DISTINCT a.id, p.ps IS NOT NULL AS covered, "
        f"CASE WHEN p.ps IS NULL THEN TRUE ELSE {' AND '.join(holds)} END AS holds "
        f"FROM l JOIN a ON a.id = l.id LEFT JOIN p ON {on}) "
        f"SELECT count(*), bool_or(covered), "
        f"CASE WHEN count(*) = 1 THEN bool_and(holds) END FROM o GROUP BY id"
    )
    rows = fetch(con, sql)
    if any(n > 1 for n, _, _ in rows):
        raise NotImplementedError("within_parent: an entity whose versions name different parents")
    return _bounds([ok for _, covered, ok in rows if covered])


def _per_parent(con, contract, child, rel, condition, minimum, entity):
    """((eligible with the minimum, eligible), (other parents with none, other parents)).

    ``entity`` is the SQL of what is counted: the natural key, or the row number.
    """
    check_link_strings(con, child, rel)
    parent = rel["to"]
    keep = "TRUE"
    if condition is not None:
        compiler = Compiler(con, contract, False)
        keep = _predicate(compiler.compile(parse(condition), (parent, "p")))
    keys = [f"k{i}" for i in range(len(rel["toColumns"]))]
    names = ", ".join(keys)
    to = ", ".join(f"p.{quote(t)} AS k{i}" for i, t in enumerate(rel["toColumns"]))
    parents = (
        f"SELECT {names}, bool_or(keep) AS ok, count(*) AS size FROM "
        f"(SELECT {to}, {keep} AS keep FROM {quote(parent)} AS p) GROUP BY {names}"
    )
    missing = " OR ".join(f"{k} IS NULL" for k in keys)
    repeated = "FALSE" if versioned(contract, parent) else "size > 1"
    if fetch(con, f"SELECT 1 FROM ({parents}) WHERE {missing} OR {repeated} LIMIT 1"):
        raise NotImplementedError("a parent key that is NULL or repeats without versions")
    fk = ", ".join(f"{quote(f)} AS k{i}" for i, f in enumerate(rel["fromColumns"]))
    pairs = f"SELECT DISTINCT {entity} AS id, {fk} FROM {quote(child)}"
    on = " AND ".join(f"g.{k} = c.{k}" for k in keys)
    results = []
    # An entity whose versions name two parents: counted for each, or for neither.
    for having in ("", " QUALIFY count(*) OVER (PARTITION BY id) = 1"):
        sql = (
            f"WITH g AS ({parents}), l AS (SELECT * FROM ({pairs}){having}), "
            f"c AS (SELECT {names}, count(*) AS n FROM l GROUP BY {names}) "
            f"SELECT count(*) FILTER (WHERE g.ok AND coalesce(c.n, 0) >= {int(minimum)}), "
            f"count(*) FILTER (WHERE g.ok), "
            f"count(*) FILTER (WHERE NOT g.ok AND c.n IS NULL), "
            f"count(*) FILTER (WHERE NOT g.ok) FROM g LEFT JOIN c ON {on}"
        )
        row = fetch(con, sql)[0]
        results.append((row[:2], row[2:]))
    if results[0] != results[1]:
        raise NotImplementedError("an entity whose versions name different parents")
    return tuple((held, held, total) for held, total in results[0])


def _called(contract, bundle, expose_id, prefix):
    """The line names of one expose; a line the declarations leave open is refused."""
    lines, open_lines = layout_lines(contract, bundle)
    for (expose, name), why in open_lines.items():
        if expose == expose_id and name.startswith(prefix) and name != "history:open_end":
            raise NotImplementedError(f"{name}: {why}")
    return {name for expose, name in lines if expose == expose_id and name.startswith(prefix)}


def _chain(con, contract, namespace, entry):
    """The entry's rows. Whether it keeps to its parent's lifetime is what the entry says, also
    where the line that reads the lifetime is left out for a hidden column."""
    parent = entry.get("parent") or {}
    lifetime = bool(parent) and (
        parent.get("lifetime") is True or within_is_lifetime(contract, namespace, entry)
    )
    return _Chain(con, contract, entry, lifetime)


def ended_but_open(con, contract, bundle, expose_id):
    """The entities ``verify`` passes on ``history:one_current`` and should not (known fault).

    Under ``closeLast``: one open version, the latest, and it carries the end value. The tests add
    this number to the second count's, so the comparison fails once ``verify`` is repaired, and
    this function goes with the fault (test_second_count_gaps.py).
    """
    namespace = namespace_of(bundle)
    entries = [e for e in namespace.get("history") or [] if e["emit"] == expose_id]
    end = (entries[0].get("end") or {}) if entries else {}
    if end.get("mode") != "closeLast" or not end.get("column"):
        return 0
    chain = _chain(con, contract, namespace, entries[0])
    flag = f"{_last('marked')} AND n_open = 1 AND max_open = 1 AND n_max = 1"
    return chain.entities(con, f"coalesce({flag}, FALSE)")[0]


@_under_both_readings
def history_lines(con, contract, bundle, expose_id):
    """The `history:` lines of an emit with a history (ADR 0017 section 14 and amendments)."""
    called = _called(contract, bundle, expose_id, "history:")
    namespace = namespace_of(bundle)
    entries = [e for e in namespace.get("history") or [] if e["emit"] == expose_id]
    if not called or not entries:
        return {}
    entry = entries[0]
    parent = entry.get("parent") or {}
    chain = _chain(con, contract, namespace, entry)
    result = {
        "history:no_gaps_no_overlap": _no_gaps(con, chain),
        "history:one_current": _one_current(con, chain),
    }
    if "history:ended_is_last" in called:
        result["history:ended_is_last"] = _ended_is_last(con, chain)
    opened = _open_end(con, chain)
    if opened is not None:
        result["history:open_end"] = opened
    if not parent:
        return result
    rel = relationship(contract, expose_id, parent["relationship"])
    if "history:within_parent" in called:
        lives = [e for e in namespace.get("lifetimes") or [] if e["emit"] == rel["to"]]
        if len(lives) != 1:
            raise NotImplementedError("parent.lifetime without one lifetimes entry (FLX-3403)")
        result["history:within_parent"] = _within_parent(con, chain, rel, lives[0])
    wanted = {"history:min_children", "history:parent_when"} & called
    if wanted:
        minimum, outside = _per_parent(
            con,
            contract,
            expose_id,
            rel,
            parent.get("parentWhen"),
            parent.get("minChildren", 0),
            chain.natural,
        )
        both = {"history:min_children": minimum, "history:parent_when": outside}
        result.update({name: both[name] for name in wanted})
    return result


@_under_both_readings
def counts_lines(con, contract, bundle, expose_id):
    """The `counts:` lines of each entry of the emit (ADR 0016 section 8)."""
    called = _called(contract, bundle, expose_id, "counts:")
    result = {}
    for entry in namespace_of(bundle).get("counts") or []:
        name = f"counts:{entry['relationship']}."
        asked = {name + "minChildren", name + "parentWhen"} & called
        if entry["emit"] != expose_id or not asked:
            continue
        rel = relationship(contract, expose_id, entry["relationship"])
        minimum, outside = _per_parent(
            con,
            contract,
            expose_id,
            rel,
            entry.get("parentWhen"),
            entry.get("minChildren", 0),
            "_row",
        )
        both = {name + "minChildren": minimum, name + "parentWhen": outside}
        result.update({line: both[line] for line in asked})
    return result
