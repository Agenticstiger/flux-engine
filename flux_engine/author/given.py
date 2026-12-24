# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""Grouped statistics become conditional draws: at most one ``given`` per column.

ADR 0014 section 4. A ``levelHistogram/1`` or ``marginalHistogram/1`` of a
column grouped by a categorical column of the same table is a two-way table of
counts. Each table is scored by its mutual information, and the forest
:func:`flux_engine.calibrate.structure.spanning_forest` keeps (Chow and Liu
1968, under the generator's rules: one ``given`` per column, no cycle, a
histogram column only as a leaf, a categorical parent with no
``nullFraction``) decides which column is drawn given which. The child then
declares ``levelWeightsGiven`` or ``binWeightsGiven`` from the group counts, a
withheld cell filled as the column's own counts are (the remainder of the
group's ``k``), and a parent level the table holds no group for drawing the
child's own shares, stated as an assumption. Every grouping the forest leaves
out is passed over in the ledger, with the reason.

The tables are read from the profile alone: nothing here sees a record.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal
from fractions import Fraction
from typing import AbstractSet, Any, Dict, FrozenSet, List, Mapping, Optional, Sequence, Set, Tuple

from flux_engine.author.basis import Basis, Label, assumed, from_profile
from flux_engine.author.columns import (
    DEFAULT_TOLERANCES,
    SHAPED_REASON,
    TOLERANCE_REASON,
    ColumnPlan,
    PropertyPlan,
    cell_weights,
    count_cells,
    share_texts,
)
from flux_engine.author.forms import BY_NUMBER, grouped, number_grouped
from flux_engine.calibrate.structure import PairTable, mutual_information, spanning_forest
from flux_engine.core.errors import FluxError
from flux_engine.seam.contract import LogicalKind
from flux_engine.seam.coverage import printable
from flux_stats.definitions import LEVEL_HISTOGRAM, MARGINAL_HISTOGRAM

__all__ = ["SetByHistory", "choose_givens", "note_no_range"]

_LEVELS = LEVEL_HISTOGRAM.identifier
_HISTOGRAM = MARGINAL_HISTOGRAM.identifier
_FREE = "F"
_CATEGORICAL = (LogicalKind.STRING, LogicalKind.BOOL)

#: Why a parent level with no published group draws the child's own shares.
_NO_GROUP_REASON = (
    "The profile publishes no group of this level of the column drawn given, so the column "
    "takes its own shares here, as if the two were independent."
)


@dataclass
class _Table:
    """One grouped statistic as a two-way table: counts and bases by (group level, cell)."""

    parent: str
    child: str
    tokens: Tuple[str, ...]
    statistic: Mapping[str, Any]
    numeric: bool
    #: The child's cells: its level names, or its bin positions as text.
    cells: Tuple[str, ...]
    counts: Dict[str, List[Fraction]] = field(default_factory=dict)
    bases: Dict[str, List[Basis]] = field(default_factory=dict)
    #: Each group's own withheld-cell sentences, for the person reading the output.
    notes: List[str] = field(default_factory=list)


def _parent_levels(plan: ColumnPlan) -> Optional[Tuple[str, ...]]:
    """The levels a column draws when it may be the column another is drawn given."""
    if plan.fixed is not None or plan.level_names is None or "nullFraction" in plan.declaration:
        return None
    return plan.level_names


