# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""A number column's grouped draw and its histogram checks, held to the range its contract declares.

``init`` clips a column's own bins to its contract's range (ADR 0014 section 3), and two things come
after it. A column drawn given another takes the bins of the grouped statistic, which can reach past
the range again: :func:`hold_given_bins` cuts them as the column's own are. And a cut can take away so
many of the records the profile published that the run cannot meet the histogram it is scored on:
:func:`drop_missed_histograms` leaves such a property out and says why. A draw inside the range, and a
property the cut draw meets within its own margin, keep what they have.
"""

from __future__ import annotations

import math
from decimal import Decimal
from fractions import Fraction
from typing import (
    AbstractSet,
    Any,
    Callable,
    Dict,
    List,
    Mapping,
    NamedTuple,
    Optional,
    Sequence,
    Tuple,
)

from flux_engine.author.basis import Label, assumed
from flux_engine.author.columns import (
    ColumnContext,
    ColumnPlan,
    PropertyPlan,
    contract_bounds,
    count_cells,
    exact_text,
    grid_step,
    share_texts,
)
from flux_stats.definitions import MARGINAL_HISTOGRAM
from flux_stats.noise import sampling_widening

__all__ = ["drop_missed_histograms", "hold_given_bins"]

_GIVEN = "binWeightsGiven"
_HISTOGRAM = MARGINAL_HISTOGRAM.identifier

#: Why the bins and weights of a column drawn given another are not the published ones.
_GIVEN_CUT = (
    "The grouped counts of the column reach past the range its contract declares: its bins are cut "
    "at the range, each group keeps the weights of what is left, and a group with no record left "
    "inside is drawn evenly over it."
)
#: Why a histogram property of a column is left out.
_MISSED = (
    "The range the contract declares leaves out so many of the records the profile counts that no "
    "draw inside it meets the published histogram within its margin, so no histogram property is "
    "written for the column{grouped}."
)


class _Bin(NamedTuple):
    """A bin of a draw as the grid values it holds, first and last included, and its place."""

    place: int
    first: Fraction
    last: Fraction


def _bins_held(edges: Sequence[Fraction], step: Fraction) -> List[_Bin]:
    """The grid values each bin over *edges* holds: half open, the last one closed."""
    last_bin = len(edges) - 2
    found: List[_Bin] = []
    for index in range(last_bin + 1):
        first = math.ceil(edges[index] / step) * step
        top = edges[index + 1]
        last = (
            math.floor(top / step) * step
            if index == last_bin
            else math.ceil(top / step) * step - step
        )
        found.append(_Bin(index, first, last))
    return found


def _numbers(values: Any) -> List[Fraction]:
    return [Fraction(Decimal(str(value))) for value in values]


# ---------------------------------------------------------------------------
# The bins of a column drawn given another
# ---------------------------------------------------------------------------


def hold_given_bins(
    columns: Sequence[ColumnPlan],
    contexts: Mapping[str, ColumnContext],
    drawn_by_cliques: AbstractSet[str] = frozenset(),
) -> None:
    """Cut the bins of each number column drawn given one other at its contract's range.

    A column of *drawn_by_cliques* keeps its bins: a clique whose edges leave the range is not drawn.
    """
    for plan in columns:
        context = contexts.get(plan.name)
        table = plan.declaration.get(_GIVEN)
        bounds = contract_bounds(context) if context is not None else None
        if plan.name in drawn_by_cliques or not isinstance(plan.declaration.get("given"), str):
            continue
        if context is not None and bounds is not None and isinstance(table, dict):
            _hold_one(plan, table, bounds, Fraction(grid_step(context)))


def _hold_one(
    plan: ColumnPlan,
    table: Mapping[str, Sequence[Any]],
    bounds: Tuple[Optional[Fraction], Optional[Fraction]],
    step: Fraction,
) -> None:
    """Cut *plan*'s bins at *bounds* and keep, in each group, the weights of the bins that stay."""
    edges = _numbers(plan.declaration["bins"])
    weights = {level: _numbers(row) for level, row in table.items()}
    low = bounds[0] if bounds[0] is not None else edges[0]
    high = bounds[1] if bounds[1] is not None else edges[-1]
    kept: List[_Bin] = []
    cuts_records = False
    for item in _bins_held(edges, step):
        inside = _Bin(item.place, max(item.first, low), min(item.last, high))
        if (inside.first, inside.last) != (item.first, item.last) and item.first <= item.last:
            cuts_records |= any(row[item.place] > 0 for row in weights.values())
        if inside.first <= inside.last:
            kept.append(inside)
    if not cuts_records or not kept:
        return  # every row lies inside already, or the range holds none of these bins
    whole = _bins_held(edges, step)
    start = edges[kept[0].place] if kept[0] == whole[kept[0].place] else kept[0].first
    tops = [edges[item.place] for item in kept[1:]]
    tops.append(edges[-1] if kept[-1] == whole[-1] else kept[-1].last)
    merged = None
    if len(kept) > 1 and kept[-1].first == tops[-1]:
        # One value is all the last bin holds: the bin before it closes on that value.
        tops = [*tops[:-2], kept[-1].first]
        kept = kept[:-1]
        merged = kept[-1].place
    if kept[0].first == tops[-1]:
        return _draw_one_value(plan, kept[0].first)
    held = {level: _kept_shares(row, kept, tops, merged, step) for level, row in weights.items()}
    plan.declaration["bins"] = [exact_text(edge) for edge in (start, *tops)]
    plan.declaration[_GIVEN] = {level: share_texts(shares) for level, shares in held.items()}
    _relabel(plan, ("bins", _GIVEN), ("bins", _GIVEN))
    return None


