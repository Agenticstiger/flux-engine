# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0
"""Referential integrity of declared relationships and declared keys, as (held, total).

The checks follow SCORECARD-SPEC section 3 ("A relationship") and the amendment of ADR 0018
on declared keys. A check that does not apply to a relationship returns None.
"""

from .sql_rows import (
    check_link_strings,
    expose_of,
    fetch,
    quote,
    relationship,
    relationships,
    versioned,
)


def _rel(contract, child, rel):
    return relationship(contract, child, rel) if isinstance(rel, str) else rel


def _present(names, alias):
    return " AND ".join(f"{alias}.{quote(n)} IS NOT NULL" for n in names)


def _on(rel):
    return " AND ".join(
        f"p.{quote(t)} = c.{quote(f)}"
        for f, t in zip(rel["fromColumns"], rel["toColumns"], strict=True)
    )


def found(con, contract, child, rel):
    """Child keys with every column present that are a key of the parent."""
    rel = _rel(contract, child, rel)
    check_link_strings(con, child, rel)
    sql = (
        f"SELECT count(*) FILTER (WHERE EXISTS (SELECT 1 FROM {quote(rel['to'])} AS p "
        f"WHERE {_on(rel)})), count(*) FROM {quote(child)} AS c "
        f"WHERE {_present(rel['fromColumns'], 'c')}"
    )
    return tuple(fetch(con, sql)[0])


def _repeats(con, table, names):
    """(rows with the whole key present, whether any key among them repeats)."""
    keys = ", ".join(f"t.{quote(n)}" for n in names)
    sql = (
        f"SELECT coalesce(sum(size), 0), coalesce(max(size), 0) FROM (SELECT count(*) AS size "
        f"FROM {quote(table)} AS t WHERE {_present(names, 't')} GROUP BY {keys})"
    )
    total, largest = fetch(con, sql)[0]
    return int(total), largest > 1


def unique(con, contract, child, rel):
    """The parent's keys are distinct; not counted for a versioned parent."""
    rel = _rel(contract, child, rel)
    if versioned(contract, rel["to"]):
        return None
    total, repeats = _repeats(con, rel["to"], rel["toColumns"])
    if repeats:
        raise NotImplementedError(f"the held count of a repeated parent key, total {total}")
    return total, total


def nulls(con, contract, child, rel):
    """Under an inner join, the child rows without a NULL in their key."""
    rel = _rel(contract, child, rel)
    if rel.get("joinType", "left") != "inner":
        return None
    sql = (
        f"SELECT count(*) FILTER (WHERE {_present(rel['fromColumns'], 'c')}), count(*) "
        f"FROM {quote(child)} AS c"
    )
    return tuple(fetch(con, sql)[0])


def one_to_one(con, contract, child, rel):
    """Parent keys that have a child, and how many of them have exactly one."""
    rel = _rel(contract, child, rel)
    if rel["cardinality"] != "one_to_one":
        return None
    check_link_strings(con, child, rel)
    keys = ", ".join(f"c.{quote(n)}" for n in rel["fromColumns"])
    sql = (
        f"SELECT count(*) FILTER (WHERE size = 1), count(*) FROM (SELECT count(*) AS size "
        f"FROM {quote(child)} AS c WHERE EXISTS (SELECT 1 FROM {quote(rel['to'])} AS p "
        f"WHERE {_on(rel)}) GROUP BY {keys})"
    )
    return tuple(fetch(con, sql)[0])


def relationship_checks(con, contract, child, rel):
    """The checks that apply, and apart from them the reason for each one not counted."""
    counted, open_checks = {}, {}
    for name, function in (
        ("found", found),
        ("unique", unique),
        ("nulls", nulls),
        ("oneToOne", one_to_one),
    ):
        try:
            result = function(con, contract, child, rel)
        except NotImplementedError as exc:
            open_checks[name] = str(exc)
            continue
        if result is not None:
            counted[name] = result
    return counted, open_checks


def _key_column(entity):
    column = str(entity.get("expr") or entity["name"])
    return (column,)


def unique_key_sets(contract):
    """Each (expose id, sorted key columns) the contract keeps unique over all rows."""
    sets = set()
    for expose in contract["exposes"]:
        expose_id = expose["exposeId"]
        for entity in (expose.get("semantics") or {}).get("entities") or []:
            if entity["type"] in ("primary", "unique"):
                sets.add((expose_id, _key_column(entity)))
        for rel in relationships(contract, expose_id):
            expose_of(contract, rel["to"])
            if not versioned(contract, rel["to"]):
                sets.add((rel["to"], tuple(sorted(rel["toColumns"]))))
            # Versions of a row repeat its key, so it is not unique over all of them.
            if rel["cardinality"] == "one_to_one" and not versioned(contract, expose_id):
                sets.add((expose_id, tuple(sorted(rel["fromColumns"]))))
    return sets


def unique_key(con, expose_id, names):
    """(1, 1) when no key of the column set repeats among rows without a NULL, else (0, 1)."""
    _, repeats = _repeats(con, expose_id, names)
    return (0 if repeats else 1), 1
