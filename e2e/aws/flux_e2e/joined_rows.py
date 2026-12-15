# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The owner's statistics over the rows of a return that joins its sale (profile format 1-8-0).

``fluid profile`` does not yet publish a relationship's joined-row statistics, so with
``--link-rules`` the owner adds them to the profile it has joined. For the relationship from
``store_returns`` to ``store_sales`` the document then holds one rule table for each link rule
the contract carries (``levelHistogram/1`` over ``["false", "true"]``: the covered joined rows
that violate the rule and that hold it, counted as :func:`flux_e2e.link_rules.counts` counts
them) and one expression, the days from the sale to the return (``marginalHistogram/1`` over
:data:`flux_e2e.link_rules.LAG_BINS`).

Every table of the child goes through one call of
``flux_stats.relationship_tables.check_relationships`` (PROFILE-SPEC section 3), so one
failing set withholds every table, each written ``C``. The tables are counts released without
noise, which leave the owner only by its explicit choice: ``--link-rules`` is that choice, so
the run's call passes ``without_noise=True`` and the document records it (``withoutNoise``,
section 3a). :func:`decide` withholds every table unless it is told the choice.
The minimum cell, the rounding and whether zeros are disclosive are the document's own
disclosure rule, the one ``fluid profile`` applied to every other count.

The check is handed what the owner knows of every return row, never a value (the module
docstring of ``relationship_tables``):

* ``joins``: whether the sale exists;
* ``statuses``: the cell the row is counted in, or why it is left out of a table;
* ``facets``: per table and per column it reads, ``None`` for a NULL or ``"known"``, since the
  harness declares no partition on any column;
* ``keys``: the same, for the return's key columns;
* ``units``: the return's customer.