def _kept_shares(
    row: Sequence[Fraction],
    kept: Sequence[_Bin],
    tops: Sequence[Fraction],
    merged: Optional[int],
    step: Fraction,
) -> List[Fraction]:
    """One group's shares over the bins kept: its weights there, or their widths when it has none.

    *merged* is the bin that took the weight of the last one, which held one value.
    """
    shares = [row[item.place] for item in kept]
    if merged is not None:
        shares[-1] += row[merged + 1]
    total = sum(shares, Fraction(0))
    if total <= 0:
        widths = [
            (top - item.first) / step + (1 if position == len(kept) - 1 else 0)
            for position, (item, top) in enumerate(zip(kept, tops, strict=True))
        ]
        shares, total = widths, sum(widths, Fraction(0))
    return [share / total for share in shares]


def _draw_one_value(plan: ColumnPlan, value: Fraction) -> None:
    """The range leaves one value: the column holds it, given nothing."""
    for key in ("bins", _GIVEN, "given"):
        plan.declaration.pop(key, None)
    plan.declaration["levels"] = {exact_text(value): "1"}
    _relabel(plan, ("bins", _GIVEN), ("levels",))


def _relabel(plan: ColumnPlan, gone: Sequence[str], fresh: Sequence[str]) -> None:
    """Label what *plan* now declares under *fresh* with the cut, and keep what the old labels read."""
    known = {tokens for tokens, _ in plan.reads}
    for label in plan.labels:
        if label.tokens[0] in gone and label.basis.statistic is not None:
            tokens = label.basis.statistic[0]
            if tokens not in known:
                known.add(tokens)
                plan.reads.append(
                    (tokens, "its value places the bins the declared range then cuts")
                )
    plan.labels = [label for label in plan.labels if label.tokens[0] not in gone]
    plan.labels += [Label((key,), assumed(_GIVEN_CUT)) for key in fresh]
    plan.assumptions.append(_GIVEN_CUT)
    plan.choices.append(_GIVEN_CUT)


# ---------------------------------------------------------------------------
# The histogram properties a cut draw cannot meet
# ---------------------------------------------------------------------------


