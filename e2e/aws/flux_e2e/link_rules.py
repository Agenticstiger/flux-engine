# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The rules over a relationship the owner will write into the contract (ADR 0011, step 3).

A store return follows the sale its key names: it keeps the sale's customer on most rows, is
dated a few days to a half year after the sale, takes back at most the quantity sold and is
priced at the sale's price. Each of these is a FLUID SQL/1 rule that reads the sale as
``<relationship>.<column>``, where the relationship is the one the contract declares from the
return to the sale (``tpcds.foreign_keys`` names it). FLUX generates
from such a rule, so :func:`contract_link_invariants` is called by ``owner.write_contract(...,
with_link_rules=True)``, which only ``--link-rules`` asks for. An engine from before step 3 refuses
a rule that reads a linked row (``FLX-6210``).

The return's shipping cost has no rule. A profile publishes a joined-row table for each rule
and expression it is asked for, and the tables that read one child column are checked as one
group (PROFILE-SPEC section 3): the quantity and the amount already read
``sr_return_quantity``, and a third table over it withholds the group's rare classes.

The rules hold on joined rows. A text with a linked column covers the rows on which its
``when`` is TRUE, which is where the linked value is known, and counts as violating every
covered row on which it does not hold, a return's own NULL included (RFC-data-rules.md
section 1.5). Where a rule does not hold on every covered row, the band is a share of the
covered rows' count, rounded up the way a published count is: the violating rows are
counted and rounded up to a multiple of ``ROUND_BASE``, a ``rows`` band and so an integer, since
a contract that declares keys cannot carry a YAML float. A rule that fewer than the owner's
minimum cell of rows or of customers violate is left out, so a band never describes a single
row or a single person.

``counts`` reads records, so it runs only where the data lives, as the step 1 rules do.

Two identifiers can reach SQL here: a table and a column of the rule list below, and the
relationship alias, which is a name from ``tpcds.foreign_keys``. Each is quoted, and the rule
texts are constants.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

from flux_e2e import tpcds
from flux_e2e.rules import ROUND_BASE, _model, _quoted, _rounded_up


def _relationship(table: str, target: str) -> str:
    """The name of the one relationship from *table* to *target* the harness declares."""
    (named,) = [fk.name for fk in tpcds.FOREIGN_KEYS if fk.table == table and fk.target == target]
    return named


#: The relationship from a return to its sale (the composite key ``(item, ticket)``).
SALE = _relationship("store_returns", "store_sales")


@dataclass(frozen=True)
class LinkRule:
    """One contract invariant that reads a linked row.

    A ``derive`` of ``column`` when ``column`` is set and ``generates`` is not, otherwise a
    ``check``; ``generates`` is the column FLUX generates a bounds-form ``check`` into (its
    FLUX setting, which the bundle writes).
    """

    id: str
    table: str
    text: str
    column: Optional[str] = None
    generates: Optional[str] = None
    #: A predicate over the row and its links: the rule covers the rows where it is TRUE.
    when: Optional[str] = None
    #: The column that names the person a row describes, for the distinct-people check.
    person: Optional[str] = None
    #: Whether ``generates`` is a foreign key. No rule determines a foreign key yet (FLX-6210),
    #: so such a bounds form is checked, and the bundle names no column for it.
    foreign: bool = False


#: The step-3 rules of the store star. Their order is the contract's.
LINK_RULES: Tuple[LinkRule, ...] = (
    # A rule that determines a foreign key is not generated yet (FLX-6210), so the copy of the
    # sale's customer is written as a check: the run counts it, and the customer keeps its draw.
    LinkRule(
        "return_customer_of_sale",
        "store_returns",
        f"sr_customer_sk = {SALE}.ss_customer_sk",
        when=f"{SALE}.ss_customer_sk IS NOT NULL",
        person="sr_customer_sk",
    ),
    LinkRule(
        "return_date_after_sale",
        "store_returns",
        f"sr_returned_date_sk >= {SALE}.ss_sold_date_sk + 4 "
        f"AND sr_returned_date_sk <= {SALE}.ss_sold_date_sk + 180",
        generates="sr_returned_date_sk",
        foreign=True,
        when=f"{SALE}.ss_sold_date_sk IS NOT NULL",
        person="sr_customer_sk",
    ),
    LinkRule(
        "return_quantity_within_sale",
        "store_returns",
        f"sr_return_quantity >= 1 AND sr_return_quantity <= {SALE}.ss_quantity",
        generates="sr_return_quantity",
        when=f"{SALE}.ss_quantity IS NOT NULL",
        person="sr_customer_sk",
    ),
    LinkRule(
        "return_amount_at_sale_price",
        "store_returns",
        f"ROUND(sr_return_quantity * {SALE}.ss_sales_price, 2)",
        column="sr_return_amt",
        when=f"sr_return_quantity IS NOT NULL AND {SALE}.ss_sales_price IS NOT NULL",
        person="sr_customer_sk",
    ),
)

