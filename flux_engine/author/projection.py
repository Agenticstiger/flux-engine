# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The ``snapshots``, ``events`` and ``periods`` entries ``fluxsim init`` writes from the contract (ADR 0027 section 9).

For each versioned expose that ``init`` gives a history, :func:`project` reads the contract's other
exposes, the ones without a validity window:

* **a snapshot** when the expose's primary entity is the history's natural entity and every column
  it declares is a column of the history's expose, of the same name and type;
* **change events** when it has a to-one relationship whose ``toColumns`` are the natural entity, a
  column whose declared levels lie within ``c``, ``u`` and ``d``, and a ``defaultAggTimeDimension``;
  ``before_<c>`` and ``after_<c>`` map each history column ``<c>`` that the expose declares;
* **periodic rows** when it has such a relationship, exactly one DATE dimension that declares a
  ``timeGranularity``, and no column of those levels. Its primary key must be a whole-number column
  (ADR 0027 section 5).

An expose that meets part of a rule is not projected: it is recorded as unused, with the part it
misses (ADR 0014). A projected emit declares no ``rows``, since its rows follow from the history.
A profile publishes no lag of a projection, so none is written, and an events entry writes one row
per change. A periods entry reads its emit's profile table: when the period column publishes its
histogram, the months it covers bound the periods (``from`` and ``through``); the emit's published
rows per entity, over the pairs per entity a plan of the bundle holds, give the rows a pair takes;
and the levels of its one categorical column of its own are its kinds (:func:`count_periods`).
Under the contract's end marker each kind's ``when`` leaves the marked version out
(:func:`with_end_marker`). A profile's count of an events emit's rows per entity follows from the
history, and so does a periodic emit's when its kinds cannot read it, so it is unused, and
:func:`say_per_entity` gives the reason.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import Decimal, localcontext
from fractions import Fraction
from typing import Any, Callable, Dict, FrozenSet, List, Mapping, Optional, Sequence, Set, Tuple

from flux_engine.author.basis import Label, assumed
from flux_engine.author.children import children_histogram_pointer
from flux_engine.author.columns import ColumnPlan, share_texts
from flux_engine.author.history import (
    Published,
    profile_relationship,
    restate_assumptions,
    structural_record,
)
from flux_engine.core.clock import parse_rfc3339_ms
from flux_engine.expr2.ast import And, Column, IsDistinctFrom, unparse
from flux_engine.expr2.functions import add_months
from flux_engine.expr2.parser import Side, parse
from flux_engine.expr2.rules import _literal
from flux_engine.seam.contract import CompiledColumn, LogicalKind, compile_expose
from flux_engine.seam.keys import ExposeKeys
from flux_engine.seam.projections import EVENTS_KEY, PERIODS_KEY, SNAPSHOTS_KEY, _reads_as
from flux_stats.definitions import LEVEL_HISTOGRAM, MARGINAL_HISTOGRAM, MEAN

__all__ = [
    "DateSpan",
    "HistoryTarget",
    "LevelSplit",
    "PeriodReading",
    "Projected",
    "ProjectionSource",
    "count_periods",
    "count_shape",
    "follow_history",
    "history_target",
    "keep_declared_ops",
    "project",
    "published_period_range",
    "release_counts",
    "say_per_entity",
    "span_primary_key",
    "with_end_marker",
]

_OPS = ("c", "u", "d")
_INSTANTS = (LogicalKind.DATE, LogicalKind.TIMESTAMP)
_GRAINS = ("day", "week", "month", "quarter", "year")

#: What a note says of a projection that is written.
_ROWS_REASON = (
    "the emit is projected from a history, so its rows follow from the history and the "
    "published rowCount is not read"
)


@dataclass(frozen=True)
class HistoryTarget:
    """One expose ``init`` gave a ``history``: its natural entity and its columns, by name."""

    expose_id: str
    natural: Tuple[str, ...]
    columns: Mapping[str, CompiledColumn]
    #: The exposeId the history's ``parent`` is laid out under, ``None`` when it writes no ``parent``.
    parent: Optional[str] = None
    #: The history's ``until``, the horizon its versions start before, ``None`` when it writes none.
    until: Optional[str] = None
    #: The history's validity start column, ``None`` when the contract names none.
    start: Optional[str] = None
    #: Whether the history ends entities (``end`` is written): a ``d`` event is then dated by a version's end.
    closes: bool = False
    #: Each required column of the history that is the one-column foreign key of a to-one
    #: relationship, with every (expose, toColumns) such a relationship reaches: the key every
    #: version of an entity holds there is a key of each of them, and never NULL.
    keyed: Mapping[str, FrozenSet[Tuple[str, Tuple[str, ...]]]] = field(default_factory=dict)
    #: The column and the level (as text) the history's marked last version holds, when the
    #: history ends entities by the contract's end marker (``end`` as ``finalVersion``).
    marker: Optional[Tuple[str, str]] = None


@dataclass(frozen=True)
class DateSpan:
    """Where a DATE column's values lie: what its contract declares and what the profile publishes.

    ``declared`` is the first and last day of the contract's ``range`` (each ``None`` when the
    contract names no such end), ``published`` the profile's span in milliseconds, or ``None``.
    """

    declared: Tuple[Optional[int], Optional[int]] = (None, None)
    published: Optional[Tuple[int, int]] = None

    def days(self) -> Tuple[Optional[int], Optional[int]]:
        """The first and last day: each end from the contract's range, else from the published span."""
        first, last = self.declared
        if self.published is not None:
            first = self.published[0] // _DAY_MS if first is None else first
            last = self.published[1] // _DAY_MS if last is None else last
        return first, last


@dataclass(frozen=True)
class ProjectionSource:
    """What :func:`project` reads of one expose that has no validity window.

    ``keys`` is the expose's keys, ``counts`` the ``counts`` entries written over its
    relationships. A projected emit takes none: :func:`release_counts` gives the statistic to the
    history's parent.
    """

    expose_id: str
    contract_expose: Mapping[str, Any]
    keys: ExposeKeys
    counts: Tuple[Mapping[str, Any], ...] = ()
    #: The expose's profile table, ``None`` when the profile has none.
    table: Optional[Mapping[str, Any]] = None
    #: The run's ``timeBounds`` as RFC 3339 text, ``None`` when no periods entry may read the table.
    window: Optional[Tuple[str, str]] = None
    #: The span of each DATE column that has one, by column name.
    spans: Mapping[str, DateSpan] = field(default_factory=dict)
    #: Its columns that a key, a derive, a dependency, a copy or a clique already sets.
    blocked: FrozenSet[str] = frozenset()


@dataclass
class Projected:
    """The projections written, and what is said of the exposes that meet only part of a rule."""

    snapshots: List[Dict[str, Any]] = field(default_factory=list)
    events: List[Dict[str, Any]] = field(default_factory=list)
    periods: List[Dict[str, Any]] = field(default_factory=list)
    #: Each projected emit, with the reason its published ``rowCount`` is not read.
    emits: Dict[str, str] = field(default_factory=dict)
    #: Subject and sentence, for what is unused and for the columns a mapping leaves out.
    notes: List[Tuple[str, str]] = field(default_factory=list)
    #: Each projected emit with the history it follows and the columns that hold that history's
    #: values, which the run does not draw from the emit's own statistics.
    carried: Dict[str, Tuple[str, Tuple[str, ...]]] = field(default_factory=dict)
    #: Each ``counts`` entry written over a relationship of an emit that is now projected, by emit.
    released: List[Tuple[str, Mapping[str, Any]]] = field(default_factory=list)
    #: Each periodic emit's one categorical column of its own and its published levels, by emit.
    levels: Dict[str, "LevelSplit"] = field(default_factory=dict)
    #: The periodic emits whose rows per pair wait for a count of the pairs a plan holds.
    wanting: List[str] = field(default_factory=list)
    #: Each periodic emit whose published rowCount gives its rows per pair, with how it is read.
    rows_read: Dict[str, str] = field(default_factory=dict)
    #: The periodic emits whose kinds take the published rows per entity.
    counted: Set[str] = field(default_factory=set)

    def declare_in(self, namespace: Dict[str, Any]) -> None:
        """Declare each entry list under its key, in emit order; none declares nothing."""
        for key, entries in (
            (SNAPSHOTS_KEY, self.snapshots),
            (EVENTS_KEY, self.events),
            (PERIODS_KEY, self.periods),
        ):
            if entries:
                namespace[key] = sorted(entries, key=lambda item: str(item["emit"]))