Rows are grouped in DuckDB by those facts and the customer, so the check reads one row per
group, repeated by its count. A return's sale rows are handed over too, since each sale joins
at most one return (the check then holds the sales' classes to the threshold).

``structural`` names the classes the declarations rule out, and nothing else. A rule with no
``when`` never leaves a joined row uncovered. A rule with one covers a row exactly when every
column it names is known. A rule's NULL operand leaves a check or a derive unmet, so a row
that holds it has its columns known. An expression leaves a row out for its first NULL
operand, and counts, or places outside its bins, only a row whose operands are known. Nothing
is said of a joined row's key, which the check handles, and nothing of how a rule's bounds sit
against the bins of an expression over the same values: a class that only the data leaves
empty is a zero the check protects.

``flux_stats`` here is this checkout's. The harness's lock holds the release that
``data-product-forge`` pins, which has no joined-row check, so the module is imported from the
checkout's source (:func:`checkout_flux_stats`).
"""

from __future__ import annotations

import dataclasses
import importlib
import inspect
import itertools
import json
import re
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import (
    Any,
    Callable,
    Dict,
    FrozenSet,
    Iterable,
    Iterator,
    List,
    Mapping,
    Optional,
    Sequence,
    Tuple,
)

from flux_e2e import link_rules, owner
from flux_e2e.rules import _quoted

#: The checkout this harness sits in, and its flux-stats source.
REPO = Path(__file__).resolve().parents[3]
CHECKOUT_SRC = REPO / "packages" / "flux-stats" / "src"

CHILD = "store_returns"
PARENT = "store_sales"
RELATIONSHIP = link_rules.SALE
#: The column that names the person a return describes: the unit of the child's cells.
UNIT_COLUMN = "sr_customer_sk"
#: The class of a column's value that is not NULL, where no partition is declared.
KNOWN = "known"
#: The statistic's levels for a rule, the joined rows that violate it and that hold it.
LEVELS = ["false", "true"]
WITHOUT_NOISE = ["joinedRows"]

#: A column of the child (``"child"``) or of the parent (``"parent"``), by name.
Ref = Tuple[str, str]

_WHEN = re.compile(r"[\w.\"]+ IS NOT NULL( AND [\w.\"]+ IS NOT NULL)*")


def checkout_flux_stats() -> Any:
    """Import ``flux_stats`` from this checkout, once, whatever the environment holds."""
    loaded = sys.modules.get("flux_stats")
    if loaded is None or not str(getattr(loaded, "__file__", "")).startswith(str(CHECKOUT_SRC)):
        for name in [n for n in sys.modules if n == "flux_stats" or n.startswith("flux_stats.")]:
            del sys.modules[name]
        sys.path.insert(0, str(CHECKOUT_SRC))
        importlib.invalidate_caches()
    return importlib.import_module("flux_stats")


def current_check_module() -> Any:
    """The checkout's ``flux_stats.relationship_tables``."""
    checkout_flux_stats()
    return importlib.import_module("flux_stats.relationship_tables")


# ---- the tables ---------------------------------------------------------------------------


@dataclass(frozen=True)
class TableSpec:
    """One rule's or one expression's table of the relationship, as the check is told of it."""

    key: str
    cells: int
    reads: Tuple[Ref, ...]
    reasons: FrozenSet[str]
    rule: Optional[link_rules.LinkRule] = None
    #: An expression: its child and its parent operand.
    operands: Optional[Tuple[Ref, Ref]] = None
    #: A rule's ``when`` covers a row exactly when all of these are known.
    covered_needs: Tuple[Ref, ...] = ()
    #: A row holds the rule only if these are known.
    holds_needs: Tuple[Ref, ...] = ()

    @property
    def name(self) -> str:
        return self.rule.id if self.rule is not None else "lag"


def _ref(relationship: Optional[str], name: str) -> Ref:
    if relationship is None:
        return ("child", name)
    if relationship != RELATIONSHIP:
        raise ValueError(f"{relationship!r} is not the relationship these tables count")
    return ("parent", name)


def _refs(pairs: Iterable[Tuple[Optional[str], str]]) -> Tuple[Ref, ...]:
    return tuple(dict.fromkeys(_ref(rel, name) for rel, name in pairs))


def table_specs(written: Iterable[str]) -> List[TableSpec]:
    """The tables of the relationship: a rule table for each written link rule, then the lag."""
    named = set(written)
    specs: List[TableSpec] = []
    for rule in link_rules.LINK_RULES:
        if rule.id not in named or rule.table != CHILD:
            continue
        derived = rule.column is not None and rule.generates is None
        reads = _refs([*link_rules._names(rule), *([(None, rule.column)] if rule.column else [])])
        needs: Tuple[Ref, ...] = ()
        if rule.when is not None:
            if not _WHEN.fullmatch(rule.when):
                raise ValueError(f"rule {rule.id!r} has a when that is not a list of NOT NULLs")
            needs = _refs(link_rules.columns_read(rule.when))
        holds = (
            (("child", rule.column),)
            if derived and rule.column
            else tuple(
                ref for ref in _refs(link_rules.columns_read(rule.text)) if ref[0] == "child"
            )
        )
        specs.append(
            TableSpec(
                key=f"{RELATIONSHIP}/rule:{rule.id}",
                cells=2,
                reads=reads,
                reasons=frozenset({"not covered"}) if rule.when is not None else frozenset(),
                rule=rule,
                covered_needs=needs,
                holds_needs=holds,
            )
        )
    child, parent = ("child", "sr_returned_date_sk"), ("parent", "ss_sold_date_sk")
    specs.append(
        TableSpec(
            key=f"{RELATIONSHIP}/expression:difference({child[1]},{parent[1]})",
            cells=len(link_rules.LAG_BINS) - 1,
            reads=(child, parent),
            reasons=frozenset(
                {"child operand null", "parent operand null", "below the bins", "above the bins"}
            ),
            operands=(child, parent),
        )
    )
    return specs


def written_rules(contract: Path) -> List[str]:
    """The ids of the link rules the contract carries on the child."""
    import yaml

    document = yaml.safe_load(contract.read_text(encoding="utf-8"))
    ids = {rule.id for rule in link_rules.LINK_RULES}
    for expose in document.get("exposes", ()):
        if expose.get("exposeId") == CHILD:
            invariants = (expose.get("contract") or {}).get("invariants") or ()
            return [entry["id"] for entry in invariants if entry.get("id") in ids]
    return []


# ---- the facts of every row -----------------------------------------------------------------


def _foreign_key() -> Any:
    return link_rules._links_of(CHILD)[RELATIONSHIP]


def _ref_sql(ref: Ref) -> str:
    kind, name = ref
    return f"t.{_quoted(name)}" if kind == "child" else f"{_quoted(RELATIONSHIP)}.{_quoted(name)}"


def _status_sql(
    spec: TableSpec, joined: str, schemas: Mapping[str, Sequence[Mapping[str, Any]]]
) -> str:
    """The SQL of a row's status in one table: ``cN`` for a cell, else the reason."""
    if spec.rule is not None:
        _, covered, violates = link_rules.row_sql(CHILD, schemas, spec.rule)
        return (
            f"CASE WHEN NOT {joined} THEN 'no parent' WHEN NOT ({covered}) THEN 'not covered' "
            f"WHEN {violates} THEN 'c0' ELSE 'c1' END"
        )
    assert spec.operands is not None
    child, parent = (_ref_sql(ref) for ref in spec.operands)
    lag = f"({child} - {parent})"
    bins = link_rules.LAG_BINS
    cells = "".join(f"WHEN {lag} < {edge} THEN 'c{i}' " for i, edge in enumerate(bins[1:-1]))
    return (
        f"CASE WHEN NOT {joined} THEN 'no parent' WHEN {child} IS NULL THEN 'child operand null' "
        f"WHEN {parent} IS NULL THEN 'parent operand null' "
        f"WHEN {lag} < {bins[0]} THEN 'below the bins' WHEN {lag} > {bins[-1]} THEN 'above the bins' "
        f"{cells}ELSE 'c{len(bins) - 2}' END"
    )


def _status(raw: str) -> Any:
    return int(raw[1:]) if re.fullmatch(r"c\d+", raw) else raw


class Facts:
    """What the check is told of the child's rows and the parent's, from one database.

    ``con`` holds ``store_returns`` and ``store_sales`` under those names.
    """

    def __init__(
        self,
        con: Any,
        schemas: Mapping[str, Sequence[Mapping[str, Any]]],
        specs: Sequence[TableSpec],
    ) -> None:
        self.con, self.schemas, self.specs = con, schemas, list(specs)
        fk = _foreign_key()
        self.key_columns = fk.columns
        self.join = (fk.target, tuple(zip(fk.columns, fk.target_columns, strict=True)))
        self.refs: List[Ref] = list(
            dict.fromkeys(
                [("child", name) for name in fk.columns]
                + [ref for spec in self.specs for ref in spec.reads]
            )
        )
        self.parent_refs = [ref for ref in self.refs if ref[0] == "parent"]

    # -- labels --

    def label(self, rt: Any, ref: Ref) -> str:
        kind, name = ref
        if kind == "child":
            return _call(rt, "child_label", lambda c: f"child:{c}", name)
        join = (
            _construct(rt, "Join", to=self.join[0], keys=self.join[1])
            if hasattr(rt, "Join")
            else None
        )
        return _call(rt, "parent_label", lambda j, c: f"parent:{PARENT}:{c}", join, name)

    def key_labels(self, rt: Any) -> Tuple[str, ...]:
        return tuple(self.label(rt, ("child", name)) for name in self.key_columns)

    def table(self, rt: Any, spec: TableSpec) -> Any:
        return _construct(
            rt,
            "RelationshipTable",
            key=spec.key,
            relationship=0,
            cells=spec.cells,
            reads=frozenset(self.label(rt, ref) for ref in spec.reads),
            reasons=spec.reasons,
        )

    def _order(self, rt: Any, spec: TableSpec) -> List[Ref]:
        """The table's columns in the order of ``sorted(table.reads)``."""
        return [ref for _, ref in sorted((self.label(rt, ref), ref) for ref in spec.reads)]

    # -- the rows --

    def child_rows(self, rt: Any) -> Iterator[Any]:
        """Every row of the child, grouped by what the check is told of it."""
        fk = _foreign_key()
        joined = f"({_quoted(RELATIONSHIP)}.{_quoted(fk.target_columns[0])} IS NOT NULL)"
        select = [f"{joined} AS joined"]
        select += [f"{_status_sql(spec, joined, self.schemas)}" for spec in self.specs]
        select += [f"({_ref_sql(ref)} IS NOT NULL)" for ref in self.refs]
        select += [f"t.{_quoted(UNIT_COLUMN)}", "count(*)"]
        fields = ", ".join(select)
        sql = (
            f"SELECT {fields} FROM {_quoted(CHILD)} t {link_rules._joins(CHILD, [RELATIONSHIP])} "
            "GROUP BY ALL"
        )
        orders = [self._order(rt, spec) for spec in self.specs]
        for record in self.con.execute(sql).fetchall():
            joins = bool(record[0])
            statuses = tuple(_status(raw) for raw in record[1 : 1 + len(self.specs)])
            known = dict(zip(self.refs, record[1 + len(self.specs) : -2], strict=True))
            row = _construct(
                rt,
                "ChildRow",
                joins=(joins,),
                statuses=statuses,
                facets=tuple(
                    tuple(KNOWN if known[ref] else None for ref in order) for order in orders
                ),
                keys=(tuple(KNOWN if known[("child", n)] else None for n in self.key_columns),),
                units=(record[-2],),
            )
            yield from itertools.repeat(row, int(record[-1]))

    def parent_rows(self, rt: Any) -> Iterator[Any]:
        """Every sale, with whether a return joins it and its classes, when each joins at most one."""
        if not hasattr(rt, "ParentRow") or not self._each_sale_joins_one_return():
            return
        fk = _foreign_key()
        order = sorted((self.label(rt, ref), ref) for ref in self.parent_refs)
        on = " AND ".join(
            f"c.{_quoted(a)} = p.{_quoted(b)}"
            for a, b in zip(fk.columns, fk.target_columns, strict=True)
        )
        flags = "".join(f", (p.{_quoted(ref[1])} IS NOT NULL)" for _, ref in order)
        sql = (
            f"SELECT (c.{_quoted(fk.columns[0])} IS NOT NULL){flags}, count(*) "
            f"FROM {_quoted(PARENT)} p LEFT JOIN {_quoted(CHILD)} c ON {on} GROUP BY ALL"
        )
        for record in self.con.execute(sql).fetchall():
            row = _construct(
                rt,
                "ParentRow",
                relationship=0,
                has_child=bool(record[0]),
                facets=tuple(KNOWN if flag else None for flag in record[1:-1]),
            )
            yield from itertools.repeat(row, int(record[-1]))

    def _each_sale_joins_one_return(self) -> bool:
        keys = ", ".join(_quoted(name) for name in self.key_columns)
        (most,) = self.con.execute(
            f"SELECT coalesce(max(n), 0) FROM (SELECT count(*) AS n FROM {_quoted(CHILD)} "
            f"WHERE {' AND '.join(_quoted(n) + ' IS NOT NULL' for n in self.key_columns)} "
            f"GROUP BY {keys})"
        ).fetchone()
        return int(most) <= 1

    def parent_domains(self, rt: Any) -> Dict[str, List[Any]]:
        """Each parent column's classes the parent's own counts show: known, and NULL where it holds one."""
        domains: Dict[str, List[Any]] = {}
        for ref in self.parent_refs:
            known, total = self.con.execute(
                f"SELECT count({_quoted(ref[1])}), count(*) FROM {_quoted(PARENT)}"
            ).fetchone()
            domain: List[Any] = [KNOWN] if known else []
            if known < total:
                domain.append(None)
            domains[self.label(rt, ref)] = domain
        return domains

    # -- what the declarations rule out --

    def structural(self, rt: Any) -> Callable[..., bool]:
        """The classes the declarations rule out, as the check asks for them (module docstring)."""
        no_parent = getattr(rt, "NO_PARENT", "no parent")

        def structural(members: Tuple[int, ...], statuses: Tuple[Any, ...], joins, columns) -> bool:
            def class_of(ref: Ref) -> Any:
                label = self.label(rt, ref)
                key = label if ref[0] == "child" else (0, label)
                return columns.get(key, _MISSING)

            for member, status in zip(members, statuses, strict=True):
                spec = self.specs[member]
                if status == no_parent:
                    continue
                if spec.rule is not None:
                    needs = [class_of(ref) for ref in spec.covered_needs]
                    if status == "not covered":
                        if spec.rule.when is None:
                            return True
                        if needs and all(n is not _MISSING and n is not None for n in needs):
                            return True
                        continue
                    if any(n is None for n in needs):
                        return True
                    if status == 1 and any(class_of(ref) is None for ref in spec.holds_needs):
                        return True
                    continue
                assert spec.operands is not None
                child, parent = (class_of(ref) for ref in spec.operands)
                if status == "child operand null":
                    if child is not _MISSING and child is not None:
                        return True
                elif status == "parent operand null":
                    if child is None or (parent is not _MISSING and parent is not None):
                        return True
                elif child is None or parent is None:
                    return True
            return False

        return structural


_MISSING = object()


def _construct(module: Any, name: str, **fields: Any) -> Any:
    """``module.<name>(**fields)``, with only the fields its dataclass has."""
    cls = getattr(module, name)
    known = {field.name for field in dataclasses.fields(cls)}
    return cls(**{key: value for key, value in fields.items() if key in known})


def _call(module: Any, name: str, fallback: Callable[..., Any], *args: Any) -> Any:
    return getattr(module, name, fallback)(*args)


# ---- the decision ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Disclosure:
    """The disclosure rule the profile applied to every other count."""

    name: str
    minimum_cell: int
    rounding_base: int
    zeros_disclosive: bool

    def round_count(self, count: int) -> int:
        """The nearest multiple of the base, a tie to the even multiple, as the profiler rounds."""
        quotient, remainder = divmod(count, self.rounding_base)
        if 2 * remainder > self.rounding_base or (
            2 * remainder == self.rounding_base and quotient % 2 == 1
        ):
            quotient += 1
        return quotient * self.rounding_base


def disclosure_of(document: Mapping[str, Any]) -> Disclosure:
    """The one disclosure rule of a profile document, with the harness's own for a gap."""
    rules = document.get("disclosureRules") or {}
    if len(rules) != 1:
        raise ValueError("the profile does not name exactly one disclosure rule")
    ((name, rule),) = rules.items()
    return Disclosure(
        name=name,
        minimum_cell=int(rule.get("minimumCell", owner.MINIMUM_CELL)),
        rounding_base=int(rule.get("roundingBase", 5)),
        zeros_disclosive=bool(rule.get("zerosDisclosive", True)),
    )


@dataclass(frozen=True)
class Outcome:
    """The call's decision and the tables it was made over."""

    published: bool
    reason: str
    rounded: Tuple[Tuple[int, ...], ...]
    specs: Tuple[TableSpec, ...]
    #: Child rows the check read.
    rows: int


def decide(
    con: Any,
    schemas: Mapping[str, Sequence[Mapping[str, Any]]],
    written: Iterable[str],
    disclosure: Disclosure,
    *,
    module: Any = None,
    without_noise: bool = False,
) -> Outcome:
    """One call of ``check_relationships`` over every table of the child.

    *without_noise* is the owner's explicit choice to release the tables as exact counts; without
    it every table is withheld, as the check itself withholds them.

    *module* is a ``relationship_tables`` module, the checkout's by default. An older one that
    lacks a keyword (``keys``, ``parent_domains``, ``without_noise``) or a field is called
    without it.
    """
    rt = module if module is not None else current_check_module()
    specs = table_specs(written)
    facts = Facts(con, schemas, specs)
    tables = [facts.table(rt, spec) for spec in specs]
    count = [0]

    def rows() -> Iterator[Any]:
        for row in facts.child_rows(rt):
            count[0] += 1
            yield row

    wanted: Dict[str, Any] = {
        "relationships": 1,
        "minimum_cell": disclosure.minimum_cell,
        "zeros_disclosive": disclosure.zeros_disclosive,
        "round_count": disclosure.round_count,
        "unit_kinds": [_construct(rt, "UnitKind")] if hasattr(rt, "UnitKind") else [],
        "parents": facts.parent_rows(rt),
        "structural": facts.structural(rt),
        "keys": [facts.key_labels(rt)],
        "parent_domains": facts.parent_domains(rt),
        "without_noise": without_noise,
    }
    accepted = inspect.signature(rt.check_relationships).parameters
    decision = rt.check_relationships(
        tables, rows(), **{key: value for key, value in wanted.items() if key in accepted}
    )
    return Outcome(
        published=bool(decision.published),
        reason=str(decision.reason),
        rounded=tuple(tuple(cells) for cells in decision.rounded),
        specs=tuple(specs),
        rows=count[0],
    )


# ---- the document ---------------------------------------------------------------------------


def _band(rows: int, disclosure: Disclosure) -> Dict[str, int]:
    """The band the records behind a statistic lie in: the child's rounded row count, as written."""
    rounded, half = disclosure.round_count(rows), disclosure.rounding_base // 2
    return {"min": max(rounded - half, 0), "max": rounded + half}


def relationship_entry(outcome: Outcome, disclosure: Disclosure) -> Dict[str, Any]:
    """The profile's ``relationships`` entry for the decision: published counts, or every table ``C``."""
    fk = _foreign_key()
    sample = _band(outcome.rows, disclosure)

    def statistic(position: int, shape: Dict[str, Any]) -> Dict[str, Any]:
        if outcome.published:
            cells = list(outcome.rounded[position])
            counts = {"k": sum(cells), shape.pop("counts"): cells, "status": "F"}
        else:
            shape.pop("counts")
            counts = {"status": "C"}
        return {
            **shape,
            "sampleSize": dict(sample),
            "disclosure": disclosure.name,
            "groups": [{"group": "", **counts}],
        }

    rules: List[Dict[str, Any]] = []
    expressions: List[Dict[str, Any]] = []
    for position, spec in enumerate(outcome.specs):
        if spec.rule is not None:
            shape = {
                "definition": "levelHistogram/1",
                "levels": list(LEVELS),
                "counts": "levelCounts",
            }
            rules.append({"rule": spec.rule.id, "statistics": [statistic(position, shape)]})
        else:
            assert spec.operands is not None
            shape = {
                "definition": "marginalHistogram/1",
                "bins": [str(edge) for edge in link_rules.LAG_BINS],
                "counts": "binCounts",
            }
            expressions.append(
                {
                    "expression": {
                        "difference": {"column": spec.operands[0][1], "parent": spec.operands[1][1]}
                    },
                    "statistics": [statistic(position, shape)],
                }
            )
    entry: Dict[str, Any] = {
        "name": RELATIONSHIP,
        "parent": {"table": PARENT, "columns": list(fk.target_columns)},
        "child": {"table": CHILD, "columns": list(fk.columns)},
        "statistics": [],
    }
    if rules:
        entry["rules"] = rules
    if expressions:
        entry["expressions"] = expressions
    return entry


def decision_record(outcome: Outcome, disclosure: Disclosure) -> Dict[str, Any]:
    """What the run keeps of the decision: the choice, the tables, the verdict and why."""
    return {
        "withoutNoise": list(WITHOUT_NOISE),
        "relationship": RELATIONSHIP,
        "tables": [spec.key for spec in outcome.specs],
        "disclosure": {
            "rule": disclosure.name,
            "minimumCell": disclosure.minimum_cell,
            "roundingBase": disclosure.rounding_base,
            "zerosDisclosive": disclosure.zeros_disclosive,
        },
        "published": outcome.published,
        "reason": outcome.reason,
    }


def add_to_document(
    document: Dict[str, Any], outcome: Outcome, disclosure: Disclosure
) -> Dict[str, Any]:
    """The profile document in format 1-8-0 with the relationship's joined-row statistics."""
    flux_profile = importlib.import_module("flux_stats.profile")
    if document.get("queries") or document.get("privacy"):
        raise ValueError(
            "a profile holds query rates or joined-row statistics, never both, and none beside "
            "a privacy block"
        )
    entries = list(document.get("relationships") or ())
    if any(entry.get("name") == RELATIONSHIP for entry in entries):
        raise ValueError(f"the profile already holds the relationship {RELATIONSHIP!r}")
    entries.append(relationship_entry(outcome, disclosure))
    return {
        **document,
        "_schemaURL": flux_profile.SCHEMA_URL_1_8_0,
        "relationships": entries,
        "withoutNoise": list(WITHOUT_NOISE),
    }


def add_joined_rows(
    profile: Path,
    database: Path,
    tables: Sequence[str],
    contract: Path,
    record: Path,
) -> Dict[str, Any]:
    """Add the joined-row statistics to the joined profile, and keep the decision in *record*.

    Returns what the run's step reports: the profile's new digest and the verdict with its reason,
    never a count. A profile whose scope lacks the child or the parent, or a contract that carries
    no link rule, is left as it is.
    """
    import duckdb

    written = written_rules(contract)
    if CHILD not in tables or PARENT not in tables or not written:
        return {"added": False, "digest": None}
    checkout_flux_stats()
    flux_profile = importlib.import_module("flux_stats.profile")
    document = json.loads(profile.read_text(encoding="utf-8"))
    disclosure = disclosure_of(document)
    with duckdb.connect(str(database), read_only=True) as con:
        schemas = {table: owner._schema(con, table)[0] for table in (CHILD, PARENT)}
        # --link-rules is the owner's choice to release these tables as exact counts.
        outcome = decide(con, schemas, written, disclosure, without_noise=True)
    updated = add_to_document(document, outcome, disclosure)
    # The document must read as the engine reads it, with its joined-row statistics.
    flux_profile.parse_profile(updated)
    digest = owner.write_profile(updated, profile)
    record.parent.mkdir(parents=True, exist_ok=True)
    record.write_text(
        json.dumps(decision_record(outcome, disclosure), indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    record.chmod(0o600)
    return {
        "added": True,
        "digest": digest,
        "published": outcome.published,
        "reason": outcome.reason,
        "tables": [spec.key for spec in outcome.specs],
    }


__all__ = [
    "CHILD",
    "KNOWN",
    "PARENT",
    "RELATIONSHIP",
    "Disclosure",
    "Facts",
    "Outcome",
    "TableSpec",
    "add_joined_rows",
    "add_to_document",
    "checkout_flux_stats",
    "current_check_module",
    "decide",
    "decision_record",
    "disclosure_of",
    "relationship_entry",
    "table_specs",
    "written_rules",
]
