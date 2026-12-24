# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""What ``plan`` says of a continuation block, and every refusal it makes before a clone starts (ADR 0043).

:func:`check_continuation` is the one check of a block. ``plan`` calls it before it writes anything
and the clone driver calls it before it generates a stream, so they cannot disagree. It holds each
history the block continues to :func:`~flux_engine.clone.refusals.check_continuable` against what the
contract and the Simulation declare, and each events emit of those histories to :func:`check_events_plan`
and the stream's key rule, and it reads the histories' ``G`` (one for all, :func:`check_same_horizon`).
Every refusal is ``FLX-3403``, names the emit and, where it is about one, the column. A history that
is not generated (a hidden emit, an unknown one) is refused by name too.

:func:`plan_lines` is the report, printed after the coverage block and never part of the plan
document, so no digest moves: one line per continued history, then one line for the reach:

.. code-block:: text

    continuation: membership_version: key room membership_change 9.223 quintillion rows; changes per
    entity-year: 0.7783 before G (the layout's mean over the window), basic=4.056, pro=8.112 after G
    (the dwell)
    continuation: clone reach 2026-12-31T23:59:59.999Z (range end of membership_change.changed_at),
    the least over the histories, which a clone enforces

(each in one line of output; wrapped here).

**Reach.** The least declared range end over every continued history's validity columns and the
``at`` and ``date`` columns of each events emit of them
(:func:`~flux_engine.clone.keys.reach_of`), which is the reach the driver enforces, so the one line
says that. A block with no declared range end has no reach from a range and the line says ``none``:
what bounds it is the key room, which a clone checks when it runs.

**The rate after ``G``.** One over the dwell's mean in years, the year being the engine's
(:data:`~flux_engine.clone.block.YEAR_DAYS`), as the step cap reads the mean
(:func:`~flux_engine.clone.continuation._means`: the block's ``dwell`` when it declares one, else the
history's own ``length``), so the rate printed and the rate the cap refuses by agree. A family prints
one ``state=rate`` pair per level it lists, ``otherwise`` for the rest, and ``length`` for levels it
does not list when the history's own length serves them. A histogram's mean is that of its bins,
each at the middle of the units it holds, its ``open`` weight at the last bin's lower edge.

**The rate before ``G``.** The layout's mean over the window: ``(rows - entities) / entities``
changes per entity over the years from ``timeBounds.start`` to ``G`` (the history's ``until``).
It is a mean over the window and not a per-entity rate: each entity's first start is drawn, so the
time one entity is observed is not known without a draw. ``rows``, ``entities`` and the window
start are the plan's own, after ``--scale``.

**Key room.** What the primary key of each events emit of the history leaves for continued rows
(:attr:`~flux_engine.clone.keys.KeyRule.room`): the identifier's space less ``N``, or ``2**63 - 1``
less ``N`` for an INT key, and unbounded for the version key. It is written in rows: a plain integer
up to 10**15, else four significant digits and a word (``9.223 quintillion``), never an exponent.
The history's own key is checked too, but it is the events emit's rows a clone numbers.

Nothing here draws, and nothing here reads a row.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import ROUND_HALF_UP, Decimal
from fractions import Fraction
from typing import (
    TYPE_CHECKING,
    Any,
    Collection,
    Dict,
    FrozenSet,
    Iterator,
    List,
    Mapping,
    Optional,
    Sequence,
    Tuple,
)

from flux_engine.clone.arrivals import Arrivals, check_arrival_rows, largest_multiplier
from flux_engine.clone.block import YEAR_DAYS, ContinuationBlock, ContinuedHistory
from flux_engine.clone.continuation import Continuation, _means, continuation_for
from flux_engine.clone.keys import (
    VERSION,
    KeyColumn,
    KeyRule,
    Reach,
    ReachColumn,
    key_rule,
    reach_column,
    reach_of,
)
from flux_engine.clone.refusals import check_continuable, refuse
from flux_engine.core.canonical import nfc
from flux_engine.core.errors import FluxError
from flux_engine.generator.history import tracked_spec, unit_of
from flux_engine.generator.relations import HistoryPick, IdentifierKey, KeyGrid, history_pick_of
from flux_engine.generator.rows import _UUID_TYPES
from flux_engine.generator.rows import _column_levels as _own_levels
from flux_engine.seam.contract import LogicalKind
from flux_engine.seam.coverage import printable
from flux_engine.seam.history import HistoryEntry
from flux_engine.seam.keys import declared_exposes, window_ends
from flux_engine.seam.projections import EventsEntry
from flux_engine.seam.resolve import (
    declared_continuation,
    declared_events,
    declared_history,
    declared_periods,
    declared_snapshots,
    declared_within,
)

if TYPE_CHECKING:
    from flux_engine.stages.pipeline import EmitOutcome, PipelineResult

__all__ = [
    "CheckedContinuation",
    "CheckedHistory",
    "CheckedStream",
    "check_continuation",
    "check_events_plan",
    "check_new_clone",
    "check_same_horizon",
    "check_version_keys",
    "key_rule_of",
    "plan_lines",
    "reach_for",
]

_EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)
_DAY_MS = 86_400_000


@dataclass(frozen=True)
class CheckedHistory:
    """One continued history that passed :func:`check_continuation`, with what the driver reads of it."""

    rule: ContinuedHistory
    entry: HistoryEntry
    outcome: Any
    pick: Optional[HistoryPick]
    cont: Continuation
    #: The history's new entities and how their natural key goes on; ``None`` for a rule with no ``arrivals``.
    arrivals: Optional[Arrivals] = None
    entity_key: Optional[KeyRule] = None


@dataclass(frozen=True)
class CheckedStream:
    """One events emit of a continued history that passed the check, with the key rule its rows are numbered by."""

    entry: EventsEntry
    outcome: Any
    history: Optional[CheckedHistory]
    rule: KeyRule


@dataclass(frozen=True)
class CheckedContinuation:
    """A block that passed :func:`check_continuation`: its histories, its streams in exposeId order, ``G`` and the reach."""

    block: Optional[ContinuationBlock]
    g_ms: int
    reach: Optional[Reach]
    histories: Tuple[CheckedHistory, ...]
    streams: Tuple[CheckedStream, ...]


def _block_of(
    result: "PipelineResult",
) -> Tuple[Optional[ContinuationBlock], Tuple[HistoryEntry, ...]]:
    """The block the Simulation declares, read, and its history entries; ``None`` for no block."""
    simulation = result.cast.simulation
    where = result.cast.simulation_id
    block = declared_continuation(simulation, where=where)
    if block is None or not block.histories:
        return None, ()
    return block, declared_history(simulation, where=where)


def _outcomes(result: "PipelineResult") -> "Dict[str, EmitOutcome]":
    return {nfc(outcome.resolved.expose_id): outcome for outcome in result.emits}


def _outcome_of(outcomes: Mapping[str, Any], emit: str, what: str) -> Any:
    """The generated outcome of *emit*, or ``FLX-3403`` naming it: a hidden or unknown emit is no stream or history."""
    outcome = outcomes.get(nfc(emit))
    if outcome is None:
        raise refuse(
            emit,
            None,
            f"the emit is not a table this run writes (it is hidden, or is no emit of the "
            f"Simulation); {what} is generated from a written table",
        )
    if outcome.plan is None:
        raise refuse(emit, None, f"the emit is generated from no plan; {what} needs one")
    return outcome


def _parent_emit(entry: HistoryEntry, outcome: "EmitOutcome") -> Optional[str]:
    """The emit the entry's parent relationship reaches, from the contract's keys; ``None`` for none."""
    if entry.parent is None or outcome.resolved.keys is None:
        return None
    for relationship in outcome.resolved.keys.relationships:
        if relationship.name == entry.parent.relationship:
            return relationship.target
    return None


def _exact_columns(plan: Any) -> List[str]:
    return [
        nfc(column_plan.column.name)
        for column_plan in plan.columns
        if column_plan.statistics.allocation is not None
    ]


def check_same_horizon(where: str, horizons: Collection[int]) -> None:
    """Refuse (``FLX-3403``) histories that end at more than one instant: a clone has one ``G``."""
    if len(set(horizons)) > 1:
        raise refuse(
            where,
            "continuation",
            "the continued histories end at different instants; a clone has one G",
        )


def _counted_columns(plan: Any) -> Iterator[Tuple[str, str]]:
    """Each column of *plan* whose values are counted over genesis's rows, and why none goes on."""
    for column in sorted(_exact_columns(plan)):
        yield (
            column,
            "the column declares allocation exact, which reads the row count, so a continued "
            "emit cannot hold it",
        )
    for column_plan in plan.columns:
        if column_plan.format is not None:
            yield (
                column_plan.column.name,
                "the column follows an identifier format, whose values are dealt over the rows "
                "genesis has, so a continued row has none; take it off the identifiers list",
            )


def check_events_plan(emit: str, plan: Any) -> None:
    """Refuse (``FLX-3403``) a plan of an events emit whose columns a continued row cannot draw alone.

    A continued row is drawn on the generator's cell path at row ``N + p``, and the rules run over
    the tick's rows only (KERNEL-SPEC-2 section 8.8), so refused, naming the emit and the column:

    * a column a generator plugin makes (its values come for the whole emit's rows);
    * a column under ``allocation: exact`` (its classes are counted over the row count);
    * a column that follows an identifier format (its values are dealt over genesis's rows);
    * a rule that holds a window over siblings (its partition is the whole emit, so a continued
      row would move a genesis row's value);
    * a rule that reads ``spec.timeBounds.end``: a ``within`` entry and a period read the window,
      and a lifetime's duration may (under ``endPastWindow: open`` an end past the window is NULL),
      so every duration is refused.
    """
    if plan.plugin is not None:
        names = sorted(plan.plugin.names)
        raise refuse(
            emit,
            names[0] if names else None,
            "a column a generator plugin generates is made for the emit's whole rows, so a "
            "continued stream does not carry it",
        )
    for column, reason in _counted_columns(plan):
        raise refuse(emit, column, reason)
    for rule in () if plan.rules is None else plan.rules.rules:
        name = rule.column or rule.id
        if rule.windowed:
            raise refuse(
                emit,
                name,
                "the rule holds a window over the row's siblings, whose partition is the whole "
                "emit, so a continued row would move a genesis row's value",
            )
        if rule.within is not None or rule.duration is not None or rule.period is not None:
            raise refuse(
                emit,
                name,
                "the rule reads spec.timeBounds.end (a within entry and a period read the window, "
                "and a lifetime's duration may, under endPastWindow open), which a continued row "
                "does not know",
            )


def _check_events_emit(entry: EventsEntry, outcome: Any, history: CheckedHistory) -> None:
    """The refusals of one events emit: its history's window and key, a plain ``when``, and its plan's columns."""
    expose_id = nfc(entry.emit)
    plan = outcome.plan
    projection = plan.projection
    if projection is None:
        raise refuse(expose_id, None, "the emit holds no projection of its history")
    position = {column.column.name for column in projection.history.columns}
    semantics = declared_exposes(history.outcome.resolved.contract_document).get(
        history.rule.emit, {}
    )
    window = window_ends(semantics.get("semantics"))
    keys = history.outcome.resolved.keys
    primary = tuple(nfc(h.column) for h in (keys.entities if keys else ()) if h.kind == "primary")
    unavailable = {*window.values(), *primary}
    names = [column.column.name for column in plan.columns]
    taken = [name for name in names if name in position and name in unavailable]
    mapped = [held for _, held in (*entry.before, *entry.after) if held in unavailable]
    if taken or mapped:
        raise refuse(
            expose_id,
            (taken + mapped)[0],
            "the column reads the history's validity window or its surrogate key, which has "
            "no value before the version closes; a continued events emit does not carry it",
        )
    if entry.when is not None:
        raise refuse(
            expose_id, "when", "a when reads row values; a continued stream does not keep by it"
        )
    check_events_plan(expose_id, plan)


def _horizon_of(pick: HistoryPick) -> int:
    """``G`` of a history, in milliseconds: its ``until`` in the chain's unit."""
    unit = unit_of(pick.entry.until, pick.kind)
    return unit * _DAY_MS if pick.kind is LogicalKind.DATE else unit


def check_continuation(result: "PipelineResult") -> Optional[CheckedContinuation]:
    """Refuse (``FLX-3403``) a block no clone could run; ``None`` for a Simulation with no block.

    The one check ``plan`` and the clone driver both make, so what plan accepts the driver runs.
    The block's own shape is read with the Simulation (``FLX-3403`` for a key it does not carry).
    Each history it continues is held to :func:`~flux_engine.clone.refusals.check_continuable`
    (a parent's lifetime, a parent that is itself a history, a snapshot or periods entry of the
    history, a column under ``allocation: exact`` and a ``within`` entry that counts exposure), to a
    key a clone can number, and to a rate section 5.4 holds. The histories share one ``G``, at least
    one events emit reads them, and each events emit is held to :func:`check_events_plan`, to its
    history's window and surrogate key, to having no plain ``when`` and to a key rule of its own,
    and no two of them share a name once case is folded (a clone directory keeps one directory
    for each, and a case-insensitive filesystem would give two the same).
    The returned :class:`CheckedContinuation` is what the driver builds the streams from.
    """
    block, entries = _block_of(result)
    if block is None:
        return None
    simulation = result.cast.simulation
    where = result.cast.simulation_id
    snapshots = declared_snapshots(simulation, where=where)
    periods = declared_periods(simulation, where=where)
    within = declared_within(simulation, where=where)
    by_emit = {nfc(entry.emit): entry for entry in entries}
    outcomes = _outcomes(result)
    histories: List[CheckedHistory] = []
    for held in block.histories:
        entry = by_emit.get(nfc(held.emit))
        if entry is None:
            raise refuse(held.emit, None, "the Simulation declares no history for this emit")
        outcome = _outcome_of(outcomes, held.emit, "a continued history")
        pick = history_pick_of(outcome.plan)
        if pick is None:
            raise refuse(held.emit, None, "the emit has no history to continue")
        check_continuable(
            entry,
            snapshots=snapshots,
            periods=periods,
            within=within,
            exact_columns=_exact_columns(outcome.plan),
            parent_emit=_parent_emit(entry, outcome),
            history_emits=set(by_emit),
        )
        key_rule_of(held.emit, outcome)
        specs = tuple(
            tracked_spec(tracked, _own_levels(outcome.plan.column_plan(tracked.column).statistics))
            for tracked in pick.entry.tracked
        )
        cont = continuation_for(
            result.root,
            outcome.plan.sim_id,
            held.emit,
            pick.entry,
            kind=pick.kind,
            specs=specs,
            rule=held,
            block=block.digest(),
        )
        arrivals, entity_key = _check_arrivals(held, outcome, pick, cont, simulation)
        histories.append(CheckedHistory(held, entry, outcome, pick, cont, arrivals, entity_key))
    check_same_horizon(where, [_horizon_of(h.pick) for h in histories if h.pick is not None])
    ruled = {nfc(h.rule.emit): h for h in histories}
    events = [e for e in declared_events(simulation, where=where) if nfc(e.of) in ruled]
    if not events:
        raise refuse(
            where,
            "continuation",
            "no events emit reads a continued history; version 1 streams the events a history emits",
        )
    streams: List[CheckedStream] = []
    for declared in sorted(events, key=lambda e: nfc(e.emit)):
        history = ruled[nfc(declared.of)]
        outcome = _outcome_of(outcomes, declared.emit, "a continued stream")
        _check_events_emit(declared, outcome, history)
        rule = key_rule_of(nfc(declared.emit), outcome)
        streams.append(CheckedStream(declared, outcome, history, rule))
    folded: Dict[str, str] = {}
    for stream in streams:
        emit = nfc(stream.entry.emit)
        earlier = folded.setdefault(emit.casefold(), emit)
        if earlier != emit:
            raise refuse(
                emit,
                None,
                f"the stream and {earlier!r} are one name once case is folded, and would share "
                "one directory on a case-insensitive filesystem",
            )
    return CheckedContinuation(
        block=block,
        g_ms=_horizon_of(histories[0].pick) if histories[0].pick is not None else 0,
        reach=reach_for(result, block.histories),
        histories=tuple(histories),
        streams=tuple(streams),
    )


# -- the key room -------------------------------------------------------------------------------


def _keys_of(outcome: "EmitOutcome", kind: str) -> Tuple[str, ...]:
    """The columns of the contract's *kind* entity (``primary`` or ``natural``) of an emit."""
    keys = outcome.resolved.keys
    entities = () if keys is None else keys.entities
    return tuple(nfc(held.column) for held in entities if held.kind == kind)


def _key_column(column_plan: Any) -> KeyColumn:
    """What the key policy reads of a planned column."""
    column, statistics = column_plan.column, column_plan.statistics
    return KeyColumn(
        nfc(column.name),
        column.logical_type.kind,
        uuid=column.declared_type.strip().lower() in _UUID_TYPES,
        has_range=statistics.range_min is not None or statistics.range_max is not None,
        has_bins=statistics.bins is not None,
    )


def _entity_key_of(emit: str, outcome: "EmitOutcome", entities: int) -> KeyRule:
    """How a history's natural key goes on past its *entities*, or ``FLX-3403`` naming the key.

    Entity ``E + m`` takes the key its layout gives that place, as :func:`key_rule_of` numbers a
    stream's rows: one STRING or uuid identifier of ``permute/2``, or one INT with neither a range nor
    bins. A key of several columns, one spread over a range, or one that follows an identifier format
    (KERNEL-SPEC-2 section 6.4) has no room for a new entity.
    """
    natural = _keys_of(outcome, "natural")
    if len(natural) != 1:
        raise refuse(
            emit,
            ", ".join(map(printable, natural)) or "arrivals",
            "a history with arrivals needs a natural key of one column, which the next entity takes "
            "the next value of",
        )
    plan = outcome.plan
    assert plan is not None
    column_plan = plan.column_plan(natural[0])
    if column_plan.format is not None:
        raise refuse(
            emit,
            printable(natural[0]),
            "the history declares arrivals, and a new entity needs a new natural key; this one "
            "follows an identifier format, whose values are dealt over the entities genesis has; "
            "take it off the identifiers list or drop arrivals",
        )
    driver = None if plan.relations is None else plan.relations.driver(natural[0])
    layout = getattr(driver, "layout", None)
    return key_rule(
        emit,
        natural,
        {natural[0]: _key_column(column_plan)},
        genesis_rows=entities,
        identifier=layout if isinstance(layout, IdentifierKey) else None,
    )


def _check_arrivals(
    rule: ContinuedHistory,
    outcome: "EmitOutcome",
    pick: HistoryPick,
    cont: Continuation,
    simulation: Mapping[str, Any],
) -> Tuple[Optional[Arrivals], Optional[KeyRule]]:
    """The arrivals a rule declares and the history's key past ``E``, held to what a new entity needs; ``None`` for none."""
    if rule.arrivals is None:
        return None, None
    parent, keys = pick.entry.parent, outcome.resolved.keys
    relationships = () if keys is None else keys.relationships
    link = None if parent is None else parent.relationship
    if link and any(r.name == link and r.cardinality == "one_to_one" for r in relationships):
        raise refuse(
            rule.emit,
            "arrivals",
            "the history's parent relationship is one_to_one, and a new entity takes a parent that "
            "has an entity already",
        )
    entity_key = _entity_key_of(rule.emit, outcome, pick.entities)
    check_arrival_rows(rule.emit, outcome.plan, _keys_of(outcome, "primary"))
    arrivals = Arrivals(
        cont,
        rule.arrivals,
        entities=pick.entities,
        multiplier=largest_multiplier(simulation, cont),
    )
    return arrivals, entity_key


def key_rule_of(emit: str, outcome: "EmitOutcome") -> KeyRule:
    """The key rule of an emit's stream, or ``FLX-3403`` (:func:`~flux_engine.clone.keys.key_rule`).

    The one place a continued emit's key is read from the contract and the plan: ``plan`` reports
    its room and the driver numbers rows by it, so the two cannot disagree. A STRING key's layout is
    the very one the generator laid the column out with (``plan.relations.driver``, built from the
    permutation key of the seed tree), so ``continued_key`` is the key genesis's own path gives a row;
    a key the generator laid out as anything else is refused. An emit with no plan is refused too.

    The primary key is the contract's ``primary`` entity column, the natural entity and the start
    are the contract's ``natural`` entity and validity start, and ``N`` is the plan's rows.
    """
    plan = outcome.plan
    if plan is None:
        raise refuse(emit, None, "the emit is generated from no plan, so it has no key to continue")
    primary, natural = _keys_of(outcome, "primary"), _keys_of(outcome, "natural")
    semantics = declared_exposes(outcome.resolved.contract_document).get(emit, {})
    start = window_ends(semantics.get("semantics")).get("start")
    columns = {}
    identifier: Optional[IdentifierKey] = None
    for column_plan in plan.columns:
        column = column_plan.column
        name = nfc(column.name)
        columns[name] = _key_column(column_plan)
        if name in primary and column.logical_type.kind is LogicalKind.STRING:
            driver = None if plan.relations is None else plan.relations.driver(column.name)
            if isinstance(driver, IdentifierKey):
                identifier = driver
    return key_rule(
        emit,
        primary,
        columns,
        genesis_rows=plan.rows,
        entity=natural,
        start=None if start is None else nfc(start),
        identifier=identifier,
    )


def _repeated_by_history(entry: HistoryEntry, outcome: "EmitOutcome") -> FrozenSet[str]:
    """The columns a history sets with no regard to a key of its versions.

    Its validity dates, and what every version of an entity shares: the natural key and the row of each
    relationship. Any other key is laid out for each version (a tracked, an activation or an end
    column is refused as a key).
    """
    semantics = declared_exposes(outcome.resolved.contract_document).get(nfc(entry.emit), {})
    keys = outcome.resolved.keys
    links = () if keys is None else keys.relationships
    return frozenset(
        [
            *(nfc(name) for name in window_ends(semantics.get("semantics")).values()),
            *_keys_of(outcome, "natural"),
            *(nfc(name) for link in links for name in link.from_columns),
        ]
    )


def _own_key_rule(emit: str, outcome: "EmitOutcome", column: str) -> KeyRule:
    """The key rule of *column*, a key of the history *emit* besides its primary one, or ``FLX-3403``."""
    plan = outcome.plan
    assert plan is not None  # key_rule_of refuses an emit with no plan
    driver = None if plan.relations is None else plan.relations.driver(column)
    held = _key_column(plan.column_plan(column))
    if held.kind is LogicalKind.INT and not isinstance(driver, KeyGrid):
        raise refuse(
            emit,
            printable(column),
            "the column is a unique key and takes its values from another one, so a version the "
            "clone adds has no value of its own for it; take the unique entity off the column",
        )
    try:
        return key_rule(
            emit,
            (column,),
            {column: held},
            genesis_rows=plan.rows,
            identifier=driver if isinstance(driver, IdentifierKey) else None,
        )
    except FluxError as error:
        raise FluxError(
            error.code,
            f"{error.detail}. The column is a unique key, and each version a clone adds needs a value of "
            "its own for it: declare it so, or take the unique entity off the column",
        ) from None


def check_version_keys(
    history: HistoryEntry, outcome: "EmitOutcome", events: EventsEntry, columns: Collection[str]
) -> Tuple[KeyRule, ...]:
    """The rule of each key a version of *history* holds alone: its surrogate key and every other unique one.

    A row the history gains takes each of them by its place (:func:`~flux_engine.clone.keys.continued_key`),
    so none repeats. A key of the entity and the start needs no rule. A unique column the history sets
    itself, such as its start or the natural key, repeats in a recorded run too: it is not among them.

    Refused (``FLX-3403``), naming the emit and the column: a unique key that cannot go on past the
    recorded rows, and an *events* emit whose *columns* read one, since a version's place is not known
    when its event is written. ``plan`` and the start of a clone make the check, and so does an
    export; a clone that runs is not held to it, so one started before the check goes on.
    """
    emit = nfc(history.emit)
    surrogate = key_rule_of(emit, outcome)
    unique = _keys_of(outcome, "unique")
    set_here = _repeated_by_history(history, outcome)
    others = [name for name in dict.fromkeys(unique) if name not in {*set_here, *surrogate.columns}]
    rules = [_own_key_rule(emit, outcome, name) for name in others]
    mapped = [nfc(held) for _, held in (*events.before, *events.after)]
    for name in [*(nfc(column) for column in columns), *mapped]:
        if name in others:
            raise refuse(
                nfc(events.emit),
                printable(name),
                f"the column reads a unique key of {printable(emit)}, which a version the clone "
                "adds takes only when it is exported; a continued events emit does not carry it",
            )
    return (*(() if surrogate.kind == VERSION else (surrogate,)), *rules)


def check_new_clone(checked: Optional[CheckedContinuation]) -> None:
    """:func:`check_version_keys` of every stream of *checked*: what ``plan`` asks besides the block's own check."""
    for stream in () if checked is None else checked.streams:
        assert stream.history is not None
        names = [column.column.name for column in stream.outcome.plan.columns]
        check_version_keys(stream.history.entry, stream.history.outcome, stream.entry, names)


#: Names of the powers of a thousand a key room past :data:`_PLAIN_ROOM` is written in.
_ROOM_WORDS = (
    (10**39, "duodecillion"),
    (10**36, "undecillion"),
    (10**33, "decillion"),
    (10**30, "nonillion"),
    (10**27, "octillion"),
    (10**24, "septillion"),
    (10**21, "sextillion"),
    (10**18, "quintillion"),
    (10**15, "quadrillion"),
)
#: The most a key room is written as a plain integer.
_PLAIN_ROOM = 10**15


def _room_text(room: int) -> str:
    """A key room in rows: a plain integer up to 10**15, else four significant digits and a word.

    ``9223372036854775607`` is ``9.223 quintillion``. No exponent is ever written, so a line reads
    the same wherever it is printed.
    """
    if room <= _PLAIN_ROOM:
        return str(max(room, 0))
    for scale, word in _ROOM_WORDS:
        if room >= scale:
            return f"{_short(Fraction(room, scale))} {word}"
    raise AssertionError("unreachable: every room above the plain integers has a word")


# -- the reach ----------------------------------------------------------------------------------


def _reach_columns(
    result: "PipelineResult", rules: Sequence[ContinuedHistory]
) -> List[ReachColumn]:
    """The columns that bound the reach: each history's validity columns, then its events emits' ``date`` and ``at``."""
    outcomes = _outcomes(result)
    found: List[ReachColumn] = []

    def add(emit: str, names: Sequence[str]) -> None:
        outcome = outcomes.get(nfc(emit))
        if outcome is None:
            return
        by_name = {nfc(column.name): column for column in outcome.expose.columns}
        for name in names:
            column = by_name.get(nfc(name))
            if column is not None:
                found.append(reach_column(emit, column))

    ruled = {held.emit for held in rules}
    for held in sorted(rules, key=lambda rule: rule.emit):
        source = outcomes.get(held.emit)
        if source is not None:
            semantics = declared_exposes(source.resolved.contract_document).get(held.emit, {})
            add(held.emit, list(window_ends(semantics.get("semantics")).values()))
    events = declared_events(result.cast.simulation, where=result.cast.simulation_id)
    for entry in sorted((e for e in events if nfc(e.of) in ruled), key=lambda e: nfc(e.emit)):
        add(entry.emit, [entry.date, *([entry.at] if entry.at is not None else [])])
    return found


def reach_for(result: "PipelineResult", rules: Sequence[ContinuedHistory]) -> Optional[Reach]:
    """How far a continuation of the histories *rules* may reach; ``None`` when no range end bounds it.

    The one reckoning ``plan`` reports and the clone driver enforces, so they cannot disagree: the
    least declared range end over the histories' validity columns and their events emits' ``date``
    and ``at`` (:func:`~flux_engine.clone.keys.reach_of`), the minimum over all of the block's histories.
    """
    return reach_of(_reach_columns(result, rules))


def _instant(milliseconds: int) -> str:
    """*milliseconds* since the epoch as a UTC instant, or the number when no date holds it."""
    try:
        moment = _EPOCH + timedelta(milliseconds=milliseconds)
    except OverflowError:
        return f"{milliseconds} ms"
    return moment.isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _reach_line(reach: Optional[Reach]) -> str:
    """The line of the reach a clone enforces, the least over the block's histories."""
    ends = (
        "none (no range end declared)"
        if reach is None
        else f"{_instant(reach.until)} (range end of {printable(reach.emit)}.{printable(reach.column)})"
    )
    return f"continuation: clone reach {ends}, the least over the histories, which a clone enforces"


# -- the rate after G ---------------------------------------------------------------------------


def _short(value: Fraction) -> str:
    """*value* to four significant digits, written without an exponent at any magnitude.

    The float's exact value is rounded half up, so 12345 is 12350 (``.4g`` would give 12340).
    """
    exact = Decimal(float(value))
    rounded = exact.quantize(Decimal(1).scaleb(exact.adjusted() - 3), rounding=ROUND_HALF_UP)
    text = format(rounded, "f")
    return text.rstrip("0").rstrip(".") if "." in text else text


def _rate_of(mean: Fraction, unit: int) -> Optional[str]:
    """Changes per entity-year of a dwell whose mean is *mean* in units of *unit* a day."""
    days = mean / unit
    if days <= 0:
        return None
    return _short(YEAR_DAYS / days)


def _rates_of(cont: Continuation) -> str:
    """The rate text of a continuation: the means the step cap reads, one rate each, as years over days."""
    means = _means(cont)
    family = cont.family
    names: List[Optional[str]]
    if family is None or family.given is None:
        names = [None] * len(means)
    else:
        names = [printable(state) for state, _ in family.states]
        if family.otherwise is not None:
            names.append("otherwise")
        names.extend(["length"] * (len(means) - len(names)))
    pairs = [
        (name, _rate_of(mean, cont.day) or "n/a")
        for name, (_, mean) in zip(names, means, strict=True)
    ]
    if len(pairs) == 1 and pairs[0][0] is None:
        return pairs[0][1]
    return ", ".join(f"{name}={rate}" for name, rate in pairs)


def _layout_rate(pick: Optional[HistoryPick]) -> str:
    """Changes per entity-year the layout makes before ``G``: a mean over the window, ``n/a`` for none.

    ``(rows - entities) / entities`` changes per entity, over the years from ``timeBounds.start`` to
    ``G`` (the entry's ``until``), the year being :data:`~flux_engine.clone.block.YEAR_DAYS`. It is
    the mean over the whole window, not any entity's rate: each entity starts where its first start
    is drawn, so the rate of one entity cannot be stated without a draw. Every number is the plan's
    own (``rows`` and ``entities`` after ``--scale``, the window start and ``until``).
    """
    if pick is None or pick.entities <= 0:
        return "n/a"
    horizon = unit_of(pick.entry.until, pick.kind)
    horizon_ms = horizon * _DAY_MS if pick.kind is LogicalKind.DATE else horizon
    years = Fraction(horizon_ms - pick.window_start, _DAY_MS) / YEAR_DAYS
    if years <= 0:
        return "n/a"
    return _short(Fraction(pick.rows - pick.entities, pick.entities) / years)


def _arrivals_line(emit: str, arrivals: Arrivals, key: KeyRule) -> str:
    """The rate of new entities, the envelope, and how long the natural key has room for at the envelope."""
    room = key.room
    assert room is not None  # an entity's key is an identifier or an INT, never the version key
    lasts = (
        "none come"
        if arrivals.envelope == 0
        else f"at least {_short(room / arrivals.envelope / YEAR_DAYS)} years at the envelope"
    )
    seasons = ""
    if not arrivals.constant:
        start = arrivals.cont.horizon
        mean = arrivals.expected_between(start, start + 365 * arrivals.cont.day) / 365
        seasons = f" times the seasonal factors ({_short(mean)} a day over the first 365 days)"
    return (
        f"continuation: {printable(emit)}: new entities: {_short(arrivals.per_day)} a day{seasons}, "
        f"drawn under an envelope of {_short(arrivals.envelope)} a day; key room "
        f"{printable(key.columns[0])} {_room_text(room)} entities, {lasts}"
    )


def _lines_of(checked: CheckedContinuation) -> Tuple[str, ...]:
    lines: List[str] = []
    for held in checked.histories:
        emit = nfc(held.rule.emit)
        rooms = ", ".join(
            f"{printable(nfc(stream.entry.emit))} "
            + ("unbounded" if stream.rule.room is None else f"{_room_text(stream.rule.room)} rows")
            for stream in checked.streams
            if nfc(stream.entry.of) == emit
        )
        lines.append(
            f"continuation: {printable(emit)}: key room {rooms or 'none'}; "
            f"changes per entity-year: {_layout_rate(held.pick)} before G (the layout's mean over "
            f"the window), {_rates_of(held.cont)} after G (the dwell)"
        )
        if held.arrivals is not None and held.entity_key is not None:
            lines.append(_arrivals_line(emit, held.arrivals, held.entity_key))
    lines.append(_reach_line(checked.reach))
    return tuple(lines)


def plan_lines(result: "PipelineResult") -> Tuple[str, ...]:
    """One line per continued history and one for the reach a clone enforces; ``()`` for no block.

    Nothing here draws or reads a row: the reach is the contract's declared ranges and the rate is
    the declared dwell, so the lines name no count, key or value of generated records.
    """
    checked = check_continuation(result)
    return () if checked is None else _lines_of(checked)