#: One rule of ADR 0027 section 9 read against an expose: ``None`` when the expose is not a
#: candidate for it, else the rule's name and what the expose misses of it (nothing when it is
#: written).
_Verdict = Optional[Tuple[str, List[str]]]


def _primary_columns(keys: ExposeKeys) -> Tuple[str, ...]:
    return tuple(entity.column for entity in keys.entities if entity.kind == "primary")


def _unused(projected: Projected, source: ProjectionSource, rule: str, misses: List[str]) -> None:
    projected.notes.append(
        (
            f"{source.expose_id}: {rule}",
            "unused, the expose meets only part of the rule: " + "; ".join(misses),
        )
    )


def _counted_misses(source: ProjectionSource, target: Optional[HistoryTarget]) -> List[str]:
    """What keeps a ``counts`` entry's foreign key from following the history.

    A projected emit takes the history's value in a column the history holds, so a counted
    relationship's foreign key follows the history only when the history has that column and the
    column holds keys of the parent expose: the history writes its ``parent`` over that expose, or
    declares a to-one relationship of its own over the same column to the same keys (a pick the
    history draws from the parent's rows, and carries from the entity's first version). Otherwise
    the column would hold the history's drawn values, which are no keys of the parent.
    """
    if target is None:
        return []
    names = {entry.get("relationship") for entry in source.counts}
    found: List[str] = []
    for item in source.keys.relationships:
        if item.name not in names:
            continue
        column = item.from_columns[0]
        if column not in target.columns:
            found.append(
                f"its column {column} is set by a counts entry, which a projected emit "
                f"refuses, and {target.expose_id} has no column of that name to take it from"
            )
        elif target.parent != item.target and (
            item.target,
            tuple(item.to_columns),
        ) not in target.keyed.get(column, frozenset()):
            held = (
                f"writes no parent over {item.target}"
                if target.parent is None
                else f"writes its parent over {target.parent}, not over {item.target}"
            )
            found.append(
                f"its column {column} is set by a counts entry, which a projected emit "
                f"refuses, and {target.expose_id} {held}, so the values it holds in {column} "
                f"are no keys of {item.target}"
            )
    return found


def _snapshot_misses(
    source: ProjectionSource,
    columns: Mapping[str, CompiledColumn],
    target: HistoryTarget,
) -> List[str]:
    """What the expose lacks to be the snapshot of *target*'s history; empty when it is one."""
    misses: List[str] = []
    for name, column in columns.items():
        held = target.columns.get(name)
        if held is None:
            misses.append(f"its column {name} is no column of {target.expose_id}")
        elif str(held.logical_type) != str(column.logical_type):
            misses.append(
                f"its column {name} is {column.logical_type} and {target.expose_id}'s is "
                f"{held.logical_type}"
            )
    return misses + _counted_misses(source, target)


def _as_snapshot(
    source: ProjectionSource,
    columns: Mapping[str, CompiledColumn],
    histories: Mapping[str, HistoryTarget],
    projected: Projected,
) -> _Verdict:
    """A snapshot of the first history whose natural entity is the expose's primary entity."""
    primary = _primary_columns(source.keys)
    verdict: _Verdict = None
    for target in histories.values():
        if primary != target.natural:
            continue
        misses = _snapshot_misses(source, columns, target)
        if not misses:
            projected.snapshots.append(
                {"emit": source.expose_id, "of": target.expose_id, "ended": "keep"}
            )
            projected.carried[source.expose_id] = (target.expose_id, tuple(columns))
            return "snapshots", []
        verdict = verdict or ("snapshots", misses)
    return verdict


_NO_RELATIONSHIP = (
    "it has no to-one relationship, that is no key of the expose, whose toColumns are the "
    "natural entity of an expose with a history"
)


def _followed(held: ExposeKeys, histories: Mapping[str, HistoryTarget]) -> Optional[Any]:
    """The first to-one relationship of *held* that is no key of the expose and reads a history's natural entity."""
    key_sets = {frozenset(key) for key in (*held.keys, *held.instant_keys)}
    for relationship in held.relationships:
        target = histories.get(relationship.target)
        if (
            target is not None
            and relationship.cardinality == "many_to_one"
            and frozenset(relationship.from_columns) not in key_sets
            and tuple(relationship.to_columns) == target.natural
        ):
            return relationship
    return None


def _relationship(
    source: ProjectionSource, histories: Mapping[str, HistoryTarget]
) -> Optional[HistoryTarget]:
    """The history of the first to-one relationship that is no key of the expose and reads its natural entity."""
    relationship = _followed(source.keys, histories)
    return None if relationship is None else histories[relationship.target]


def _default_time(expose: Mapping[str, Any]) -> Optional[str]:
    semantics = expose.get("semantics")
    column = semantics.get("defaultAggTimeDimension") if isinstance(semantics, Mapping) else None
    return column if isinstance(column, str) else None


def _op_columns(columns: Mapping[str, CompiledColumn]) -> List[str]:
    """The columns whose declared levels lie within ``c``, ``u`` and ``d``, in declared order."""
    return [
        name
        for name, column in columns.items()
        if column.enum_values and set(column.enum_values) <= set(_OPS)
    ]


def _mapped(
    columns: Mapping[str, CompiledColumn], target: HistoryTarget, side: str
) -> Tuple[Dict[str, str], List[str]]:
    """``before`` or ``after``: each declared ``<side>_<c>`` for a history column ``<c>``, and what is left out."""
    mapped: Dict[str, str] = {}
    skipped: List[str] = []
    for name, held in target.columns.items():
        column = columns.get(f"{side}_{name}")
        if column is None:
            continue
        if column.required:
            skipped.append(f"{column.name} is required, and an event writes NULL there")
        elif str(column.logical_type) != str(held.logical_type):
            skipped.append(
                f"{column.name} is {column.logical_type} and {target.expose_id}.{name} is "
                f"{held.logical_type}"
            )
        else:
            mapped[column.name] = name
    return mapped, skipped


def _events_misses(
    source: ProjectionSource,
    columns: Mapping[str, CompiledColumn],
    target: Optional[HistoryTarget],
) -> List[str]:
    misses: List[str] = []
    if target is None:
        misses.append(_NO_RELATIONSHIP)
    date = _default_time(source.contract_expose)
    if date is None or date not in columns or columns[date].logical_type.kind not in _INSTANTS:
        misses.append("it declares no defaultAggTimeDimension that is a DATE or TIMESTAMP column")
    return misses + _counted_misses(source, target)


def _can_end(entry: Mapping[str, Any]) -> bool:
    """Whether a run of the history *entry* can end an entity: by its ``end``, or with its parent.

    A share of zero ends none. Which parents end is the plan's to say, so a ``parent.lifetime`` can.
    """
    end, parent = entry.get("end"), entry.get("parent")
    if isinstance(end, Mapping) and str(end.get("share")).strip("0.") != "":
        return True
    return isinstance(parent, Mapping) and parent.get("lifetime") is True