#: The bins of the lag from a sale to its return, in days, inside the date rule's own bounds:
#: few and wide, so each holds the minimum cell at the harness's scales.
LAG_BINS = (4, 60, 120, 181)


def columns_read(text: str) -> List[Tuple[Optional[str], str]]:
    """The ``(relationship, column)`` pairs one FLUID SQL/1 text reads, by its syntax tree."""
    from fluid_build.fluid_sql import parse, walk
    from fluid_build.fluid_sql._nodes import Column

    return [(n.relationship, n.name) for n in walk(parse(text)) if isinstance(n, Column)]


def _names(rule: LinkRule) -> List[Tuple[Optional[str], str]]:
    """The ``(relationship, column)`` pairs the rule's texts read, by their syntax tree."""
    found: List[Tuple[Optional[str], str]] = []
    for text in (rule.text, rule.when):
        if text is not None:
            found += columns_read(text)
    return found


def _links_of(table: str) -> Dict[str, "tpcds.ForeignKey"]:
    return {fk.name: fk for fk in tpcds.FOREIGN_KEYS if fk.table == table}


def _model_with_links(
    table: str, schemas: Mapping[str, Sequence[Mapping[str, Any]]], relationships: Sequence[str]
) -> Any:
    """The expose and the targets of the relationships a rule reads, as the checker sees them."""
    from fluid_build.fluid_sql import Link

    model = _model(table, schemas[table])
    links = _links_of(table)
    for name in relationships:
        fk = links[name]
        model.links[name] = Link(name, _model(fk.target, schemas[fk.target]), fk.target)
    return model


def applies(table: str, schemas: Mapping[str, Sequence[Mapping[str, Any]]], rule: LinkRule) -> bool:
    """Whether the expose and the targets it reads have every column the rule names."""
    links = _links_of(table)
    own = {entry["name"] for entry in schemas.get(table, ())}
    needed = list(_names(rule)) + [(None, name) for name in (rule.column, rule.generates) if name]
    for relationship, name in needed:
        if relationship is None:
            if name not in own:
                return False
            continue
        fk = links.get(relationship)
        if fk is None or name not in {e["name"] for e in schemas.get(fk.target, ())}:
            return False
    return True


def link_column_sql(relationships: Sequence[str]) -> Any:
    """A ``column_sql`` for ``render_duckdb``: ``t`` is the row, each relationship its own alias.

    A name that no joined relationship carries is refused, never read from another table.
    """
    joined = set(relationships)

    def column(relationship: Optional[str], name: str) -> str:
        if relationship is None:
            return "t." + _quoted(name)
        if relationship not in joined:
            raise ValueError(f"{relationship!r} is not a relationship this rule joins")
        return _quoted(relationship) + "." + _quoted(name)

    return column


def _joins(table: str, relationships: Sequence[str]) -> str:
    """One ``LEFT JOIN`` per relationship, aliased by its name, so an orphan reads NULLs."""
    links = _links_of(table)
    clauses = []
    for name in relationships:
        fk = links[name]
        on = " AND ".join(
            f"t.{_quoted(a)} = {_quoted(name)}.{_quoted(b)}"
            for a, b in zip(fk.columns, fk.target_columns, strict=True)
        )
        clauses.append(f"LEFT JOIN {_quoted(fk.target)} {_quoted(name)} ON {on}")
    return " ".join(clauses)


def counts(
    con: Any, table: str, schemas: Mapping[str, Sequence[Mapping[str, Any]]], rule: LinkRule
) -> Tuple[int, int, int]:
    """``(covered, violating, people)`` for *rule* on *table*, as RFC-data-rules.md counts them.

    ``covered`` is the rows where ``when`` is TRUE (every row without one), ``violating`` those
    of them on which a ``derive`` column is DISTINCT FROM its value, or a ``check`` is not TRUE,
    and ``people`` the distinct values of the rule's ``person`` column among them. forge-cli
    checks both texts against the contract's own types first, so a rule that does not fit its
    column, or reads a column the expose lacks, fails here.
    """
    relationships, covered, violates = row_sql(table, schemas, rule)
    people = f"count(DISTINCT t.{_quoted(rule.person)})" if rule.person else "0"
    row = con.execute(
        f"SELECT count(*) FILTER (WHERE {covered}), "
        f"count(*) FILTER (WHERE {covered} AND {violates}), "
        f"{people} FILTER (WHERE {covered} AND {violates}) "
        f"FROM {_quoted(table)} t {_joins(table, relationships)}"
    ).fetchone()
    return int(row[0]), int(row[1]), int(row[2])