def _child_cells(
    plan: ColumnPlan, statistic: Mapping[str, Any], kind: LogicalKind
) -> Optional[Tuple[str, ...]]:
    """The cells a grouped statistic fills for *plan*, or ``None`` when it cannot be its table."""
    if plan.fixed is not None or plan.placeholder or plan.key_span:
        return None
    definition = statistic.get("definition")
    if kind in _CATEGORICAL:
        if definition != _LEVELS or plan.level_names is None:
            return None
        listed = {str(level) for level in statistic.get("levels", ())}
        if not listed or not listed <= set(plan.level_names):
            return None
        return plan.level_names
    if definition != _HISTOGRAM or kind not in (LogicalKind.INT, LogicalKind.DECIMAL):
        return None
    bins = statistic.get("bins")
    declared = plan.declaration.get("bins")
    if not isinstance(bins, list) or len(bins) < 2 or not isinstance(declared, list):
        return None
    # The grouped bins replace the column's own when they differ, so they have to lie
    # inside what the check holds the column to: its range, else its own bins.
    checked = plan.declaration.get("range")
    low, high = (
        (checked.get("min"), checked.get("max"))
        if isinstance(checked, Mapping)
        else (declared[0], declared[-1])
    )
    try:
        inside = Decimal(str(low)) <= Decimal(str(bins[0])) and Decimal(str(bins[-1])) <= Decimal(
            str(high)
        )
    except ArithmeticError:
        return None
    if not inside:
        return None
    return tuple(str(position) for position in range(len(bins) - 1))


def _table(
    parent: str,
    child: str,
    tokens: Tuple[str, ...],
    statistic: Mapping[str, Any],
    cells: Tuple[str, ...],
    numeric: bool,
    minimum_cell: int,
) -> Optional[_Table]:
    """The grouped statistic's published groups as counts per child cell, withheld cells filled."""
    table = _Table(parent, child, tokens, statistic, numeric, cells)
    key = "binCounts" if numeric else "levelCounts"
    listed = list(cells) if numeric else [str(level) for level in statistic.get("levels", ())]
    absent = [] if numeric else [level for level in cells if level not in listed]
    groups = statistic.get("groups")
    for position, group in enumerate(groups if isinstance(groups, list) else ()):
        if not isinstance(group, Mapping) or group.get("status") != _FREE:
            continue
        level = str(group.get("group"))
        if level in table.counts:
            return None  # two groups of one level: not a table this can read
        found = count_cells(group, key)
        if len(found) != len(listed):
            return None
        total = group.get("k")
        weights, bases = cell_weights(
            minimum_cell,
            found,
            tokens,
            key,
            _HISTOGRAM if numeric else _LEVELS,
            total=total if isinstance(total, int) and not isinstance(total, bool) else None,
            absent=len(absent),
            group=str(position),
        )
        by_cell = dict(zip(listed + absent, zip(weights, bases, strict=True), strict=True))
        table.counts[level] = [by_cell[cell][0] for cell in cells]
        table.bases[level] = [by_cell[cell][1] for cell in cells]
        if sum(table.counts[level], Fraction(0)) <= 0:
            return None
        if any(cell.count is None for cell in found) or absent:
            table.notes.append(level)
    return table if table.counts else None


def _information(table: _Table) -> Decimal:
    """The table's mutual information, from its counts rounded to whole records."""
    counts = {
        (level, cell): max(0, round(count))
        for level, row in table.counts.items()
        for cell, count in zip(table.cells, row, strict=True)
    }
    if sum(counts.values()) <= 0:
        return Decimal(0)
    try:
        return mutual_information(PairTable((table.parent, table.child), counts))
    except FluxError:
        return Decimal(0)


def _own_shares(plan: ColumnPlan, cells: Tuple[str, ...], numeric: bool) -> List[Fraction]:
    """The child's own weights over *cells*: what a parent level with no group draws."""
    if numeric:
        weights = plan.declaration.get("binWeights")
        if isinstance(weights, list) and len(weights) == len(cells):
            return [Fraction(Decimal(str(weight))) for weight in weights]
        return [Fraction(1)] * len(cells)
    levels = plan.declaration.get("levels")
    if isinstance(levels, Mapping):
        return [Fraction(Decimal(str(levels.get(cell, "0")))) for cell in cells]
    return [Fraction(1)] * len(cells)


