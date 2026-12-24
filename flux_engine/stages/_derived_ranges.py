# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""A derived column whose date can take it out of the range its contract declares (ADR 0024).

A contract ``derive`` sets its column on every row, so nothing cuts the column to its declared
``range``: a month counted from a constant date leaves 0 to 11 on every row whose date lies past the
year. ``verify`` counts those rows after the run. :func:`derived_range_notes` says it at ``plan``, for a
derive that reads one DATE column and nothing else, where the column is drawn from its own
statistics: the derive is evaluated, by the evaluator that sets the column, on the days the draw can
give. It is advice, never a refusal, since a run nobody verifies keeps its rows.
"""

from __future__ import annotations

import math
from datetime import date
from fractions import Fraction
from typing import TYPE_CHECKING, AbstractSet, Any, Callable, List, Optional, Sequence, Tuple

from flux_engine.core.canonical import nfc
from flux_engine.generator.declared_range import ColumnRange, declared_ranges_of
from flux_engine.generator.rules import FORM_DERIVE, ORIGIN_CONTRACT, PlannedRule
from flux_engine.generator.statistics import DATE_EPOCH_ORDINAL, ColumnStatistics
from flux_engine.seam.contract import CompiledColumn, LogicalKind

if TYPE_CHECKING:
    from flux_engine.generator.rows import GeneratorPlan
    from flux_engine.seam.resolve import ResolvedEmit

__all__ = ["MOST_DAYS", "derived_range_notes"]

#: The most days a derive is evaluated on. A longer draw is looked at on this many days, spread
#: evenly over it with both ends, so a plan costs no more for a long window.
MOST_DAYS = 1000

#: The first and the last day of a run of days, both held, as days since 1970-01-01.
_Span = Tuple[int, int]


def derived_range_notes(
    resolved: "ResolvedEmit", plan: "GeneratorPlan", set_elsewhere: AbstractSet[str]
) -> Tuple[str, ...]:
    """One sentence for each derived column of *resolved* that a drawn date can take out of its range.

    *set_elsewhere* names the columns that something other than their own statistics sets: a key, a
    relationship, a history or a projection. Such a date, one a rule sets and one a generator plugin
    makes are not read.
    """
    if plan.rules is None or plan.projected:
        return ()
    ranges = {
        nfc(held.column): held
        for held in declared_ranges_of(resolved.expose, resolved.compile_planned())
    }
    columns = {nfc(item.column.name): item for item in plan.columns}
    generated = () if plan.plugin is None else plan.plugin.names
    skipped = {nfc(name) for name in (*set_elsewhere, *plan.rules.determined, *generated)}
    notes: List[str] = []
    for rule in plan.rules.rules:
        name = _one_column_read(rule)
        held = ranges.get(nfc(rule.column or ""))
        item = columns.get(name) if name is not None else None
        if held is None or item is None or name in skipped:
            continue
        spans = _drawn_days(item.column, item.statistics)
        if not spans:
            continue
        found = _counted(rule, item.column.name, held, spans)
        if found is not None:
            notes.append(f"note: {resolved.expose_id}.{found}")
    return tuple(notes)


def _one_column_read(rule: PlannedRule) -> Optional[str]:
    """The one column of its own row a contract's unconditional derive reads, or ``None``."""
    if rule.form != FORM_DERIVE or rule.origin != ORIGIN_CONTRACT or len(rule.reads) != 1:
        return None
    if rule.when is not None or rule.paths or rule.windowed or rule.previous or rule.summary:
        return None
    return nfc(rule.reads[0])


def _drawn_days(column: CompiledColumn, statistics: ColumnStatistics) -> List[_Span]:
    """The runs of days a DATE column's own draw can give, in order; none when its draw has no span."""
    if column.logical_type.kind is not LogicalKind.DATE:
        return []
    edges = statistics.bins
    if edges is None:
        if statistics.range_min is None or statistics.range_max is None:
            return []
        return _of_the_calendar(
            [(math.ceil(statistics.range_min), math.floor(statistics.range_max))]
        )
    given = statistics.bin_weights_given
    tables = [statistics.bin_weights] if given is None else list(given.values())
    last = len(edges) - 2
    found: List[_Span] = []
    for index in range(last + 1):
        if not any(table is not None and table[index] > 0 for table in tables):
            continue
        top = math.floor(edges[index + 1]) if index == last else math.ceil(edges[index + 1]) - 1
        first = math.ceil(edges[index])
        found.append((first, top))
    return _of_the_calendar(found)