def keep_declared_ops(
    projected: Projected,
    histories: Sequence[Mapping[str, Any]],
    columns_of: Callable[[str], Mapping[str, CompiledColumn]],
) -> None:
    """Give each events entry with no ``on`` the ops its op column declares, where a run would make another.

    That op would be a value the contract does not allow. A history makes ``c`` and ``u``, and ``d``
    only where it can end entities (:func:`_can_end`). An ``on`` that a history file gives stays as it is.
    """
    ending = {str(entry["emit"]) for entry in histories if _can_end(entry)}
    for entry in projected.events:
        if "on" in entry or entry.get("op") is None:
            continue
        column = columns_of(str(entry["emit"])).get(str(entry["op"]))
        declared = set(column.enum_values or ()) if column is not None else set()
        made = _OPS if str(entry["of"]) in ending else ("c", "u")
        kept = [code for code in _OPS if code in declared]
        if not kept or set(made) <= declared:
            continue
        entry["on"] = kept
        projected.notes.append(
            (
                f"{entry['emit']}: events on",
                f"set to {', '.join(kept)}, the only ops the contract declares for {entry['op']}",
            )
        )


def _events_entry(
    source: ProjectionSource,
    columns: Mapping[str, CompiledColumn],
    op: str,
    target: HistoryTarget,
    projected: Projected,
) -> Dict[str, Any]:
    entry: Dict[str, Any] = {
        "emit": source.expose_id,
        "of": target.expose_id,
        "date": _default_time(source.contract_expose),
        "op": op,
    }
    for side in ("before", "after"):
        mapped, skipped = _mapped(columns, target, side)
        if mapped:
            entry[side] = mapped
        for sentence in skipped:
            projected.notes.append(
                (
                    f"{source.expose_id}: events {side}",
                    f"{sentence}, so it is drawn as any column",
                )
            )
    limit = _events_when(source, columns, target, entry["date"], projected)
    if limit is not None:
        entry["when"] = limit
    return entry


#: The first and the last day, since 1970-01-01, a DATE can name.
_CALENDAR = ((date.min - date(1970, 1, 1)).days, (date.max - date(1970, 1, 1)).days)


def _day_text(day: int) -> str:
    return (date(1970, 1, 1) + timedelta(days=day)).isoformat()


def _events_when(
    source: ProjectionSource,
    columns: Mapping[str, CompiledColumn],
    target: HistoryTarget,
    name: str,
    projected: Projected,
) -> Optional[str]:
    """A ``when`` that keeps the events of the versions that start inside the date column's span.

    An event is dated at its version's start (``init`` writes no ``at`` or ``lag``), so a bound on
    the version's validity start holds exactly the events the column's declared range or published
    span holds. A history that ends entities dates a ``d`` event by a version's end, which one
    predicate on the version cannot hold with its ``c`` and ``u`` events: no ``when`` is written
    then, and the note says what the events would need.
    """
    span = source.spans.get(name)
    if span is None or source.window is None:
        return None
    first, last = span.days()
    begin, end = (parse_rfc3339_ms(text) for text in source.window)
    low = first if first is not None and first > begin // _DAY_MS else None
    high = last if last is not None and (last + 1) * _DAY_MS < end else None
    if low is None and high is None:
        return None
    if any(day is not None and not _CALENDAR[0] <= day <= _CALENDAR[1] for day in (low, high)):
        return None
    start = target.start
    held = target.columns.get(start) if start is not None else None
    if start is None or held is None:
        return None
    if held.logical_type.kind is not LogicalKind.DATE:
        return None
    if target.closes:
        projected.notes.append(
            (
                f"{source.expose_id}: events",
                f"{name} lies in a span the events are not limited to: {target.expose_id} ends "
                "entities, and a d event is dated by a version's end, so no condition on the "
                "version's start holds the c, u and d events together",
            )
        )
        return None
    column = unparse(Column(name=start), flux_side=True)
    parts = []
    if low is not None:
        parts.append(f"{column} >= DATE '{_day_text(low)}'")
    if high is not None:
        parts.append(f"{column} <= DATE '{_day_text(high)}'")
    return " AND ".join(parts)


def _as_events(
    source: ProjectionSource,
    columns: Mapping[str, CompiledColumn],
    histories: Mapping[str, HistoryTarget],
    projected: Projected,
) -> _Verdict:
    """Change events of the history the expose relates to, when a column holds ``c``, ``u`` and ``d``."""
    ops = _op_columns(columns)
    if not ops:
        return None
    target = _relationship(source, histories)
    misses = _events_misses(source, columns, target)
    if misses or target is None:
        return "events", misses
    entry = _events_entry(source, columns, ops[0], target, projected)
    projected.events.append(entry)
    # An event holds the version's value in each column a mapping names, and in each other
    # column that names a column of the history (ADR 0027 section 4), but for its op and date.
    named = {*entry.get("before", {}), *entry.get("after", {})}
    named.update(
        name
        for name in columns
        if name in target.columns and name not in (entry["op"], entry["date"])
    )
    projected.carried[source.expose_id] = (target.expose_id, tuple(sorted(named)))
    return "events", []


_SPAN_MOST = 1_000_000_000

_SPAN_REASON = (
    "A key of an emit projected from a history: its rows follow from the history, which the "
    "profile does not count, so its values span up to the bound of a committed state, and row "
    "i takes the i-th of them."
)

#: Why a published end of the key stays read when the span moves past it.
_SPAN_READ = "its presence has the key declare a range, which the span moves out to the bound"


def span_primary_key(plans: Sequence[ColumnPlan], keys: ExposeKeys) -> None:
    """Span a projected emit's whole-number primary key up to the bound of a committed state.

    The published rowCount of the emit does not count its rows: they follow from the history, and
    a key declared over the published count would hold fewer values than the emit has rows. The
    key starts where it did, and the numbers that moved say so.
    """
    columns = _primary_columns(keys)
    for plan in plans:
        bins = plan.declaration.get("bins")
        if plan.name not in columns or not isinstance(bins, list) or len(bins) != 2:
            continue
        if Decimal(str(bins[1])) >= _SPAN_MOST:
            continue
        bins[1] = str(_SPAN_MOST)
        moved = [("bins", "1")]
        range_ = plan.declaration.get("range")
        if isinstance(range_, dict):
            range_["max"] = str(_SPAN_MOST)
            moved.append(("range", "max"))
        for label in plan.labels:
            statistic = label.basis.statistic
            if label.tokens in moved and statistic is not None:
                plan.reads.append((statistic[0], _SPAN_READ))
        plan.labels = [
            (Label(label.tokens, assumed(_SPAN_REASON)) if label.tokens in moved else label)
            for label in plan.labels
        ]
        plan.assumptions.append(_SPAN_REASON)
        plan.choices.append(_SPAN_REASON)


def _grain_dimensions(
    source: ProjectionSource, columns: Mapping[str, CompiledColumn]
) -> List[Tuple[str, str]]:
    """The DATE dimensions that declare a ``timeGranularity``, each with it."""
    semantics = source.contract_expose.get("semantics")
    dimensions = semantics.get("dimensions") if isinstance(semantics, Mapping) else None
    found: List[Tuple[str, str]] = []
    for dimension in dimensions if isinstance(dimensions, list) else ():
        if not isinstance(dimension, Mapping) or not isinstance(dimension.get("name"), str):
            continue
        params = dimension.get("typeParams")
        grain = params.get("timeGranularity") if isinstance(params, Mapping) else None
        column = columns.get(str(dimension["name"]))
        if isinstance(grain, str) and column is not None:
            if column.logical_type.kind is LogicalKind.DATE:
                found.append((str(dimension["name"]), grain))
    return found