def _transposed(table: _Table, levels: Tuple[str, ...]) -> Optional[_Table]:
    """The table read the other way: its cells as the groups, its groups' *levels* as cells.

    Only a table that publishes a group for every one of *levels* can be read so:
    a missing group is an unknown row, never a row of zeros.
    """
    if table.numeric or set(table.counts) != set(levels):
        return None
    flipped = _Table(table.child, table.parent, table.tokens, table.statistic, False, levels)
    for position, cell in enumerate(table.cells):
        row = [table.counts[level][position] for level in levels]
        if sum(row, Fraction(0)) <= 0:
            continue
        flipped.counts[cell] = row
        flipped.bases[cell] = [table.bases[level][position] for level in levels]
    flipped.notes = list(table.notes)
    return flipped


def _check_marginal(
    plan: ColumnPlan,
    entry: Optional[Mapping[str, Any]],
    table: _Table,
    tokens: Tuple[str, ...],
    slack: int,
) -> None:
    """Check a column's own level histogram against the sizes of the groups it is read through.

    A column drawn given another from a table grouped by it takes its weights from that
    table's groups, one for each of its levels, so its own histogram is not a weight of
    its own: it is checked against the groups' sizes, within the profile's rounding.
    """
    statistics = entry.get("statistics") if isinstance(entry, Mapping) else None
    for index, statistic in enumerate(statistics if isinstance(statistics, list) else ()):
        if (
            not isinstance(statistic, Mapping)
            or statistic.get("definition") != _LEVELS
            or grouped(statistic)
        ):
            continue
        groups = statistic.get("groups")
        group = groups[0] if isinstance(groups, list) and len(groups) == 1 else None
        if not isinstance(group, Mapping) or group.get("status") != "F":
            continue
        levels, counts = statistic.get("levels"), group.get("levelCounts")
        if not isinstance(levels, list) or not isinstance(counts, list):
            continue
        sizes = {
            str(each.get("group")): each.get("k")
            for each in table.statistic.get("groups", ())
            if isinstance(each, Mapping)
        }
        place = tokens + ("statistics", str(index))
        for level, count in zip(levels, counts, strict=False):
            size = sizes.get(str(level))
            if not isinstance(count, int) or not isinstance(size, int):
                continue
            if abs(count - size) > slack:
                plan.passed.append(
                    (
                        place,
                        f"the histogram counts {count} of {printable(str(level))}, and the "
                        f"table the column is drawn from has {size} records in that group",
                    )
                )
                return
        plan.reads.append(
            (place, "checked: its counts are the sizes of the groups the column is drawn from")
        )
        return


def _check_implied(
    plan: ColumnPlan,
    entry: Optional[Mapping[str, Any]],
    table: _Table,
    tokens: Tuple[str, ...],
    slack: int,
) -> None:
    """Check a column's own level histogram against the counts its grouped table adds up to.

    A column drawn given the column its table is grouped by takes its weights from the
    groups, so each level's own count is checked against the sum of that level over the
    groups, within the profile's rounding of each.
    """
    statistics = entry.get("statistics") if isinstance(entry, Mapping) else None
    for index, statistic in enumerate(statistics if isinstance(statistics, list) else ()):
        if (
            not isinstance(statistic, Mapping)
            or statistic.get("definition") != _LEVELS
            or grouped(statistic)
        ):
            continue
        groups = statistic.get("groups")
        group = groups[0] if isinstance(groups, list) and len(groups) == 1 else None
        if not isinstance(group, Mapping) or group.get("status") != "F":
            continue
        levels, counts = statistic.get("levels"), group.get("levelCounts")
        if not isinstance(levels, list) or not isinstance(counts, list):
            continue
        place = tokens + ("statistics", str(index))
        for level, count in zip(levels, counts, strict=False):
            if not isinstance(count, int) or str(level) not in table.cells:
                continue
            position = table.cells.index(str(level))
            implied = sum((row[position] for row in table.counts.values()), Fraction(0))
            if abs(count - implied) > slack * len(table.counts):
                plan.passed.append(
                    (
                        place,
                        f"the histogram counts {count} of {printable(str(level))}, and the "
                        f"groups of the table the column is drawn from add up to "
                        f"{float(implied):g}",
                    )
                )
                return
        plan.reads.append(
            (place, "checked: its counts are what the groups the column is drawn from add up to")
        )
        return


