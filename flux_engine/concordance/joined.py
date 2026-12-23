# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""A run's joined rows, counted as a profile counts them (SEAM-FIDELITY-SPEC section 2, ``relationships``).

A relationship's **joined rows** are the child rows whose foreign key matches a parent row, each
with that parent row. A fidelity block declares two kinds of statistic over them (ADR 0011, step 3),
and a profile publishes both (PROFILE-SPEC section 5):

* a **rule**: of the joined rows the rule covers, how many violate it and how many hold it, each row
  judged as EXPR-SPEC-2 section 6 judges it (:class:`~flux_engine.concordance.rule_shares.RowRule`);
* an **expression**: a child column less a parent column, or divided by one, counted on declared bins
  by the two steps a profiler takes (:mod:`flux_stats.expressions`).

This is not the share ``verify`` reports for the same rule. That share covers the rows that join no
parent as well, and for a copy it leaves out the rows that hold a link's sentinel, of which a
profile knows nothing.

This module joins the two emits' rows and counts. :class:`flux_engine.concordance.verifier.ClearProfile`
finds the profile's statistic and compares.

A statistic that cannot be counted is a refusal of that statistic, never a count that looks like an
answer: when the run did not write a table or a column it reads, when a child row has no one parent
row (the parent repeats a key, or keeps versions of its rows under the key), and when a rule gives no
single row a verdict. Rows a statistic leaves out by its definition (a NULL operand, a ratio over
zero, a value outside the bins, a row the rule does not cover) are counted and stated, as are the
rows that join no parent (:func:`coverage_notes`).

Nothing here quotes a row or a value: the result is counts.
"""

from __future__ import annotations

from dataclasses import dataclass
from fractions import Fraction
from typing import (
    Any,
    Dict,
    List,
    Mapping,
    NamedTuple,
    Optional,
    Sequence,
    Set,
    Tuple,
    Union,
    cast,
)

from flux_engine.concordance.decoded import DecodedRows
from flux_engine.concordance.errors import FLX_5031, FLX_8001
from flux_engine.concordance.linked import ParentRows
from flux_engine.concordance.predicate import FidelityBlock
from flux_engine.concordance.rule_shares import RowRule, row_rule, stored_column
from flux_engine.concordance.verifier import (
    FidelityEvaluation,
    GroupOutcome,
    Refusal,
    joined_reference,
    joined_statistics,
)
from flux_engine.core.canonical import nfc
from flux_engine.core.errors import FluxError
from flux_engine.expr2.evaluate import decoder
from flux_engine.expr2.rows import Rows
from flux_engine.expr2.scope import Expose, Link, Model
from flux_engine.generator.rules import model_from_contract
from flux_engine.seam.coverage import printable
from flux_engine.seam.keys import declared_exposes
from flux_stats.expressions import RATIO, expression_bin, expression_value
from flux_stats.fidelity import (
    FLX_5030,
    FLX_5034,
    ExpressionDeclaration,
    declared_value_domain,
)
from flux_stats.fixedpoint import FLX_5005, Grid
from flux_stats.profile import Profile
from flux_stats.reading import ValueDomain, read_exact
from flux_stats.registry import GroupStatistic

__all__ = [
    "JoinedCount",
    "JoinedRelationship",
    "count_joined_rows",
    "coverage_notes",
    "refused_before_a_run",
]

#: Why a statistic leaves a child row out, as a note states it.
NOT_JOINED = "that join no parent row"
NOT_COVERED = "not covered by the rule"
UNKNOWN_OPERAND = "with an unknown operand"
ZERO_DIVISOR = "with a zero divisor"
OUTSIDE_BINS = "outside the bins"

#: What a table that is not what its contract says raises while it is read.
_UNREADABLE = (FluxError, ValueError, TypeError, KeyError, IndexError)


@dataclass(frozen=True)
class JoinedCount:
    """One statistic counted over a relationship's joined rows."""

    statistic: GroupStatistic
    #: Every child row, joined or not.
    rows: int
    #: The child rows the statistic leaves out, by reason; a reason with no row is absent.
    left_out: Tuple[Tuple[str, int], ...] = ()
    #: The profile domain both operands of an expression are read in; ``None`` for a rule.
    domain: Optional[str] = None