def _periods_misses(
    source: ProjectionSource,
    columns: Mapping[str, CompiledColumn],
    dimensions: Sequence[Tuple[str, str]],
    target: Optional[HistoryTarget],
    kinds: Mapping[str, LogicalKind],
) -> List[str]:
    misses: List[str] = []
    if target is None:
        misses.append(_NO_RELATIONSHIP)
    if len(dimensions) != 1:
        misses.append(
            f"it declares {len(dimensions)} DATE dimensions with a timeGranularity, not exactly one"
        )
    elif dimensions[0][1] not in _GRAINS:
        misses.append(
            f"the timeGranularity of {dimensions[0][0]} is {dimensions[0][1]}, which is not one of "
            f"{', '.join(_GRAINS)}"
        )
    for key in _primary_columns(source.keys):
        if kinds.get(key, columns[key].logical_type.kind) is not LogicalKind.INT:
            misses.append(
                f"its primary key {key} is not a whole-number column (ADR 0027 section 5)"
            )
    return misses + _counted_misses(source, target)


def _as_periods(
    source: ProjectionSource,
    columns: Mapping[str, CompiledColumn],
    histories: Mapping[str, HistoryTarget],
    projected: Projected,
    kinds: Mapping[str, LogicalKind],
) -> _Verdict:
    """Periodic rows of the history the expose relates to, on its one DATE dimension with a grain."""
    dimensions = _grain_dimensions(source, columns)
    if not dimensions or _op_columns(columns):
        return None
    target = _relationship(source, histories)
    misses = _periods_misses(source, columns, dimensions, target, kinds)
    if misses or target is None:
        return "periods", misses
    held, miss = with_end_marker([{"count": 1}], target)
    if miss is not None:
        return "periods", [miss]
    column, grain = dimensions[0]
    # A periodic row carries the version valid in its period in each column that names a column
    # of the history (ADR 0027 section 5), but for the period's own.
    projected.carried[source.expose_id] = (
        target.expose_id,
        tuple(name for name in columns if name in target.columns and name != column),
    )
    entry: Dict[str, Any] = {
        "emit": source.expose_id,
        "of": target.expose_id,
        "column": column,
        "grain": grain,
        "match": "overlap",
    }
    if source.window is not None:
        entry.update(
            published_period_range(
                source.table,
                column,
                grain,
                source.window,
                target.until,
                source.spans.get(column),
            )
        )
    dates = _own_dates(source, columns, kinds, column, target)
    if dates:
        entry["dates"] = dates
    entry["kinds"] = held
    projected.periods.append(entry)
    split = _level_split(source, columns, target, column)
    if isinstance(split, LevelSplit):
        projected.levels[source.expose_id] = split
    elif split is not None:
        projected.notes.append((f"{source.expose_id}: periods kinds", split))
    return "periods", []


def _own_dates(
    source: ProjectionSource,
    columns: Mapping[str, CompiledColumn],
    kinds: Mapping[str, LogicalKind],
    period: str,
    target: HistoryTarget,
) -> List[str]:
    """The DATE columns only the periodic table declares and nothing else sets, in schema order.

    Each is held inside its row's period and its version's validity, which the entry's ``dates``
    says (ADR 0027, the amendment of 2026-12-02).
    """
    return [
        name
        for name, found in columns.items()
        if kinds.get(name, found.logical_type.kind) is LogicalKind.DATE
        and name != period
        and name not in target.columns
        and name not in source.blocked
        and found.declared_range is None
    ]


#: The column kinds whose levels read as a literal: the ones a categorical level is drawn as.
_LEVEL_KINDS = (LogicalKind.STRING, LogicalKind.BOOL, LogicalKind.INT, LogicalKind.DECIMAL)
#: The digits of the widest value of an ``INT`` column, a signed 64-bit integer.
_INT_DIGITS = 19


def _level_literal(level: str, column: CompiledColumn) -> Optional[Any]:
    """The value the level *level* of *column* reads as, ``None`` when no literal names it."""
    kind = column.logical_type.kind
    if kind is LogicalKind.STRING:
        return level
    if kind is LogicalKind.BOOL:
        return {"true": True, "false": False}.get(level)
    if kind in _LEVEL_KINDS:
        held = column.logical_type
        places = 0 if kind is LogicalKind.INT else held.scale or 0
        try:
            number = Decimal(level)
            if not number.is_finite():
                return None
            # At the column's own digits and places: a level with more digits than the column
            # holds is refused, and one finer than it would be rounded in the cell and never
            # equal it.
            with localcontext() as context:
                context.prec = _INT_DIGITS if kind is LogicalKind.INT else held.precision or 1
                value = number.quantize(Decimal(1).scaleb(-places))
        except ArithmeticError:
            return None
        return value if value == number else None
    return None


def with_end_marker(
    kinds: Sequence[Mapping[str, Any]], target: HistoryTarget
) -> Tuple[List[Dict[str, Any]], Optional[str]]:
    """*kinds* with a ``when`` that leaves out the version holding the history's end marker.

    Under an end marker the marked version is an entity's last and stays open to the window's
    end, so it would hold every later period; ``<column> IS DISTINCT FROM <value>`` leaves it
    out, joined by ``AND`` to a ``when`` a kind already holds. A version whose marker column
    holds no value is not the marked one, so the test treats NULL as a value (``<>`` would be
    false on it). The value is written as a literal of the column's type through the expression
    writer, so a quote in it is quoted. The second member is ``None``, or why the periods cannot
    read the marker column, with *kinds* as they were.
    """
    found = [dict(kind) for kind in kinds]
    if target.marker is None:
        return found, None
    name, level = target.marker
    held = target.columns.get(name)
    value = _level_literal(level, held) if held is not None else None
    if held is None or value is None:
        why = (
            f"it is not a column of {target.expose_id}"
            if held is None
            else f"its level {level!r} reads as no literal of its type, {held.logical_type}"
        )
        return found, (
            f"the end marker of {target.expose_id} is on {name!r}, which a periods kind cannot "
            f"read: {why}, so the periods would go on past an entity's end"
        )
    ended = IsDistinctFrom(Column(name=name), _literal(value, f"lifecycle.endMarker of {name}"))
    for kind in found:
        before = kind.get("when")
        tree = ended if before is None else And(parse(str(before), side=Side.FLUX).tree, ended)
        kind["when"] = unparse(tree, flux_side=True)
    return found, None


@dataclass(frozen=True)
class LevelSplit:
    """The one categorical column of a periodic emit's own, with its published levels and their rows."""

    column: str
    levels: Tuple[str, ...]
    counts: Tuple[int, ...]


def _published_levels(statistic: Mapping[str, Any]) -> Optional[Tuple[List[str], List[int]]]:
    """The levels and their counts of a level histogram whose one group and every cell are published."""
    groups, levels = statistic.get("groups"), statistic.get("levels")
    if not isinstance(groups, list) or len(groups) != 1 or not isinstance(levels, list):
        return None
    group = groups[0]
    if not isinstance(group, Mapping) or group.get("status") != "F":
        return None
    cells, counts = group.get("cellStatus"), group.get("levelCounts")
    if cells is not None and (not isinstance(cells, list) or any(cell != "F" for cell in cells)):
        return None
    if not isinstance(counts, list) or len(counts) != len(levels):
        return None
    if not all(isinstance(count, int) and not isinstance(count, bool) for count in counts):
        return None
    if any(count < 0 for count in counts) or sum(counts) <= 0:
        return None
    return [str(level) for level in levels], list(counts)


def _names_a_value(level: str, column: CompiledColumn) -> bool:
    """Whether *level* reads as a value of *column* as a kind's override must: the plan's own reading."""
    return _reads_as(level, column)