def _declare(
    child: ColumnPlan,
    parent: ColumnPlan,
    table: _Table,
    parent_levels: Tuple[str, ...],
) -> None:
    """Write *child*'s conditional weights on *parent* from *table*, with every basis."""
    rows: Dict[str, List[str]] = {}
    labels: List[Label] = []
    own = _own_shares(child, table.cells, table.numeric)
    key = "binWeightsGiven" if table.numeric else "levelWeightsGiven"
    missing: List[str] = []
    for level in parent_levels:
        if level in table.counts:
            weights, bases = table.counts[level], table.bases[level]
        else:
            weights, bases = own, [assumed(_NO_GROUP_REASON)] * len(own)
            missing.append(level)
        texts = share_texts(weights)
        rows[level] = texts
        for cell, basis in zip(table.cells, bases, strict=True):
            labels.append(Label((key, level, cell), basis))
    dropped = ("binWeights",) if table.numeric else ("levels",)
    for name in dropped:
        child.declaration.pop(name, None)
    child.labels = [label for label in child.labels if label.tokens[:1] != dropped]
    bins = [str(edge) for edge in table.statistic.get("bins", ())] if table.numeric else []
    if table.numeric and child.declaration.get("bins") != bins:
        # The column's own bins were moved or cut to meet its own statistics; drawn given
        # a parent, it is drawn over the grouped statistic's bins, each cited there.
        child.declaration["bins"] = bins
        child.labels = [label for label in child.labels if label.tokens[:1] != ("bins",)]
        labels += [
            Label(
                ("bins", str(position)),
                from_profile(table.tokens + ("bins", str(position)), _HISTOGRAM),
            )
            for position in range(len(bins))
        ]
        child.assumptions = [
            sentence for sentence in child.assumptions if sentence != SHAPED_REASON
        ]
        child.choices = [sentence for sentence in child.choices if sentence != SHAPED_REASON]
    child.labels += labels
    child.declaration["given"] = parent.name
    if table.numeric:
        child.declaration[key] = {level: list(row) for level, row in rows.items()}
    else:
        child.declaration[key] = {
            level: dict(zip(table.cells, row, strict=True)) for level, row in rows.items()
        }
    child.assumptions = [
        sentence for sentence in child.assumptions if sentence not in child.weight_notes
    ]
    if table.notes:
        sentence = (
            f"Drawn given {printable(parent.name)}: in the groups the profile withholds counts "
            "of, or lists no level of, those counts share what the group's published counts "
            "leave of its records."
        )
        child.assumptions.append(sentence)
    if missing:
        names = ", ".join(printable(level) for level in missing)
        child.assumptions.append(
            f"Drawn given {printable(parent.name)}, whose levels {names} the profile publishes "
            "no group for: there the column takes its own shares."
        )
    noun = "bins" if table.numeric else "levels"
    child.how = (
        f"its {noun}, drawn given {printable(parent.name)} from the profile's grouped counts"
    )


#: Why a column drawn given another has no grouped histogram property.
_NO_RANGE_REASON = (
    "The column declares no range, since no histogram of its own is published to give one, and "
    "a histogram property compares a column over its declared range. So no property scores the "
    "column given another; the grouped counts still weight its draw."
)


def note_no_range(child: ColumnPlan) -> bool:
    """Whether *child* declares no range; if so, say why it has no grouped histogram property.

    A column drawn evenly over the range the contract declares (the profile publishes no
    histogram of its own for it) declares bins and no range. ``verify`` refuses a histogram
    property of a column the block declares no range for (``FLX-5034``), so such a column
    is drawn given another without the property, and says so.
    """
    if "range" in child.declaration:
        return False
    if _NO_RANGE_REASON not in child.assumptions:
        child.assumptions.append(_NO_RANGE_REASON)
        child.choices.append(_NO_RANGE_REASON)
    return True