@dataclass(frozen=True)
class JoinedRelationship:
    """What a run's rows hold of one declared relationship: its keys, and each statistic's count."""

    parent_table: str
    parent_columns: Tuple[str, ...]
    child_columns: Tuple[str, ...]
    #: By statistic id; a statistic that could not be counted holds its refusal.
    counts: Mapping[str, Union[JoinedCount, Refusal]]


def coverage_notes(
    joined: Mapping[str, JoinedRelationship], evaluation: FidelityEvaluation, source: Optional[int]
) -> Tuple[str, ...]:
    """What the comparison of each counted statistic does not see, a sentence each; they fail nothing.

    One says how many child rows a statistic counts and leaves out, and why, beside what the profile
    counted of its own rows (*source*, the row count it publishes for the table): both sides are
    shares of the rows they count, so two that count very different numbers of rows can still match.
    The other says that a tolerance widened for sampling reaches the furthest any run can be from
    the profile, so that none could have failed.
    """
    outcomes = {outcome.property_id: outcome for outcome in evaluation.outcomes}
    found: List[str] = []
    for held in joined.values():
        for property_id, counted in held.counts.items():
            if isinstance(counted, Refusal):
                continue
            outcome = outcomes.get(property_id)
            group = outcome.groups[0] if outcome is not None and outcome.groups else None
            scored = None if group is None or group.censored else group
            note = _coverage_note(counted, scored, source)
            if note is not None:
                found.append(f"{printable(property_id)} {note}")
            if outcome is not None and scored is not None and _no_run_fails(outcome.margin, scored):
                found.append(
                    f"{printable(property_id)} could not fail: with {counted.statistic.k} rows "
                    "counted, its tolerance widened for sampling allows any distance"
                )
    return tuple(found)


def _coverage_note(
    counted: JoinedCount, scored: Optional[GroupOutcome], source: Optional[int]
) -> Optional[str]:
    """The rows each side counts, or ``None`` when neither is known to leave one out."""
    partial = scored is not None and source is not None and scored.committed_count < source
    if not counted.left_out and not partial:
        return None
    note = f"counts {counted.statistic.k} of the run's {counted.rows} rows"
    if counted.left_out:
        note += "; left out: " + ", ".join(f"{count} {why}" for why, count in counted.left_out)
    if scored is not None:
        of = f" of its {source} rows" if source is not None else ""
        note += f". The profile counts {scored.committed_count}{of}"
    return note


def _no_run_fails(margin: Optional[str], scored: GroupOutcome) -> bool:
    """Whether the widened margin reaches the furthest a run can be from the profile.

    That is a run with every row in the profile's smallest cell: one less that cell's share.
    """
    if margin is None or not scored.sampling or not scored.cells:
        return False
    cells = [cell.profile for cell in scored.cells]
    return Fraction(margin) + scored.sampling >= 1 - Fraction(min(cells), sum(cells))


class _Operand(NamedTuple):
    """One operand of an expression, as :func:`flux_stats.reading.read_exact` reads a column."""

    name: str
    domain: ValueDomain


class _Tables:
    """The run's tables a block's statistics read: only the columns asked for, each read once.

    A rule sees a column nobody asked for as NULL, so every column and key a statistic uses is asked
    for before its rows are counted.
    """

    def __init__(self, model: Model, expose_id: str, rows: Any, parents: ParentRows) -> None:
        self.model = model
        self.expose_id = expose_id
        self._parents = parents
        self._tables: Dict[str, Tuple[Any, Optional[Tuple[str, str]]]] = {expose_id: (rows, None)}
        self._columns: Dict[str, Dict[str, List[Any]]] = {}
        #: The keys found to name one row each, by ``(expose, key columns)``.
        self.unique: Set[Tuple[str, Tuple[str, ...]]] = set()

    def cells(self, expose_id: str, column: str) -> Sequence[Any]:
        """One column as the emit spells it.

        Refuses a table the run cannot give (``FLX-8001``) and a column its rows do not carry
        (``FLX-5031``).
        """
        if expose_id not in self._tables:
            self._tables[expose_id] = self._parents(expose_id)
        table, problem = self._tables[expose_id]
        if problem is not None:
            raise FluxError(FLX_8001, f"the rows of {expose_id!r} cannot be read: {problem[1]}")
        if isinstance(table, DecodedRows):
            if column in table.names:
                return table.cells(column)
        elif not len(table) or column in table[0]:
            return [row[column] for row in table]
        raise FluxError(
            FLX_5031, f"column {column!r} is not among the emitted columns of {expose_id!r}"
        )

    def read(self, expose_id: str, columns: Sequence[str]) -> List[List[Any]]:
        """*columns* of *expose_id* as the evaluator holds them, kept for :meth:`rows`."""
        held = self._columns.setdefault(expose_id, {})
        for column in columns:
            if column not in held:
                cells = self.cells(expose_id, column)
                held[column] = stored_column(self.model, expose_id, column, cells)
        return [held[column] for column in columns]

    def rows(self) -> Rows:
        """Every column read so far, as the evaluator's rows."""
        # DecodedRows makes each row's mapping as Rows copies it, so no second copy is held.
        return Rows(
            self.model,
            {
                name: cast(
                    Sequence[Mapping[str, Any]],
                    DecodedRows(list(held), list(zip(*held.values(), strict=True))),
                )
                for name, held in self._columns.items()
            },
        )