def row_sql(
    table: str, schemas: Mapping[str, Sequence[Mapping[str, Any]]], rule: LinkRule
) -> Tuple[List[str], str, str]:
    """``(relationships, covered, violates)``: the SQL of one rule over a row and its links.

    ``t`` is the row and each relationship its own alias, joined by :func:`_joins`. ``covered``
    is TRUE where the rule's ``when`` is, and ``violates`` where a ``derive`` column is
    DISTINCT FROM its value or a ``check`` is not TRUE. Neither is ever NULL.
    """
    from fluid_build.fluid_sql import PREDICATE, VALUE, check, parse, render_duckdb

    relationships = sorted({rel for rel, _ in _names(rule) if rel is not None})
    model = _model_with_links(table, schemas, relationships)
    column_sql = link_column_sql(relationships)
    if rule.when is None:
        covered = "TRUE"
    else:
        when = parse(rule.when)
        covered = render_duckdb(when, check(when, model, PREDICATE), column_sql, predicate=True)
    node = parse(rule.text)
    if rule.column is not None and rule.generates is None:
        checked = check(node, model, VALUE, derive=model.columns[rule.column])
        value = render_duckdb(node, checked, column_sql)
        violates = f"t.{_quoted(rule.column)} IS DISTINCT FROM ({value})"
    else:
        checked = check(node, model, PREDICATE)
        violates = "NOT (" + render_duckdb(node, checked, column_sql, predicate=True) + ")"
    return relationships, covered, violates


def contract_link_invariants(
    con: Any,
    table: str,
    schemas: Mapping[str, Sequence[Mapping[str, Any]]],
    *,
    minimum_cell: int,
) -> List[Dict[str, Any]]:
    """The invariants over a relationship the owner writes for *table*, with their bands.

    A rule is left out when the expose or a target lacks a column it names, when no row is
    covered, and when between 1 and ``minimum_cell - 1`` rows, or that many customers, violate
    it. A rule every covered row holds carries no band.
    """
    invariants: List[Dict[str, Any]] = []
    for rule in LINK_RULES:
        if rule.table != table or not applies(table, schemas, rule):
            continue
        covered, violating, people = counts(con, table, schemas, rule)
        if not covered:
            continue
        if 0 < violating < minimum_cell or (violating and rule.person and people < minimum_cell):
            continue
        entry: Dict[str, Any] = {"id": rule.id}
        if rule.column is not None and rule.generates is None:
            entry["derive"] = rule.column
            entry["expr"] = rule.text
        else:
            entry["check"] = rule.text
        if rule.when is not None:
            entry["when"] = rule.when
        if violating:
            entry["mustBeLessOrEqualTo"] = _rounded_up(violating)
            entry["unit"] = "rows"
        invariants.append(entry)
    return invariants


def generates_settings(invariants: Sequence[Mapping[str, Any]]) -> Dict[str, Dict[str, str]]:
    """The FLUX setting of each written bounds-form rule: the column it generates.

    The bundle writes these under the emit's ``invariants``, for the rules the contract carries.
    """
    written = {entry["id"] for entry in invariants}
    return {
        rule.id: {"generates": rule.generates}
        for rule in LINK_RULES
        if rule.generates is not None and not rule.foreign and rule.id in written
    }


def lag_counts(con: Any) -> List[int]:
    """Joined returns by the days from the sale to the return, one count per bin of ``LAG_BINS``.

    The last bin holds its upper edge, as a ``marginalHistogram``'s does, and a return outside
    the bins, or one whose date or whose sale's date is NULL, is counted in none.
    """
    fk = _links_of("store_returns")[SALE]
    on = " AND ".join(
        f"r.{_quoted(a)} = s.{_quoted(b)}"
        for a, b in zip(fk.columns, fk.target_columns, strict=True)
    )
    lag = "r.sr_returned_date_sk - s.ss_sold_date_sk"
    cases = []
    for index, (low, high) in enumerate(zip(LAG_BINS[:-1], LAG_BINS[1:], strict=True)):
        last = index == len(LAG_BINS) - 2
        cases.append(
            f"count(*) FILTER (WHERE {lag} >= {low} AND {lag} {'<=' if last else '<'} {high})"
        )
    row = con.execute(
        f"SELECT {', '.join(cases)} FROM store_returns r JOIN store_sales s ON {on}"
    ).fetchone()
    return [int(value) for value in row]


def side_counts(con: Any, schemas: Mapping[str, Sequence[Mapping[str, Any]]]) -> Dict[str, Any]:
    """What a hand comparison reads on one side: each rule's counts and the lag's bins.

    *con* holds ``store_returns`` and ``store_sales`` under those names, a source's tables or
    views over a run's generated Parquet, and the counts stay with the run.
    """
    found: Dict[str, Any] = {}
    for rule in LINK_RULES:
        if applies(rule.table, schemas, rule):
            covered, violating, people = counts(con, rule.table, schemas, rule)
            found[rule.id] = {"covered": covered, "violating": violating, "people": people}
    return {"rules": found, "lag": {"bins": list(LAG_BINS), "counts": lag_counts(con)}}


__all__ = [
    "LAG_BINS",
    "LINK_RULES",
    "ROUND_BASE",
    "SALE",
    "LinkRule",
    "applies",
    "columns_read",
    "contract_link_invariants",
    "counts",
    "generates_settings",
    "lag_counts",
    "link_column_sql",
    "row_sql",
    "side_counts",
]