def note_no_levels(child: ColumnPlan, parent: ColumnPlan) -> bool:
    """Whether *parent* declares no levels; if so, say why *child* has no property grouped by it.

    A property is grouped by a column the block declares the levels of. A boolean column draws
    its two values and declares no ``support`` (``verify`` reads a boolean as no category), so
    ``verify`` refuses a property grouped by one (``FLX-5034``). The column is still drawn given
    it, from the same counts; only the property is left out, and *child* says so.
    """
    if "support" in parent.declaration:
        return False
    sentence = (
        f"The column is drawn given {printable(parent.name)}, which declares no levels for a "
        "property to group by, so no property scores the column given it; the grouped counts "
        "still weight its draw."
    )
    if sentence not in child.assumptions:
        child.assumptions.append(sentence)
        child.choices.append(sentence)
    return True


def _grouped_property(
    child: ColumnPlan, table: _Table, parent: ColumnPlan, parent_levels: Tuple[str, ...]
) -> Optional[PropertyPlan]:
    """The grouped property the run is scored on, when the statistic matches the declaration.

    A ``levelHistogram`` grouped by the parent, over the child's declared levels,
    or a grouped ``marginalHistogram`` over its bins. Written only when the
    profile's statistic lists exactly those levels and a group of every level the
    parent draws, so ``verify`` has a statistic to compare it with, and only when
    the parent declares the levels the property groups by.
    """
    statistic = table.statistic
    if set(table.counts) != set(parent_levels):
        return None
    if note_no_levels(child, parent):
        return None
    tolerance = {
        "type": "distance",
        "measure": "totalVariation",
        "max": DEFAULT_TOLERANCES["distance"],
        "sampling": True,
    }
    if table.numeric:
        if note_no_range(child):
            return None
        document: Dict[str, Any] = {
            "property": "marginalHistogram",
            "column": child.name,
            "groupBy": table.parent,
            "bins": list(statistic.get("bins", ())),
            "tolerance": tolerance,
        }
        bins = [
            Label(
                ("bins", str(position)),
                from_profile(table.tokens + ("bins", str(position)), _HISTOGRAM),
            )
            for position in range(len(document["bins"]))
        ]
    else:
        listed = {str(level) for level in statistic.get("levels", ())}
        if listed != set(table.cells) or "support" not in child.declaration:
            return None
        document = {
            "property": "levelHistogram",
            "column": child.name,
            "groupBy": table.parent,
            "tolerance": tolerance,
        }
        bins = []
    return PropertyPlan(
        document,
        [*bins, Label(("tolerance", "max"), assumed(TOLERANCE_REASON))],
        scorable=True,
        reads=[(table.tokens, "the grouped property is scored against it")],
    )


@dataclass(frozen=True)
class SetByHistory:
    """The columns of one emit that its history sets, by what sets them and how."""

    #: The columns a history file changes from version to version.
    tracked: FrozenSet[str] = frozenset()
    #: The columns an ended entity's last version holds the end's value of, as a history file says.
    ended: FrozenSet[str] = frozenset()
    #: The column of the contract's ``lifecycle.endMarker``, where init ends the entities on it.
    marker: FrozenSet[str] = frozenset()

    def refused(self, parent: str, child: str) -> Optional[str]:
        """Why plan refuses *child* drawn given *parent*, or ``None`` when it takes the pair.

        A tracked column moves from version to version, so it follows no other column and none
        follows it. The end's column declares levels of its own, so it follows none; another may
        follow it, since both keep their first value until the end.
        """
        for name in (child, parent):
            if name in self.marker:
                return (
                    f"the history ends its entities on {printable(name)}, the contract's "
                    "lifecycle.endMarker, so it is not drawn given another column, nor another given it"
                )
            if name in self.tracked:
                return (
                    f"the history file tracks {printable(name)}, which changes between versions, so "
                    "it is not drawn given another column, nor another given it"
                )
        if child in self.ended:
            return (
                f"the history file ends its entities on {printable(child)}, so the column declares "
                "levels of its own and is not drawn given another"
            )
        return None

    def bars(self, columns: Sequence[str]) -> Optional[str]:
        """Why a history file leaves no draw to a clique of *columns*, or ``None`` when it does.

        A clique draws every column it holds but its first given others, so a column the file tracks or
        ends the entities on takes the whole clique with it.
        """
        for name in columns:
            if name in self.tracked:
                return self.refused(name, name)
        for name in columns:
            if name in self.ended:
                return self.refused("", name)
        return None