def _no_one_row(link: Link) -> str:
    return f"so a row that {link.name!r} links has no one row of {link.target!r} to be joined with"


def _require_unversioned(target: Expose, link: Link) -> None:
    """Refuse (``FLX-5005``) a link that joins on the key its target keeps versions of its rows under."""
    if target.versions is not None and set(target.versions.entity) == set(link.to_columns):
        raise FluxError(
            FLX_5005,
            f"{link.target!r} keeps versions of its rows under the key, {_no_one_row(link)}",
        )


def _read_link(tables: _Tables, source: str, link: Link) -> None:
    """Read the keys *link* joins on, or refuse (``FLX-5005``) one with more than one row to reach.

    A joined row is a child row with *that* parent row. A target that keeps versions under the key,
    or that repeats a key in the run's rows, offers several, and picking one would count a join the
    profile did not make.
    """
    tables.read(source, link.from_columns)
    stored = tables.read(link.target, link.to_columns)
    if (link.target, link.to_columns) in tables.unique:
        return
    target = tables.model.exposes[link.target]
    _require_unversioned(target, link)
    keys = [decoder(target.columns[name]) for name in link.to_columns]
    seen: Set[Tuple[Any, ...]] = set()
    for cells in zip(*stored, strict=True):
        key = tuple(read(cell) for read, cell in zip(keys, cells, strict=True))
        if key in seen and None not in key:
            raise FluxError(FLX_5005, f"{link.target!r} repeats a key, {_no_one_row(link)}")
        seen.add(key)
    tables.unique.add((link.target, link.to_columns))


def _links_on(model: Model, expose_id: str, path: Sequence[str]) -> List[Tuple[str, Link]]:
    """Each link *path* crosses from *expose_id*, with the expose it starts at."""
    found = []
    here = expose_id
    for step in path:
        link = model.exposes[here].links[step]
        found.append((here, link))
        here = link.target
    return found


def _judged_rule(
    contract: Mapping[str, Any], model: Model, expose_id: str, rule_id: str
) -> RowRule:
    """The rule *rule_id*, or refuse (``FLX-5030``) one that judges no joined row on its own."""
    rule = row_rule(contract, model, expose_id, rule_id)
    if rule is None or any(read.reach not in ("row", "link") for read in rule.reads):
        raise FluxError(
            FLX_5030,
            f"rule {rule_id!r} is a dependency or a summary over other rows, which gives no single "
            "joined row a verdict, so it has no share over a relationship",
        )
    return rule


def _read_rule(tables: _Tables, contract: Mapping[str, Any], rule_id: str) -> RowRule:
    """The rule *rule_id*, with every column and every link it reads, or refuse it.

    A rule is refused when no joined row can be judged by it on its own (``FLX-5030``), and when it
    reads a table, a column or a link the run cannot answer for.
    """
    rule = _judged_rule(contract, tables.model, tables.expose_id, rule_id)
    if rule.column is not None:
        tables.read(tables.expose_id, (rule.column,))
    for read in rule.reads:
        for here, link in _links_on(tables.model, tables.expose_id, read.path):
            _read_link(tables, here, link)
        tables.read(read.expose, (read.column,))
    return rule