def _holds_no_null(table: Optional[Mapping[str, Any]], name: str, column: CompiledColumn) -> bool:
    """Whether *column* holds no NULL: it is required, or the profile publishes its nullCount as 0.

    A kind writes its level on every row it takes, so a column that holds NULLs would lose them,
    and its levels' shares, read over the rows that hold a level, would be shares of fewer rows
    than a pair takes.
    """
    if column.required:
        return True
    columns = table.get("columns") if isinstance(table, Mapping) else None
    node = columns.get(name) if isinstance(columns, Mapping) else None
    metrics = node.get("metrics") if isinstance(node, Mapping) else None
    nulls = metrics.get("nullCount") if isinstance(metrics, Mapping) else None
    return isinstance(nulls, Mapping) and nulls.get("status") == "F" and nulls.get("value") == 0


def _level_split(
    source: ProjectionSource,
    columns: Mapping[str, CompiledColumn],
    target: HistoryTarget,
    period: str,
) -> Optional[Any]:
    """The one categorical column of the emit's own a periods entry's kinds take, or why none.

    A column of the emit's own is one the history does not hold, not the period column and no key
    or foreign key: the rows of a pair hold the version's value in a column the history holds, so
    only a column of its own can tell the pair's rows apart. Its levels are a level histogram the
    profile publishes whole, and it holds no NULL (:func:`_holds_no_null`). ``None`` when the emit
    has no such column; a sentence when it has more than one, or one of those does not hold.
    """
    keyed = set(_primary_columns(source.keys))
    for relationship in source.keys.relationships:
        keyed.update(relationship.from_columns)
    found: List[Tuple[str, Mapping[str, Any], CompiledColumn]] = []
    for name, column in columns.items():
        if name in target.columns or name == period or name in keyed:
            continue
        if column.logical_type.kind not in _LEVEL_KINDS:
            continue
        histogram = _histogram(source.table, name, LEVEL_HISTOGRAM.identifier)
        if histogram is not None:
            found.append((name, histogram, column))
    if not found:
        return None
    if len(found) > 1:
        names = ", ".join(name for name, _, _ in found)
        return (
            f"no kind writes a level: a kind sets one column of the emit's own, and the emit has "
            f"{len(found)} with published levels ({names}), so each is drawn as any column is"
        )
    name, statistic, column = found[0]
    if not _holds_no_null(source.table, name, column):
        return (
            f"no kind writes a level of {name}: it may hold NULL, which a kind's level would "
            "overwrite, so it is drawn as any column is"
        )
    published = _published_levels(statistic)
    if published is not None and not all(_names_a_value(level, column) for level in published[0]):
        return (
            f"no kind writes a level of {name}: a published level is no value the column holds, "
            "so it is drawn as any column is"
        )
    if published is None:
        return (
            f"no kind writes a level of {name}: its level histogram is not published whole, so the "
            "shares of its levels among a pair's rows are not known and it is drawn as any column is"
        )
    return LevelSplit(name, tuple(published[0]), tuple(published[1]))


def count_shape(mean: Fraction) -> Optional[Any]:
    """The rows a pair takes, as a periods kind's ``count``, with the mean *mean*; ``None`` for none.

    A whole mean is that whole count. Any other lies between two whole counts, ``n`` and ``n + 1``,
    and the shape takes the two with the weights that give the mean, the integer distribution of
    that mean with the least spread. Weights are written as shares that add up to one.
    """
    if mean <= 0:
        return None
    low = math.floor(mean)
    part = mean - low
    if part == 0:
        return int(low)
    return {"levels": [str(low), str(low + 1)], "levelWeights": share_texts([1 - part, part])}


#: Why a periodic emit's levels are not its kinds when its rows per pair are not read.
_NO_RATE = (
    "its rows per pair are not read, and kinds drawn one by one would give a pair no row or "
    "several, so a pair keeps one row and the column is drawn as any column is"
)

#: Why the rows per entity of a periodic emit are read: they set the rows a pair takes.
_PER_PAIR = (
    "the rows per {entity} of the emit, over the (version, period) pairs per {entity} a plan of "
    "the bundle holds, give the rows per pair its kinds take"
)


def _free_groups(
    relationship: Mapping[str, Any], definition: str
) -> List[Tuple[int, Mapping[str, Any]]]:
    """Each ungrouped statistic *definition* of *relationship* whose one group is published, by position."""
    statistics = relationship.get("statistics")
    found: List[Tuple[int, Mapping[str, Any]]] = []
    for index, statistic in enumerate(statistics if isinstance(statistics, list) else ()):
        if not isinstance(statistic, Mapping) or statistic.get("definition") != definition:
            continue
        groups = statistic.get("groups")
        group = groups[0] if isinstance(groups, list) and len(groups) == 1 else None
        if "groupBy" not in statistic and isinstance(group, Mapping) and group.get("status") == "F":
            found.append((index, group))
    return found


def _whole_number(value: Any) -> Optional[int]:
    """*value* as a whole number, from an integer or its decimal text; ``None`` otherwise."""
    if isinstance(value, bool) or not isinstance(value, (int, str)):
        return None
    try:
        return int(value)
    except ValueError:
        return None


def _rows_per_entity(
    relationship: Optional[Mapping[str, Any]],
    tokens: Tuple[str, ...],
    table: Optional[Mapping[str, Any]],
    bits: int,
) -> Tuple[Optional[Fraction], List[Tuple[str, ...]], bool]:
    """The emit's rows per entity, the statistics they are read from, and whether its rowCount is one.

    The relationship's published ``mean/1`` of children per parent first (``Sx`` on the profile's
    grid over ``k``); else the table's rowCount over the parents its published histogram counts.
    ``None`` when neither is published.
    """
    if relationship is None:
        return None, [], False
    for index, group in _free_groups(relationship, MEAN.identifier):
        parents, total = _whole_number(group.get("k")), _whole_number(group.get("Sx"))
        if parents is not None and total is not None and parents > 0 and total >= 0:
            pointer = tokens + ("statistics", str(index))
            return Fraction(total, parents * 2**bits), [pointer], False
    rows = _whole_number(table.get("rowCount")) if isinstance(table, Mapping) else None
    for index, group in _free_groups(relationship, MARGINAL_HISTOGRAM.identifier):
        parents = group.get("k")
        if rows is not None and rows >= 0 and isinstance(parents, int) and parents > 0:
            return Fraction(rows, parents), [tokens + ("statistics", str(index))], True
    return None, [], False


def _kinds_of(
    held: Sequence[Mapping[str, Any]], per_pair: Fraction, split: Optional[LevelSplit]
) -> Optional[List[Dict[str, Any]]]:
    """The kinds of a periods entry whose pairs take *per_pair* rows, by the levels of *split*."""
    when = {"when": held[0]["when"]} if held and "when" in held[0] else {}
    if split is None:
        shape = count_shape(per_pair)
        return [{"count": 0 if shape is None else shape, **when}]
    total = sum(split.counts)
    kinds: List[Dict[str, Any]] = []
    for level, count in zip(split.levels, split.counts, strict=True):
        shape = count_shape(per_pair * Fraction(count, total))
        if shape is not None:
            kinds.append({"count": shape, **when, "overrides": {split.column: level}})
    return kinds or None


#: The most rows a pair may take: a periods kind's count is a whole number below 2^31.
_MOST_PER_PAIR = 1 << 30


def _unread_pairs(rows: Fraction, counted: Any) -> Optional[str]:
    """Why *rows* per entity over the *counted* pairs per entity give no rows per pair, else ``None``."""
    if isinstance(counted, str):
        return counted
    if not isinstance(counted, Fraction) or counted <= 0:
        return "the plan holds no pair"
    if rows <= 0:
        return "the profile counts no row of the emit"
    if rows / counted >= _MOST_PER_PAIR:
        return f"a pair would take {rows / counted} rows, more than a kind's count holds"
    return None