def drop_missed_histograms(
    expose: Any, withdraw: Callable[[Any, ColumnPlan, Sequence[PropertyPlan]], None]
) -> None:
    """Leave out each histogram property of *expose* its contract's range puts out of the draw's reach.

    Only a column whose range cuts records the profile published is read. What the draw gives each
    published cell is compared with the published share, as ``verify`` compares a run: over the
    cells the profile published, within the property's tolerance and the widening of its sampling.
    """
    for plan in expose.columns:
        context = expose.contexts.get(plan.name)
        bounds = contract_bounds(context) if context is not None else None
        if context is None or bounds is None or plan.name in expose.drawn_by_cliques:
            continue
        step = Fraction(grid_step(context))
        missed = [
            prop
            for prop in plan.properties
            if prop.document.get("property") == "marginalHistogram"
            and _is_missed(plan, prop, context, bounds, step, expose.rows)
        ]
        if missed:
            withdraw(expose, plan, missed)
            grouped = "" if any("groupBy" not in item.document for item in missed) else " by group"
            sentence = _MISSED.format(grouped=grouped)
            plan.choices.append(sentence)
            plan.assumptions.append(sentence)
            expose.assumptions.append((plan.name, sentence))


def _is_missed(
    plan: ColumnPlan,
    prop: PropertyPlan,
    context: ColumnContext,
    bounds: Tuple[Optional[Fraction], Optional[Fraction]],
    step: Fraction,
    rows: int,
) -> bool:
    """Whether the draw lies past the margin of *prop* in one of the groups the profile published."""
    statistic = _statistic_of(prop, context.entry)
    if statistic is None:
        return False
    cells = _bins_held(_numbers(statistic["bins"]), step)
    margin = Fraction(Decimal(str(prop.document["tolerance"]["max"])))
    sizes = {
        str(group.get("group")): Fraction(group["k"])
        for group in statistic["groups"]
        if isinstance(group, Mapping) and isinstance(group.get("k"), int)
    }
    records = sum(sizes.values(), Fraction(0))
    # `verify` counts the rows that hold a value.
    filled = rows * (1 - Fraction(Decimal(str(plan.declaration.get("nullFraction", "0")))))
    for group in statistic["groups"]:
        published = [cell.count for cell in count_cells(group, "binCounts")]
        name = str(group.get("group"))
        if len(published) != len(cells) or not _cuts_records(cells, published, bounds):
            continue
        drawn = _drawn_shares(plan, name, cells, step, context.entry)
        if drawn is None or records <= 0 or name not in sizes:
            continue
        known = [index for index, count in enumerate(published) if count is not None]
        held = sum((drawn[index] for index in known), Fraction(0))
        total = sum(published[index] or 0 for index in known)
        if held <= 0 or total <= 0:
            continue
        shares = [Fraction(published[index] or 0, total) for index in known]
        distance = sum(abs(drawn[i] / held - s) for i, s in zip(known, shares, strict=True)) / 2
        reached = max(math.floor(filled * sizes[name] / records * held), 1)
        widening = sampling_widening(
            len(known),
            reached,
            max(shares),
            exact_allocation=plan.declaration.get("allocation") == "exact",
        )
        if distance > margin + widening:
            return True
    return False


def _statistic_of(
    prop: PropertyPlan, entry: Optional[Mapping[str, Any]]
) -> Optional[Mapping[str, Any]]:
    """The published histogram *prop* is scored against: the same bins, grouped by the same column."""
    listed = entry.get("statistics") if isinstance(entry, Mapping) else None
    for item in listed if isinstance(listed, list) else ():
        if (
            isinstance(item, Mapping)
            and item.get("definition") == _HISTOGRAM
            and "groupByLink" not in item
            and "noise" not in item
            and "per" not in item
            and item.get("groupBy") == prop.document.get("groupBy")
            and isinstance(item.get("groups"), list)
            and [str(edge) for edge in item.get("bins", ())]
            == [str(edge) for edge in prop.document.get("bins", ())]
        ):
            return item
    return None