def _joined(rows: Rows, expose_id: str, link: Link) -> List[Tuple[int, int]]:
    """The index of each row of *expose_id* that joins, with the index of its parent row."""
    found = []
    for index in range(len(rows.tables[expose_id])):
        parent = rows.row(expose_id, index).follow(link.name)
        if parent is not None:
            found.append((index, parent.index))
    return found


def _left_out(rows: int, joined: int, reasons: Mapping[str, int]) -> Tuple[Tuple[str, int], ...]:
    """The reasons that hold a row, the rows that join no parent first."""
    every = {NOT_JOINED: rows - joined, **reasons}
    return tuple((reason, count) for reason, count in every.items() if count)


def _count_rule(
    rule: RowRule, rows: Rows, expose_id: str, joined: Sequence[Tuple[int, int]]
) -> JoinedCount:
    """The covered joined rows that violate *rule* and that hold it: the levels ``false`` and ``true``."""
    counts = [0, 0]
    for index, _ in joined:
        verdict = rule.verdict(rows.row(expose_id, index))
        if verdict is not None:
            counts[verdict] += 1
    covered, total = sum(counts), len(rows.tables[expose_id])
    return JoinedCount(
        statistic=GroupStatistic(group="", k=covered, level_counts=tuple(counts)),
        rows=total,
        left_out=_left_out(total, len(joined), {NOT_COVERED: len(joined) - covered}),
    )


def _operand(model: Model, expose_id: str, column: str) -> _Operand:
    domain = declared_value_domain(model.exposes[expose_id].columns[column].declared)
    assert domain is not None  # the block's grammar takes a number or a timestamp only
    return _Operand(column, domain)


def _value(cells: Sequence[Any], operand: _Operand, index: int) -> Any:
    cell = cells[index]
    return None if cell is None else read_exact(cell, operand, row_index=index)


def _count_expression(
    tables: _Tables,
    link: Link,
    declared: ExpressionDeclaration,
    joined: Sequence[Tuple[int, int]],
    grid: Grid,
) -> JoinedCount:
    """The joined rows in each bin of *declared*."""
    child = _operand(tables.model, tables.expose_id, declared.column)
    parent = _operand(tables.model, link.target, declared.parent)
    child_cells = tables.cells(tables.expose_id, declared.column)
    parent_cells = tables.cells(link.target, declared.parent)
    edges = declared.edges(grid)
    counts = [0] * (len(edges) - 1)
    reasons = {UNKNOWN_OPERAND: 0, ZERO_DIVISOR: 0, OUTSIDE_BINS: 0}
    for index, parent_index in joined:
        left = _value(child_cells, child, index)
        right = _value(parent_cells, parent, parent_index)
        if left is None or right is None:
            reasons[UNKNOWN_OPERAND] += 1
            continue
        if declared.form == RATIO and right == 0:
            reasons[ZERO_DIVISOR] += 1
            continue
        found = expression_bin(expression_value(declared.form, left, right, grid), edges)
        if found is None:
            reasons[OUTSIDE_BINS] += 1
        else:
            counts[found] += 1
    return JoinedCount(
        statistic=GroupStatistic(group="", k=sum(counts), bin_counts=tuple(counts)),
        rows=len(child_cells),
        left_out=_left_out(len(child_cells), len(joined), reasons),
        domain=child.domain.value,
    )


def _refusal(property_id: str, error: Exception) -> Refusal:
    """The refusal *error* makes of one statistic. An error with no code is named by its class only."""
    if isinstance(error, FluxError):
        return Refusal(code=error.code.code, reason=error.detail, property_id=property_id)
    return Refusal(
        code=FLX_8001.code,
        reason=f"the run's rows cannot be read ({type(error).__name__})",
        property_id=property_id,
    )


def _links_of(model: Model, expose_id: str, block: FidelityBlock) -> Dict[str, Link]:
    """The link of each relationship *block* names, or refuse (``FLX-5034``) one the model lacks."""
    held = {nfc(link.name): link for link in model.exposes[expose_id].links.values()}
    names = [entry.relationship for entry in block.relationships]
    for name in names:
        if name not in held:
            raise FluxError(
                FLX_5034,
                f"the contract's FLUID version declares no relationship {name!r} on {expose_id!r}",
            )
    return {name: held[name] for name in names}