@dataclass(frozen=True)
class PeriodReading:
    """What :func:`count_periods` reads beside the projections: the profile's tables and grid, and the pairs.

    ``pairs`` holds the (version, period) pairs per entity a plan of the bundle holds, by periodic
    emit, or why the plan could not count them; an emit it does not name is not counted yet.
    """

    tables: Mapping[str, Any]
    pairs: Mapping[str, Any]
    bits: int = 16


def _per_pair(found: Projected, emit: str, rows: Fraction, counted: Any) -> Optional[Fraction]:
    """The rows a pair of *emit* takes, or ``None``; an emit whose pairs are not counted waits for them."""
    if counted is None:
        found.wanting.append(emit)
        return None
    why = _unread_pairs(rows, counted)
    if why is not None:
        found.notes.append(
            (f"{emit}: periods", f"no rows per pair are read from the profile: {why}")
        )
        return None
    return Fraction(rows) / Fraction(counted)


def _say_read(
    found: Projected,
    published: Published,
    emit: str,
    sentence: str,
    read: Tuple[List[Tuple[str, ...]], bool],
) -> None:
    """Move the statistics *read* gives from *published*'s unused list to its used list, with *sentence*."""
    _, used, unused, _, _ = published.lists()
    pointers, by_count = read
    held = set(pointers)
    unused[:] = [item for item in unused if tuple(item[0]) not in held]
    used += [(pointer, sentence) for pointer in pointers]
    found.counted.add(emit)
    if by_count:
        found.rows_read[emit] = sentence


def count_periods(
    found: Projected,
    histories: Sequence[HistoryTarget],
    keys_of: Callable[[str], ExposeKeys],
    published: Published,
    reading: PeriodReading,
) -> None:
    """Write each periods entry's kinds from its emit's published rows per entity and levels.

    A pair takes the emit's rows per entity (:func:`_rows_per_entity`) over the pairs per entity a
    plan of the bundle holds (``reading.pairs``); an emit whose rows per entity are published and
    whose pairs are not yet counted is listed in ``found.wanting`` and keeps its kinds, so a plan of
    the bundle counts its pairs. Each level of the emit's one categorical column of its own
    (``found.levels``) is a kind that writes its level and takes its share of the pair's rows;
    without one, one kind takes them all. Without published rows per entity a pair keeps one row.
    The statistics read move from *published*'s unused list to its used list, and a note says what
    each entry reads.
    """
    sources = published.relationships if isinstance(published.relationships, list) else []
    held = {target.expose_id: target for target in histories}
    for entry in sorted(found.periods, key=lambda item: str(item["emit"])):
        emit = str(entry["emit"])
        followed = _followed_statistic(entry, held, keys_of, sources)
        tokens = followed[2] if followed is not None else ()
        relationship = sources[int(tokens[1])] if followed is not None else None
        rows, pointers, by_count = _rows_per_entity(
            relationship, tokens, reading.tables.get(emit), reading.bits
        )
        per_pair = None
        if rows is not None:
            per_pair = _per_pair(found, emit, rows, reading.pairs.get(emit))
            if emit in found.wanting:
                continue
        split = found.levels.get(emit)
        if per_pair is None:
            if split is not None:
                why = f"no kind writes a level of {split.column}: {_NO_RATE}"
                found.notes.append((f"{emit}: periods kinds", why))
            continue
        kinds = _kinds_of(entry["kinds"], per_pair, split)
        if kinds is not None:
            entry["kinds"] = kinds
        if followed is not None:
            sentence = _PER_PAIR.format(entity=", ".join(followed[0].natural))
            _say_read(found, published, emit, sentence, (pointers, by_count))
            note = f"{sentence}: {float(per_pair):.4g} rows a pair"
            found.notes.append((f"{emit}: periods", note))


_DAY_MS = 86_400_000
_EPOCH = date(1970, 1, 1)
_GRAIN_MONTHS = {"month": 1, "quarter": 3, "year": 12}