def choose_givens(
    columns: Sequence[ColumnPlan],
    kinds: Mapping[str, LogicalKind],
    entries: Mapping[str, Any],
    table_tokens: Tuple[str, ...],
    *,
    minimum_cell: int,
    determined: Optional[Set[str]] = None,
    rounding_base: int = 1,
    drawn_by_cliques: Optional[Set[str]] = None,
    set_by_history: Optional[SetByHistory] = None,
) -> None:
    """Draw columns given others where the profile's grouped statistics say how.

    *entries* are the profile's columns of the table, *table_tokens* where the
    table is (``/tables/<exposeId>``), and *determined* the columns a rule sets,
    which are never drawn given another nor another given them. A chosen table
    that matches the child's declaration also gives the child a grouped
    property, which the run is scored on. *drawn_by_cliques* are those of
    *determined* the noisy cliques draw, which a statistic left unused names as
    a clique's, not a rule's. *set_by_history* are the columns a history file sets, for a bundle
    plan refused with their pairs: those it refuses are left out.
    """
    determined = set(determined or ())
    cliqued = set(drawn_by_cliques or ())
    plans = {plan.name: plan for plan in columns}
    # An INT drawn over a few integer levels is a categorical to every rule below.
    kinds = {
        name: LogicalKind.STRING if plans[name].int_levels else kind
        for name, kind in kinds.items()
        if name in plans
    }
    tables: List[_Table] = []
    for name, plan in plans.items():
        entry = entries.get(name) if isinstance(entries, Mapping) else None
        statistics = entry.get("statistics") if isinstance(entry, Mapping) else None
        for index, statistic in enumerate(statistics if isinstance(statistics, list) else ()):
            if not isinstance(statistic, Mapping) or "groupBy" not in statistic:
                continue
            if "groupByLink" in statistic:
                continue
            tokens = table_tokens + ("columns", name, "statistics", str(index))
            reason = _refusal(
                name,
                statistic,
                plans,
                kinds,
                determined,
                number_grouped(statistic, entries),
                cliqued,
            )
            if reason is not None:
                plan.passed.append((tokens, reason))
                continue
            parent = str(statistic["groupBy"])
            cells = _child_cells(plan, statistic, kinds[name])
            if cells is None:
                plan.passed.append(
                    (tokens, "its cells are not the levels or bins the column is drawn over")
                )
                continue
            table = _table(
                parent,
                name,
                tokens,
                statistic,
                cells,
                kinds[name] not in _CATEGORICAL,
                minimum_cell,
            )
            if table is None:
                plan.passed.append((tokens, "no group of it is a table the draw can read"))
                continue
            tables.append(table)
    tables, edges = _forest_beside_history(
        tables, plans, determined, set_by_history or SetByHistory()
    )
    chosen: Dict[str, Tuple[str, _Table]] = {}
    explained: Set[Tuple[str, ...]] = set()
    for edge in edges:
        found = _best(tables, edge.parent, edge.child)
        if found is None:
            continue
        parent_levels = _parent_levels(plans[edge.parent])
        assert parent_levels is not None  # the forest names only parents that can be one
        drawn: Optional[_Table]
        if found.parent == edge.parent:
            drawn = found
            prop = _grouped_property(plans[edge.child], found, plans[edge.parent], parent_levels)
            if not found.numeric:
                _check_implied(
                    plans[edge.child],
                    entries.get(edge.child) if isinstance(entries, Mapping) else None,
                    found,
                    table_tokens + ("columns", edge.child),
                    rounding_base + 1,
                )
        else:
            drawn, prop = _transposed(found, plans[edge.child].level_names or ()), None
            if drawn is not None:
                _check_marginal(
                    plans[edge.child],
                    entries.get(edge.child) if isinstance(entries, Mapping) else None,
                    found,
                    table_tokens + ("columns", edge.child),
                    rounding_base + 1,
                )
        if drawn is None:
            plans[found.child].passed.append(
                (
                    found.tokens,
                    f"the forest draws {printable(edge.child)} given {printable(edge.parent)}, "
                    "and this table does not publish a group of every level, so it cannot "
                    "be read that way",
                )
            )
            explained.add(found.tokens)
            continue
        _declare(plans[edge.child], plans[edge.parent], drawn, parent_levels)
        chosen[edge.child] = (edge.parent, found)
        plans[found.child].reads.append(
            (
                found.tokens,
                f"its group counts are the weights of {printable(edge.child)} given "
                f"{printable(edge.parent)}",
            )
        )
        if prop is not None:
            plans[edge.child].properties.append(prop)
    for table in tables:
        if table.tokens in explained or any(
            found.tokens == table.tokens for _, found in chosen.values()
        ):
            continue
        winner = chosen.get(table.child)
        if winner is not None:
            why = (
                f"{printable(table.child)} is drawn given {printable(winner[0])}, and a column "
                "is drawn given one other at most"
            )
        else:
            other = chosen.get(table.parent)
            why = (
                f"{printable(table.parent)} is itself drawn given {printable(other[0])}, and the "
                "forest the columns are drawn in keeps the link with more mutual information"
                if other is not None
                else "the forest the columns are drawn in keeps a link with more mutual "
                "information"
            )
        plans[table.child].passed.append((table.tokens, why))