def _of_the_calendar(spans: Sequence[_Span]) -> List[_Span]:
    """*spans* cut to the days a calendar date can name, without the ones that hold none."""
    first_day, last_day = date.min.toordinal(), date.max.toordinal()
    cut = [
        (max(first, first_day - DATE_EPOCH_ORDINAL), min(last, last_day - DATE_EPOCH_ORDINAL))
        for first, last in spans
    ]
    return [(first, last) for first, last in cut if first <= last]


def _days_looked_at(spans: Sequence[_Span]) -> List[int]:
    """Every day of *spans*, or :data:`MOST_DAYS` of them spread evenly, both ends included."""
    total = sum(last - first + 1 for first, last in spans)
    if total <= MOST_DAYS:
        return [day for first, last in spans for day in range(first, last + 1)]
    found: List[int] = []
    current, before = 0, 0
    for position in range(MOST_DAYS):
        index = position * (total - 1) // (MOST_DAYS - 1)
        while index - before > spans[current][1] - spans[current][0]:
            before += spans[current][1] - spans[current][0] + 1
            current += 1
        found.append(spans[current][0] + index - before)
    return found


def _counted(
    rule: PlannedRule,
    source: str,
    held: ColumnRange,
    spans: Sequence[_Span],
) -> Optional[str]:
    """What the note says of *rule*, or ``None`` when no day looked at leaves the range."""
    value_on = _evaluator(rule.text, source)
    if value_on is None:
        return None
    days = _days_looked_at(spans)
    outside = sum(1 for day in days if _leaves(value_on(day), held))
    if not outside:
        return None
    total = sum(last - first + 1 for first, last in spans)
    looked_at = (
        f"{outside} of these {total} days give"
        if len(days) == total
        else f"{outside} of the {len(days)} days looked at, of {total}, give"
    )
    return (
        f"{held.column} can leave the contract's range {held.text}: it is derived from {source} "
        f"({rule.text}), which is drawn from {_spelled(spans[0][0])} to {_spelled(spans[-1][1])}, "
        f"and {looked_at} a value outside it; verify counts the rows outside the range"
    )


def _spelled(day: int) -> str:
    return date.fromordinal(day + DATE_EPOCH_ORDINAL).isoformat()


def _evaluator(text: str, column: str) -> Optional[Callable[[int], Any]]:
    """What *text* gives a row whose DATE *column* holds a day, by the evaluator a run sets it with."""
    from flux_engine.expr2 import Side, check, parse
    from flux_engine.expr2.check import VALUE
    from flux_engine.expr2.errors import Expr2Error
    from flux_engine.expr2.rows import Rows
    from flux_engine.expr2.scope import model_from_json

    model = model_from_json({"exposes": {"e": {"columns": {column: {"type": "date"}}}}})
    try:
        checked = check(parse(text, side=Side.CORE), model, "e", position=VALUE)
    except Expr2Error:
        return None

    def value_on(day: int) -> Any:
        try:
            held = date.fromordinal(day + DATE_EPOCH_ORDINAL)
            return checked.evaluate(Rows(model, {"e": [{column: held}]}).row("e", 0))
        except (Expr2Error, ArithmeticError, ValueError):
            return None

    return value_on


def _leaves(value: Any, held: ColumnRange) -> bool:
    """Whether *value* lies outside *held*, as ``verify`` reads the range; NULL is never outside."""
    if value is None:
        return False
    if held.kind == "date":
        if not isinstance(value, date):
            return False
        text = value.isoformat()[:10]
        return (held.low is not None and text < held.low) or (
            held.high is not None and text > held.high
        )
    if held.kind != "number":
        return False
    try:
        number = Fraction(value)
    except (TypeError, ValueError):
        return False
    below = held.low is not None and (number < held.low or (held.low_strict and number == held.low))
    above = held.high is not None and (
        number > held.high or (held.high_strict and number == held.high)
    )
    return bool(below or above)