def _period_on(anchor: date, grain: str, day: date) -> date:
    """The start of the period, counted from *anchor* by *grain*, that holds *day* (on or after *anchor*).

    Periods count from their anchor (ADR 0027 section 5), so a ``from`` on this day keeps every
    period on the days the entry would have without it.
    """
    if grain in ("day", "week"):
        width = 1 if grain == "day" else 7
        return anchor + timedelta(days=(day - anchor).days // width * width)
    step = _GRAIN_MONTHS[grain]
    position = ((day.year - anchor.year) * 12 + day.month - anchor.month) // step
    while position > 0 and add_months(anchor, step * position) > day:
        position -= 1
    return add_months(anchor, step * position)


def _last_day_before(text: str) -> int:
    """The last day, as days since 1970-01-01, that starts before the instant or day *text*."""
    milliseconds = parse_rfc3339_ms(f"{text}T00:00:00Z" if len(text) == 10 else text)
    return -(-milliseconds // _DAY_MS) - 1


def _histogram(
    table: Optional[Mapping[str, Any]],
    column: str,
    definition: str = MARGINAL_HISTOGRAM.identifier,
) -> Optional[Mapping[str, Any]]:
    """The first ungrouped statistic *definition* of *column* in the profile *table*, or ``None``."""
    columns = table.get("columns") if isinstance(table, Mapping) else None
    node = columns.get(column) if isinstance(columns, Mapping) else None
    statistics = node.get("statistics") if isinstance(node, Mapping) else None
    for statistic in statistics if isinstance(statistics, list) else ():
        if (
            isinstance(statistic, Mapping)
            and "groupBy" not in statistic
            and statistic.get("definition") == definition
        ):
            return statistic
    return None


def _published_days(table: Optional[Mapping[str, Any]], column: str) -> Optional[List[int]]:
    """The edges, in days, of the published histogram of *column*, or ``None`` without one.

    Only an ungrouped histogram whose one group is published counts, and only when every edge
    is a whole day: a withheld group, or no histogram at all, gives ``None``.
    """
    statistic = _histogram(table, column)
    groups = statistic.get("groups") if statistic is not None else None
    if not isinstance(groups, list) or len(groups) != 1:
        return None
    if not isinstance(groups[0], Mapping) or groups[0].get("status") != "F":
        return None
    edges = statistic.get("bins") if statistic is not None else None
    try:
        values = [Decimal(str(edge)) for edge in edges] if isinstance(edges, list) else []
    except ArithmeticError:
        return None
    if len(values) < 2 or any(value % _DAY_MS != 0 for value in values):
        return None
    return [int(value) // _DAY_MS for value in values]


def published_period_range(
    table: Optional[Mapping[str, Any]],
    column: str,
    grain: str,
    window: Tuple[str, str],
    until: Optional[str],
    span: Optional[DateSpan] = None,
) -> Dict[str, str]:
    """``from`` and ``through`` for a periods entry on *column* by *grain*, from where its values lie.

    Each end is read from the contract's declared range (*span*), else from the first and the last
    bin of the column's published histogram; a published minimum or maximum is not read.
    ``from`` is the start of the period that holds the first day, counted from the window's first
    day as the entry's periods are without it, and ``through`` the last day, so no period lies in
    a month the data holds no row for. Both are held to the window and to *until*: a ``from`` on
    the window's first day is left out, as that day is the entry's anchor without one, and so is
    a ``through`` no earlier than the window's last day. A withheld histogram and no declared end
    writes neither (ADR 0027, the amendments of 2026-11-26 on periods and events).
    """
    days = _published_days(table, column)
    declared = span.declared if span is not None else (None, None)
    ends: List[Optional[int]] = []
    for position, edge in enumerate((0, -2)):
        day = declared[position]
        if day is None and days is not None:
            day = days[edge]
        ends.append(day)
    first = parse_rfc3339_ms(window[0]) // _DAY_MS
    last = _last_day_before(window[1])
    held = last if until is None else min(last, _last_day_before(until))
    low = first if ends[0] is None else max(ends[0], first)
    high = held if ends[1] is None else min(ends[1], held)
    if (ends[0] is None and ends[1] is None) or high < low:
        return {}
    found: Dict[str, str] = {}
    anchor = _EPOCH + timedelta(days=first)
    start = _period_on(anchor, grain, _EPOCH + timedelta(days=low))
    if start > anchor:
        found["from"] = start.isoformat()
    if high < last:
        found["through"] = (_EPOCH + timedelta(days=high)).isoformat()
    return found


def _write_one(
    source: ProjectionSource,
    histories: Mapping[str, HistoryTarget],
    kinds: Mapping[str, LogicalKind],
    projected: Projected,
) -> None:
    """Project *source* by the first rule it meets whole, else record the rule it meets in part."""
    columns = {column.name: column for column in compile_expose(source.contract_expose).columns}
    rules: List[Callable[[], _Verdict]] = [
        lambda: _as_snapshot(source, columns, histories, projected),
        lambda: _as_events(source, columns, histories, projected),
        lambda: _as_periods(source, columns, histories, projected, kinds),
    ]
    partial: _Verdict = None
    for rule in rules:
        verdict = rule()
        if verdict is not None and not verdict[1]:
            projected.emits[source.expose_id] = _ROWS_REASON
            projected.released += [(source.expose_id, entry) for entry in source.counts]
            return
        partial = partial or verdict
    if partial is not None:
        _unused(projected, source, partial[0], partial[1])


def project(
    sources: Sequence[ProjectionSource],
    histories: Sequence[HistoryTarget],
    kinds: Mapping[str, Mapping[str, LogicalKind]],
) -> Projected:
    """The projections of each expose in *sources* from the *histories* ``init`` wrote.

    *kinds* holds each expose's planned column types, by exposeId. An expose that no rule reads
    is left as it is, and one that meets part of a rule is listed in ``notes`` as unused. With a
    source's ``window``, a periods entry and an events entry start where the data does (its
    ``spans`` and, for a periods entry, its profile ``table``).
    """
    projected = Projected()
    held = {target.expose_id: target for target in histories}
    if not held:
        return projected
    for source in sources:
        if source.expose_id not in held:
            _write_one(source, held, kinds.get(source.expose_id, {}), projected)
    return projected


_MOVED = (
    "the emit is projected from a history, which refuses a counts entry over its relationship, so "
    "its children per parent are the history's parent's: {why}"
)
#: Why a history's parent keeps its own children, though a snapshot's statistic would give others.
_OWN_CHILDREN = "the history's own children per parent are written and are kept"
_KEPT = (
    "the emit is projected from a history, which refuses a counts entry over its relationship, so "
    "none is written, and the history's parent does not take this statistic: {why}"
)


#: Why a count no layout takes is still read: its presence decides how the emit's key is written.
_KEY_FOLLOWS_COUNT = (
    "its presence has the emit's foreign key follow the history, with no draw declared over the "
    "span of the key it references"
)

_NOT_ENTITIES = (
    "its children per parent count events or periods, not entities, and the history's parent "
    "takes entities per parent"
)


def history_target(
    entry: Mapping[str, Any],
    held: ExposeKeys,
    columns: Sequence[CompiledColumn],
    start: Optional[str] = None,
) -> HistoryTarget:
    """The target of the ``history`` *entry* of the emit with the keys *held* and *columns*."""
    declared = entry.get("parent")
    name = declared.get("relationship") if isinstance(declared, dict) else None
    by_name = {column.name: column for column in columns}
    return HistoryTarget(
        str(entry["emit"]),
        tuple(item.column for item in held.entities if item.kind == "natural"),
        by_name,
        None if name is None else _target_of(held, str(name)),
        None if entry.get("until") is None else str(entry["until"]),
        start,
        "end" in entry,
        {column: frozenset(reaches) for column, reaches in _keyed_columns(held, by_name).items()},
        _final_marker(entry.get("end")),
    )


def _final_marker(end: Any) -> Optional[Tuple[str, str]]:
    """The column and the value of a ``finalVersion`` *end*, else ``None``."""
    if not isinstance(end, Mapping) or end.get("mode") != "finalVersion":
        return None
    column, value = end.get("column"), end.get("value")
    if not isinstance(column, str) or value is None:
        return None
    return column, str(value).lower() if isinstance(value, bool) else str(value)


def _keyed_columns(
    held: ExposeKeys, by_name: Mapping[str, CompiledColumn]
) -> Dict[str, List[Tuple[str, Tuple[str, ...]]]]:
    """Each required one-column foreign key of a to-one relationship of *held*, with each key it reaches.

    A second relationship on one column adds to the keys it reaches, and replaces none: generation
    allows two on a column only when one implies the other.
    """
    found: Dict[str, List[Tuple[str, Tuple[str, ...]]]] = {}
    for item in held.relationships:
        column = item.from_columns[0] if len(item.from_columns) == 1 else None
        if (
            column is not None
            and item.cardinality == "many_to_one"
            and column in by_name
            and by_name[column].required
        ):
            found.setdefault(column, []).append((str(item.target), tuple(item.to_columns)))
    return found


def _target_of(keys: ExposeKeys, name: str) -> Optional[str]:
    """The expose the relationship *name* reaches, or ``None`` when the expose has none of that name."""
    for item in keys.relationships:
        if item.name == name:
            return str(item.target)
    return None


def _history_parent(
    history: Optional[Dict[str, Any]],
    counts: Mapping[str, Any],
    declared_target: str,
    keys_of: Callable[[str], ExposeKeys],
    emit: str,
) -> Tuple[Optional[Dict[str, Any]], str]:
    """The ``parent`` of *history* that may take *counts* of the snapshot *emit*, or ``None`` with why it may not."""
    parent = history.get("parent") if history is not None else None
    if history is None or not isinstance(parent, dict):
        return None, "the history writes no parent"
    target = _target_of(keys_of(str(history["emit"])), str(parent["relationship"]))
    if target != declared_target:
        return None, (
            f"the history's parent is laid out under {target}, not {declared_target}, and "
            f"{emit} takes its {counts['relationship']} from the versions of {history['emit']}, "
            f"whose own key into {declared_target} holds the keys of {declared_target}"
        )
    if "children" in parent:
        return None, _OWN_CHILDREN
    if "children" not in counts and "minChildren" not in counts:
        return None, "the statistic gives no children per parent"
    return parent, ""


def release_counts(
    found: Projected,
    histories: Sequence[Dict[str, Any]],
    keys_of: Callable[[str], ExposeKeys],
    published: Published,
) -> List[Tuple[str, str]]:
    """Take each ``counts`` entry off a projected emit and give its statistic to the history's parent.

    A ``counts`` entry over a relationship of a projected emit is refused (ADR 0027), so the emit
    stays a projection and the entry is dropped. When the history of the emit has a ``parent``
    under the same parent expose and no ``children`` of its own, and the emit is a snapshot (one
    row per entity, so its children per parent are entities per parent), the entry's ``children``
    (and ``minChildren``, the larger of the two when the parent has one) become the parent's; otherwise the entry is
    given to no one, with why. An events or periodic emit counts events or periods per parent, so
    its statistic is never given to the parent. A count given to no parent is still read: its
    histogram is what has the emit's foreign key follow the history, so it is listed as used, and
    the statistics beside it (a mean) as unused. *published* holds the profile's relationships and the lists its layout made
    of them, changed in place; *histories* are the ``history`` entries. Returns each
    ``(emit, column)`` whose foreign key the counted layout no longer sets.
    """
    freed: List[Tuple[str, str]] = []
    lists = published.lists()
    sources = published.relationships if isinstance(published.relationships, list) else []
    snapshots = {str(item["emit"]) for item in found.snapshots}
    # By emit, so which snapshot gives its statistic does not depend on the order of the exposes.
    for emit, counts in sorted(found.released, key=lambda item: item[0]):
        name = str(counts["relationship"])
        declared = next(item for item in keys_of(emit).relationships if item.name == name)
        history_id = found.carried[emit][0]
        history = next((item for item in histories if item["emit"] == history_id), None)
        if emit in snapshots:
            parent, why = _history_parent(history, counts, declared.target, keys_of, emit)
        else:
            parent, why = None, _NOT_ENTITIES
        if parent is not None:
            taken = (
                ("its children and minChildren" if "minChildren" in counts else "its children")
                if "children" in counts
                else "its minChildren, the contract's, which the statistic holds alone"
            )
            sentence = _MOVED.format(
                why=f"{history_id}'s parent {parent['relationship']} takes it as {taken}"
            )
            _give_children(parent, counts)
        else:
            sentence = _KEPT.format(why=_keep_minimum(history, why, declared.min_children))
        _drop_counts(lists, emit, name)
        found_entry, tokens = profile_relationship(sources, emit, declared)
        if tokens is not None and found_entry is not None:
            _move_statistic(lists, (tokens, found_entry), parent, sentence)
        found.notes.append((f"{emit}: counts", sentence))
        freed.append((emit, declared.from_columns[0]))
    return freed


def _keep_minimum(history: Optional[Dict[str, Any]], why: str, minimum: int) -> str:
    """*why*, after a parent that keeps its own children takes the contract's *minimum* too.

    The parent's children stay; its ``minChildren`` becomes the larger of its own and the
    contract's, which the layout holds over the weights, so the contract's minimum is not lost.
    """
    if why != _OWN_CHILDREN or minimum < 1 or history is None:
        return why
    parent = history["parent"]
    parent["minChildren"] = max(minimum, int(parent.get("minChildren", 0)))
    return f"{why}, with the contract's minChildren {minimum} as the least children of each"


def _give_children(parent: Dict[str, Any], counts: Mapping[str, Any]) -> None:
    """Give a history's *parent* the children per parent of a ``counts`` entry, if it has them, and the larger of the two minima."""
    if "children" in counts:
        parent["children"] = dict(counts["children"])
    if "minChildren" in counts:
        parent["minChildren"] = max(int(counts["minChildren"]), int(parent.get("minChildren", 0)))


def _drop_counts(
    lists: Tuple[List[Any], List[Any], List[Any], List[Any], List[Any]], emit: str, name: str
) -> None:
    """Take the ``counts`` entry over relationship *name* of *emit*, and its note, out of *lists*."""
    entries, _, _, _, notes = lists
    entries[:] = [
        item
        for item in entries
        if not (item.get("emit") == emit and item.get("relationship") == name)
    ]
    notes[:] = [item for item in notes if item[0] != f"{emit}.{name}"]


def _move_statistic(
    lists: Tuple[List[Any], List[Any], List[Any], List[Any], List[Any]],
    published: Tuple[Tuple[str, ...], Mapping[str, Any]],
    parent: Optional[Dict[str, Any]],
    sentence: str,
) -> None:
    """Say, in *lists*, where the profile's statistics of a relationship went: *parent* took them, or none did.

    Without a *parent* the histogram of the count stays read, for its part in how the emit's key
    is written, and its other statistics are unused.
    """
    _, used, unused, records, _ = lists
    tokens, entry = published
    size = len(tokens)
    gone = [item for item in used if tuple(item[0][:size]) == tokens]
    used[:] = [item for item in used if item not in gone]
    records[:] = [item for item in records if tuple(item[0][:size]) != tokens]
    said = structural_record(
        entry,
        parent is not None and "minChildren" in parent,
        "the emit is projected from a history",
    )
    if said:
        records.append((tokens + ("structural",), said))
    if parent is not None:
        used += [(pointer, sentence) for pointer, _ in gone]
        return
    # Refused and given to no parent, the histogram is still what has the emit's key follow the
    # history in place of a draw of its own (:func:`follow_history`), so it stays read; a mean
    # beside it decides nothing and stays unused.
    decides = children_histogram_pointer(entry, tokens)
    for pointer, _ in gone:
        if tuple(pointer) == decides:
            used.append((pointer, f"{sentence}; {_KEY_FOLLOWS_COUNT}"))
        else:
            unused.append((pointer, sentence))


#: Why the children per entity of the relationship a projection reads its history through are unused.
_PER_ENTITY = {
    EVENTS_KEY: (
        "the emit is projected from {history} as its change events, one row per change, so its "
        "rows per {entity} are the changes of that entity's versions and follow from the history"
    ),
    PERIODS_KEY: (
        "the emit is projected from {history} as its periodic rows, one row per version and "
        "period it holds, so its rows per {entity} follow from the versions and their periods; "
        "the profile counts the rows, not the periods each row holds, so no rows per period are "
        "read from it"
    ),
}


def _followed_statistic(
    entry: Mapping[str, Any],
    held: Mapping[str, HistoryTarget],
    keys_of: Callable[[str], ExposeKeys],
    sources: Sequence[Any],
) -> Optional[Tuple[HistoryTarget, str, Tuple[str, ...]]]:
    """The history of a projection *entry*, the relationship it follows and its profile pointer, or ``None``."""
    emit, target = str(entry["emit"]), held.get(str(entry["of"]))
    followed = None if target is None else _followed(keys_of(emit), {target.expose_id: target})
    if target is None or followed is None:
        return None
    _, tokens = profile_relationship(sources, emit, followed)
    if tokens is None:
        return None
    return target, str(followed.name), tokens


def say_per_entity(
    found: Projected,
    histories: Sequence[HistoryTarget],
    keys_of: Callable[[str], ExposeKeys],
    published: Published,
) -> None:
    """Say why the rows per entity of each events and periodic emit are not read from the profile.

    The relationship such an emit reads its history through reaches the history's natural entity,
    so the profile's children per parent over it count the emit's rows per entity, which no layout
    places (they are left unused when the relationships are laid out). The projection lays them
    out from the history, so the reason each statistic of that profile entry is unused, in
    *published*, becomes the projection's, and a note says it once per emit.
    """
    _, _, unused, _, _ = published.lists()
    sources = published.relationships if isinstance(published.relationships, list) else []
    held = {target.expose_id: target for target in histories}
    for key, entries in ((EVENTS_KEY, found.events), (PERIODS_KEY, found.periods)):
        for entry in sorted(entries, key=lambda item: str(item["emit"])):
            followed = _followed_statistic(entry, held, keys_of, sources)
            if followed is None or str(entry["emit"]) in found.counted:
                continue
            target, name, tokens = followed
            sentence = _PER_ENTITY[key].format(
                history=target.expose_id, entity=", ".join(target.natural)
            )
            unused[:] = [
                (pointer, sentence) if tuple(pointer[: len(tokens)]) == tokens else (pointer, why)
                for pointer, why in unused
            ]
            found.notes.append((f"{entry['emit']}: {name}", sentence))


_FOLLOWS = (
    "The emit is projected from {history}, so its rows follow from the history and the column "
    "holds the value of a version, not a parent the counted layout sets."
)


def follow_history(expose: Any, column: str, history: str) -> None:
    """Say that the foreign key *column* of a projected *expose* follows *history*, not a ``counts`` entry."""
    sentence = _FOLLOWS.format(history=history)
    for plan in expose.columns:
        if plan.name == column:
            plan.assumptions = [sentence]
            plan.choices = [sentence]
            plan.how = "a column of the history the emit is projected from"
    restate_assumptions(expose)