def _cuts_records(
    cells: Sequence[_Bin],
    published: Sequence[Optional[int]],
    bounds: Tuple[Optional[Fraction], Optional[Fraction]],
) -> bool:
    """Whether the range leaves out values of a cell that holds records, or of one withheld."""
    low, high = bounds
    return any(
        count != 0
        and cell.first <= cell.last
        and ((low is not None and cell.first < low) or (high is not None and cell.last > high))
        for cell, count in zip(cells, published, strict=True)
    )


def _drawn_shares(
    plan: ColumnPlan,
    group: str,
    cells: Sequence[_Bin],
    step: Fraction,
    entry: Optional[Mapping[str, Any]],
) -> Optional[List[Fraction]]:
    """The share of the column's draw that falls in each of *cells*, or ``None`` when it is not known.

    In the *group* a grouped histogram counts, or over all rows for the empty one, where a column
    drawn given another mixes its groups in the sizes its grouped histogram publishes.
    """
    declared = plan.declaration
    levels = declared.get("levels")
    if isinstance(levels, Mapping):
        try:
            points = {Fraction(Decimal(str(name))): weight for name, weight in levels.items()}
        except ArithmeticError:
            return None
        return _normalised(
            [
                sum(
                    (
                        Fraction(Decimal(str(weight)))
                        for value, weight in points.items()
                        if cell.first <= value <= cell.last
                    ),
                    Fraction(0),
                )
                for cell in cells
            ]
        )
    if not isinstance(declared.get("bins"), list):
        return None
    pieces = _bins_held(_numbers(declared["bins"]), step)
    table = declared.get(_GIVEN)
    if not isinstance(table, Mapping):
        weights = declared.get("binWeights")
        return None if weights is None else _shares(pieces, _numbers(weights), cells, step)
    if group:
        return _shares(pieces, _numbers(table[group]), cells, step) if group in table else None
    sizes = _group_sizes(entry, str(declared.get("given")))
    if not set(table) <= set(sizes):
        return None
    mixed = [Fraction(0)] * len(cells)
    for level, row in table.items():
        found = _shares(pieces, _numbers(row), cells, step)
        if found is None:
            return None
        mixed = [held + sizes[level] * share for held, share in zip(mixed, found, strict=True)]
    return _normalised(mixed)


def _group_sizes(entry: Optional[Mapping[str, Any]], given: str) -> Dict[str, Fraction]:
    """The records of each group of the histogram that counts the column by *given*."""
    listed = entry.get("statistics") if isinstance(entry, Mapping) else None
    for item in listed if isinstance(listed, list) else ():
        if isinstance(item, Mapping) and item.get("groupBy") == given and "per" not in item:
            if item.get("definition") == _HISTOGRAM and isinstance(item.get("groups"), list):
                return {
                    str(group.get("group")): Fraction(group["k"])
                    for group in item["groups"]
                    if isinstance(group, Mapping) and isinstance(group.get("k"), int)
                }
    return {}


def _shares(
    pieces: Sequence[_Bin], weights: Sequence[Fraction], cells: Sequence[_Bin], step: Fraction
) -> Optional[List[Fraction]]:
    """What a draw of *weights* over *pieces*, even over each piece's values, gives each of *cells*."""
    found = [Fraction(0)] * len(cells)
    for piece, weight in zip(pieces, weights, strict=True):
        if weight <= 0 or piece.first > piece.last:
            continue
        values = (piece.last - piece.first) / step + 1
        for position, cell in enumerate(cells):
            first, last = max(piece.first, cell.first), min(piece.last, cell.last)
            if first <= last:
                found[position] += weight * ((last - first) / step + 1) / values
    return _normalised(found)


def _normalised(shares: Sequence[Fraction]) -> Optional[List[Fraction]]:
    total = sum(shares, Fraction(0))
    return [share / total for share in shares] if total > 0 else None