def _forest_beside_history(
    tables: List[_Table],
    plans: Mapping[str, ColumnPlan],
    determined: Set[str],
    history: SetByHistory,
) -> Tuple[List[_Table], List[Any]]:
    """The tables the forest is chosen from and its links, none of which a history file rules out.

    Where the forest would draw a link plan refuses beside the history
    (:meth:`SetByHistory.refused`), the tables of that link are left out, each with the reason, and
    the forest is chosen again from the rest, until plan takes every link of it.
    """
    parents = {name for name, plan in plans.items() if _parent_levels(plan) is not None}
    while tables:
        categorical = {name for name in parents if name not in determined}
        leaves = {table.child for table in tables if table.child not in categorical}
        scored = [(_information(table), table.parent, table.child) for table in tables]
        edges = _oriented_forest(scored, tables, plans, categorical, leaves)
        refused = {
            frozenset((edge.parent, edge.child)): why
            for edge in edges
            if (why := history.refused(edge.parent, edge.child)) is not None
        }
        if not refused:
            return tables, edges
        kept: List[_Table] = []
        for table in tables:
            reason = refused.get(frozenset((table.parent, table.child)))
            if reason is None:
                kept.append(table)
            else:
                plans[table.child].passed.append((table.tokens, reason))
        tables = kept
    return [], []


def _drawable(
    tables: Sequence[_Table], parent: str, child: str, plans: Mapping[str, ColumnPlan]
) -> bool:
    """Whether an edge *parent* -> *child* has a table to draw from: its own, or one read back."""
    for table in tables:
        if (table.parent, table.child) == (parent, child):
            return True
        levels = plans[table.parent].level_names or ()
        if (table.child, table.parent) == (parent, child) and set(table.counts) == set(levels):
            return not table.numeric
    return False