def _model_of(contract: Mapping[str, Any], expose_id: str) -> Model:
    """The contract's tables as the rules of *expose_id* read them.

    A rule's path may cross into a table that keeps versions, as the plan let it: whether the link
    it crosses reaches one row of that table is for :func:`_require_unversioned` to say.
    """
    others = frozenset(declared_exposes(contract)) - {expose_id}
    return model_from_contract(contract, open_to=others)


def _keys_of(link: Link, counts: Mapping[str, Union[JoinedCount, Refusal]]) -> JoinedRelationship:
    return JoinedRelationship(
        parent_table=nfc(link.target),
        parent_columns=tuple(nfc(column) for column in link.to_columns),
        child_columns=tuple(nfc(column) for column in link.from_columns),
        counts=counts,
    )


def refused_before_a_run(
    contract: Mapping[str, Any], block: FidelityBlock, profile: Profile
) -> Dict[str, Refusal]:
    """The statistics *block* declares over its relationships that ``verify`` refuses whatever a run holds.

    By statistic id, each with the refusal :func:`count_joined_rows` or the comparison with *profile*
    makes of it from the contract, the block and the profile alone. What only the rows can show, a
    key repeated or a cell that cannot be read, is not here.
    """
    statistics = joined_statistics(block)
    if not statistics:
        return {}
    expose_id = nfc(block.expose_id)
    model = _model_of(contract, expose_id)
    links = _links_of(model, expose_id, block)
    found: Dict[str, Refusal] = {}
    for statistic in statistics:
        link, wanted = links[statistic.relationship], statistic.expression
        try:
            _require_unversioned(model.exposes[link.target], link)
            if statistic.rule is not None:
                rule = _judged_rule(contract, model, expose_id, statistic.rule)
                for read in rule.reads:
                    for _, crossed in _links_on(model, expose_id, read.path):
                        _require_unversioned(model.exposes[crossed.target], crossed)
            domain = (
                None if wanted is None else _operand(model, expose_id, wanted.column).domain.value
            )
            statistic.compiled(block)
            joined_reference(block, profile, statistic, _keys_of(link, {}), domain)
        except _UNREADABLE as error:
            found[statistic.property_id] = _refusal(statistic.property_id, error)
    return found


def count_joined_rows(
    contract: Mapping[str, Any], block: FidelityBlock, rows: Any, parents: ParentRows
) -> Dict[str, JoinedRelationship]:
    """Every statistic *block* declares over its relationships, counted on the run's rows, by relationship.

    *contract* is the contract of the block's expose, *rows* the expose's emitted rows and *parents*
    answers for any other expose's. A statistic that cannot be counted holds its refusal, so one
    call says everything it could not count and why.
    """
    statistics = joined_statistics(block)
    if not statistics:
        return {}
    expose_id = nfc(block.expose_id)
    model = _model_of(contract, expose_id)
    links = _links_of(model, expose_id, block)
    tables = _Tables(model, expose_id, rows, parents)
    rules: Dict[str, RowRule] = {}
    counts: Dict[str, Union[JoinedCount, Refusal]] = {}
    for statistic in statistics:
        try:
            _read_link(tables, expose_id, links[statistic.relationship])
            if statistic.rule is not None:
                rules[statistic.property_id] = _read_rule(tables, contract, statistic.rule)
        except _UNREADABLE as error:
            counts[statistic.property_id] = _refusal(statistic.property_id, error)

    read = tables.rows()
    joined: Dict[str, List[Tuple[int, int]]] = {}
    for statistic in statistics:
        name, property_id = statistic.relationship, statistic.property_id
        if property_id in counts:
            continue
        try:
            if name not in joined:
                joined[name] = _joined(read, expose_id, links[name])
            counts[property_id] = (
                _count_rule(rules[property_id], read, expose_id, joined[name])
                if statistic.expression is None
                else _count_expression(
                    tables, links[name], statistic.expression, joined[name], block.grid
                )
            )
        except _UNREADABLE as error:
            counts[property_id] = _refusal(property_id, error)
    return {
        name: _keys_of(
            link,
            {
                statistic.property_id: counts[statistic.property_id]
                for statistic in statistics
                if statistic.relationship == name
            },
        )
        for name, link in links.items()
    }