def _oriented_forest(
    scored: Sequence[Tuple[Decimal, str, str]],
    tables: Sequence[_Table],
    plans: Mapping[str, ColumnPlan],
    categorical: Set[str],
    leaves: Set[str],
) -> List[Any]:
    """The Chow-Liu forest, each tree rooted where most of its links can be drawn.

    A tree factorises the same whichever column is its root, but a link is drawn
    from the profile's own table only in the table's direction, or read the other
    way when every group of it is published (:func:`_transposed`). So each tree
    is re-rooted at the column that leaves the most links drawable, the first in
    name order of equals.
    """
    edges = list(spanning_forest(scored, categorical=categorical, numeric=leaves))
    by_pair: Dict[Tuple[str, str], List[_Table]] = {}
    for table in tables:
        by_pair.setdefault((table.parent, table.child), []).append(table)
        by_pair.setdefault((table.child, table.parent), []).append(table)
    known: Dict[Tuple[str, str], bool] = {}

    def drawable(parent: str, child: str) -> bool:
        """:func:`_drawable` over the pair's own tables, worked out once per direction."""
        if (parent, child) not in known:
            pair = by_pair.get((parent, child), [])
            known[(parent, child)] = _drawable(pair, parent, child, plans)
        return known[(parent, child)]

    neighbours: Dict[str, Set[str]] = {}
    for edge in edges:
        neighbours.setdefault(edge.parent, set()).add(edge.child)
        neighbours.setdefault(edge.child, set()).add(edge.parent)
    seen: Set[str] = set()
    result: List[Any] = []
    for start in sorted(neighbours):
        if start in seen:
            continue
        component: Set[str] = set()
        stack = [start]
        while stack:
            node = stack.pop()
            if node not in component:
                component.add(node)
                stack.extend(neighbours.get(node, ()))
        seen |= component
        inside = [item for item in scored if item[1] in component and item[2] in component]
        best: Optional[List[Any]] = None
        best_count = -1
        for root in sorted(name for name in component if name in categorical):
            tree = list(
                spanning_forest(
                    inside,
                    categorical=categorical & component,
                    numeric=leaves & component,
                    root=root,
                )
            )
            count = sum(1 for edge in tree if drawable(edge.parent, edge.child))
            if count > best_count:
                best, best_count = tree, count
        result.extend(best or [edge for edge in edges if edge.child in component])
    return result


def _best(tables: Sequence[_Table], one: str, other: str) -> Optional[_Table]:
    """The table of the pair with the most mutual information, the parent's own first."""
    pair = [table for table in tables if {table.parent, table.child} == {one, other}]
    if not pair:
        return None
    pair.sort(key=lambda table: (table.parent != one, -_information(table)))
    return pair[0]


def _refusal(
    name: str,
    statistic: Mapping[str, Any],
    plans: Mapping[str, ColumnPlan],
    kinds: Mapping[str, LogicalKind],
    determined: Set[str],
    by_number: bool = False,
    cliqued: AbstractSet[str] = frozenset(),
) -> Optional[str]:
    """Why a grouped statistic can be no ``given`` of the column, or ``None`` when it can."""
    parent = str(statistic.get("groupBy"))
    if name in cliqued:
        return "a clique draws this column, so it is drawn given no other statistic"
    if parent in cliqued:
        return f"a clique draws {printable(parent)}, so no column is drawn given it"
    if name in determined:
        return "a rule of the contract sets this column, so it is not drawn"
    if parent in determined:
        return f"a rule of the contract sets {printable(parent)}, so no column is drawn given it"
    plan = plans[name]
    if plan.fixed is not None:
        return f"the column is {plan.fixed}, which is never drawn given another"
    other = plans.get(parent)
    if by_number and (other is None or not other.int_levels):
        return BY_NUMBER
    if other is None or kinds.get(parent) not in _CATEGORICAL:
        return f"{printable(parent)} is not a categorical column of this table"
    if other.fixed is not None:
        return f"{printable(parent)} is {other.fixed}, so no column is drawn given it"
    if "nullFraction" in other.declaration:
        return (
            f"{printable(parent)} holds nulls, and the column another is drawn given holds "
            "none (FLX-3402)"
        )
    if other.level_names is None:
        return f"the profile does not publish the levels {printable(parent)} draws"
    groups = statistic.get("groups")
    keys = {
        str(group.get("group"))
        for group in (groups if isinstance(groups, list) else ())
        if isinstance(group, Mapping)
    }
    if not keys <= set(other.level_names):
        return f"its groups are not levels {printable(parent)} draws"
    return None
