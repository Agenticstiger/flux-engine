# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""A projected emit's rows, taken from the history it projects (ADR 0027).

A projected emit declares no ``rows``. Its count is worked out at plan time from the history's
layouts alone, and each of its rows names the history row it is read from. One entry of
:data:`KINDS` stands for each kind of projection that has a generator, with two members:

* ``count``: the number of rows the history gives the projection;
* ``sources``: for a range of the projection's rows, the history row each is taken from.

Change events (section 4, :mod:`flux_engine.generator.events`) and periodic rows (section 5,
:mod:`flux_engine.generator.periods`) take their own members of :class:`ProjectionKind`, and
build their rows from the history's rows and the emit's own cells rather than copy one history
row a row.

A snapshot (section 3) is one row per entity, in entity order: each row is the entity's last
version, every column its final value, the rules included. ``ended: drop`` leaves out the entities
the history ended, so its count is the entities less the ended ones. It draws nothing and adds no
path.

:func:`project_plan` turns a planned emit into a projected one: it sets the emit's ``rows`` to the
derived count and attaches a :class:`ProjectionPlan`, which :func:`projection_rows` reads when a
slice of the emit is asked for. Every process that writes a slice works out what the slice needs
of the history once (:func:`sources_of`) and keeps it. A projection draws nothing, so the plan
document holds the count and the history's digest, and no seed path is added.

Every refusal is ``FLX-3403``.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from fractions import Fraction
from typing import (
    Any,
    Callable,
    Container,
    Dict,
    FrozenSet,
    Iterable,
    Mapping,
    Optional,
    Sequence,
    Tuple,
)

import numpy as np

from flux_engine.core.canonical import nfc
from flux_engine.core.errors import FluxError
from flux_engine.core.seedtree import SeedTreeRoot
from flux_engine.core.sizing import FLX_3405, MOST_ROWS
from flux_engine.generator import events as _events
from flux_engine.generator import memo_check
from flux_engine.generator import periods as _periods
from flux_engine.generator.families import Family
from flux_engine.generator.history import HistoryPlan, plan_history
from flux_engine.generator.rows import (
    ColumnPlan,
    GeneratorPlan,
    bin_class,
    generate_row_slice,
    is_binned,
    level_index,
    with_rules,
)
from flux_engine.generator.versionview import clear_views
from flux_engine.seam.keys import ContractKeys
from flux_engine.seam.projections import (
    EVENTS_KEY,
    GENERATED_PROJECTIONS,
    PERIODS_KEY,
    PROJECTION_KEYS,
    SNAPSHOTS_KEY,
    events_entry_of,
    periods_entry_of,
    snapshot_entry_of,
)

__all__ = [
    "KINDS",
    "ProjectionKind",
    "NEW_PLAN_BOUNDS",
    "ProjectionPlan",
    "RunBounds",
    "chain_of",
    "derived_rows",
    "drawn_in_some_kind",
    "fallback_notes",
    "held_givens",
    "implied_marginal",
    "refuse_rows",
    "projection_of",
    "projection_rows",
    "project_plan",
    "refuse",
    "refuse_links_over_projected_keys",
    "sources_of",
]

#: How many sources a process keeps (each holds an array over the projection's rows).
_SOURCES_KEPT = 4
_SOURCES: Dict[Tuple[Any, ...], "np.ndarray"] = {}
#: The projected emits a process made whole for a window over siblings, newest last.
_WHOLE_KEPT = 4
_WHOLE: Dict[Tuple[Any, ...], Tuple[Tuple[Any, ...], ...]] = {}


def _code() -> Any:
    from flux_engine.generator import relations

    return relations.FLX_3403


def _refuse(message: str) -> FluxError:
    """``FLX-3403`` (imported here: relations imports the generator's rows)."""
    return FluxError(_code(), message)


refuse = _refuse


@dataclass(frozen=True)
class ProjectionPlan:
    """What a projected emit's plan carries: its kind, the history's plan and the entry's options.

    ``history`` is the plan of the emit the entry's ``of`` names, as the relational plan left it.
    ``ended`` is a snapshot's ``ended`` (``keep`` or ``drop``) and ``entry`` the entry of an
    events or a periods projection. ``root`` is the run root a kind's functions read; it is set
    for the moment of a call and is no part of the plan. ``held`` names the columns the entry sets
    that a column of the emit is drawn given: a column of the version, whose level is the
    version's (ADR 0027, the amendment of 2026-11-25), and a column a kind of a periods entry
    overrides, whose level is the override's on that kind's rows (the amendment of 2026-11-26);
    the level is held in the row before the emit's own cells are drawn. ``fallback`` names those
    of them that may hold a value no level of the emit's column names: a column drawn given such a
    column is drawn from its own distribution there. ``marginals`` holds that distribution for
    each such column that has one implied by the declarations (:func:`implied_marginal`): the
    column, then each of its levels with its exact share (``"n/d"``); a fallback column with none
    is drawn from its declared support, evenly. ``overridden`` says the draw holds a level engine
    0.12.0 did not hold (:func:`held_givens`), which ``plan.json`` records; it is no part of the
    projection member, which names what is held.
    """

    kind: str
    of: str
    history: GeneratorPlan
    ended: str = "keep"
    entry: Any = None
    root: Optional[SeedTreeRoot] = field(default=None, compare=False, repr=False)
    window: Optional[Tuple[int, int]] = None
    #: The rows a periodic emit may be estimated to derive, checked while a plan is made; ``None``
    #: for a recorded plan, which states its rows and is run with no estimate. An acceptance bound,
    #: no part of the rows, so the plan records it apart (``maxRows``) and not in this member.
    budget: Optional[int] = field(default=None, compare=False)
    #: A periods entry's first and last period day, from the contract's range on the period column
    #: (:func:`~flux_engine.generator.periods.period_range`); ``None`` where the range cuts nothing
    #: or the plan does not hold the column to it (ADR 0024, the amendment of 2026-11-25).
    clip: Optional[Tuple[Optional[str], Optional[str]]] = None
    held: Tuple[str, ...] = ()
    fallback: Tuple[str, ...] = ()
    marginals: Tuple[Tuple[str, Tuple[Tuple[str, str], ...]], ...] = ()
    overridden: bool = field(default=False, compare=False)

    def as_document(self) -> Dict[str, Any]:
        """The ``projection`` member of the plan's document: where the rows come from."""
        document: Dict[str, Any] = {
            "kind": self.kind,
            "of": self.of,
            "ended": self.ended,
            "history": self.history.digest().value,
        }
        optional = {
            "entry": None if self.entry is None else self.entry.as_member(),
            "heldGivens": list(self.held) or None,
            "fallbackGivens": list(self.fallback) or None,
            "fallbackMarginals": {name: dict(shares) for name, shares in self.marginals} or None,
        }
        document.update({key: value for key, value in optional.items() if value is not None})
        if self.clip is not None:
            document["periodRange"] = list(self.clip)
        return document


@dataclass(frozen=True)
class RunBounds:
    """What a run holds its projections to: the periodic rows' budget, and the period column's range.

    With ``estimate``, a run that makes a plan, a periods entry is refused when it is estimated to
    derive more rows than ``budget`` (``None`` for
    :data:`~flux_engine.generator.periods.DEFAULT_PERIODIC_ROWS`); a run of a recorded plan makes
    no estimate. ``ranges`` cuts a periods entry's periods at the period column's contract range
    (ADR 0024, the amendment of 2026-11-25), which a recorded plan without ``rangeSetters`` does
    not. ``after`` draws a column given a column of the version after the projection (ADR 0027,
    the amendment of 2026-11-25), which a recorded plan without ``projectedGivens`` does not.
    ``overrides`` draws one given a kind's override too, and a column only some kinds override
    given the level the other kinds' rows hold (the amendment of 2026-11-26), which a recorded
    plan without ``projectedGivens: "afterOverrides"`` does not. ``reads`` makes a plan that reads
    a projected emit through a link read the projected rows, which a recorded plan without
    ``projectedReads`` does not (ADR 0027, the amendment of 2026-11-26).
    """

    budget: Optional[int] = None
    ranges: bool = False
    estimate: bool = False
    after: bool = True
    overrides: bool = True
    reads: bool = True


#: What a new plan holds its projections to: the default budget, estimated, and the columns' ranges.
NEW_PLAN_BOUNDS = RunBounds(ranges=True, estimate=True)


@dataclass(frozen=True)
class ProjectionKind:
    """One kind of projection: how many rows it has and which history row each is read from.

    ``sources`` is, for a snapshot, an array of the history row each row copies. A kind that
    builds its rows itself gives ``rows``, which takes the plan, what ``sources`` returned, the
    range of rows and the run root.
    """

    count: Callable[[HistoryPlan, ProjectionPlan], int]
    sources: Callable[[HistoryPlan, ProjectionPlan], Any]
    rows: Optional[
        Callable[[GeneratorPlan, Any, int, int, SeedTreeRoot], Tuple[Tuple[Any, ...], ...]]
    ] = None


# -- the history's layout -----------------------------------------------------------------------


def chain_of(history: GeneratorPlan, root: SeedTreeRoot) -> HistoryPlan:
    """The version layout of *history*'s emit: its entities, versions per entity and ended entities.

    Worked out once per process (:func:`~flux_engine.generator.history.plan_history` keeps it).
    """
    from flux_engine.generator.relations import history_pick_of

    pick = history_pick_of(history)
    if pick is None:
        raise _refuse(
            f"projection of {history.expose.expose_id!r}: the emit has no history to project"
        )
    if pick.parent_lifetime is not None:
        from flux_engine.generator.relations import bound_history_of

        return bound_history_of(history, root)
    return plan_history(
        root,
        history.sim_id,
        history.expose.expose_id,
        pick.entry,
        kind=pick.kind,
        rows=pick.laid_rows,
        entities=pick.entities,
        time_bounds=(pick.window_start,),
        ranged=pick.ranged,
    )


# -- snapshots ----------------------------------------------------------------------------------


def _kept_entities(chain: HistoryPlan, projection: ProjectionPlan) -> "np.ndarray":
    """The entities a snapshot holds, in entity order: all of them, or the live ones under ``drop``."""
    if projection.ended == "drop" and chain.ended is not None:
        return np.flatnonzero(~chain.ended).astype(np.int64)
    return np.arange(chain.entities, dtype=np.int64)


def _snapshot_count(chain: HistoryPlan, projection: ProjectionPlan) -> int:
    """``E`` less the ended entities under ``ended: drop`` (ADR 0027 section 3), else ``E``."""
    if projection.ended == "drop" and chain.ended is not None:
        return chain.entities - int(chain.ended.sum())
    return chain.entities


def _snapshot_sources(chain: HistoryPlan, projection: ProjectionPlan) -> "np.ndarray":
    """The last version row of each kept entity, in entity order."""
    kept = _kept_entities(chain, projection)
    return (chain.versions.offsets[kept] + chain.versions.counts[kept] - 1).astype(np.int64)


KINDS: Dict[str, ProjectionKind] = {
    SNAPSHOTS_KEY: ProjectionKind(count=_snapshot_count, sources=_snapshot_sources),
    EVENTS_KEY: ProjectionKind(
        count=_events.count, sources=_events.sources, rows=_events.events_rows
    ),
    PERIODS_KEY: ProjectionKind(
        count=_periods.count, sources=_periods.sources, rows=_periods.periods_rows
    ),
}


# -- the entry of an emit -----------------------------------------------------------------------


def projection_of(
    extension: Optional[Mapping[str, Any]], emit: str
) -> Optional[Tuple[str, str, Any]]:
    """The generated projection *emit*'s bound extension holds: its key, its ``of`` and its options.

    The options are a snapshot's ``ended`` and, for events and periods, the entry itself. ``None``
    for an emit with none, or with a kind this build does not generate (the plan refuses that
    one earlier, :func:`~flux_engine.seam.projections.refuse_projection`).
    """
    if extension is None:
        return None
    for key in PROJECTION_KEYS:
        if key not in extension or key not in GENERATED_PROJECTIONS:
            continue
        found = _entry_of_key(key, extension, emit)
        if found is not None:
            return found
    return None


def _entry_of_key(
    key: str, extension: Mapping[str, Any], emit: str
) -> Optional[Tuple[str, str, Any]]:
    """The key, ``of`` and options of *emit*'s entry under *key*, or ``None`` for none."""
    if key == SNAPSHOTS_KEY:
        snapshot = snapshot_entry_of(extension, emit, refusal=_code())
        return None if snapshot is None else (key, snapshot.of, snapshot.ended)
    entry: Any
    if key == EVENTS_KEY:
        entry = events_entry_of(extension, emit, refusal=_code())
    elif key == PERIODS_KEY:
        entry = periods_entry_of(extension, emit, refusal=_code())
    else:
        return None
    return None if entry is None else (key, entry.of, entry)


# -- the plan -----------------------------------------------------------------------------------


def _budget_of(bounds: RunBounds) -> Optional[int]:
    """The budget a projection is estimated against, or ``None`` for a run with no estimate."""
    if not bounds.estimate:
        return None
    return _periods.DEFAULT_PERIODIC_ROWS if bounds.budget is None else bounds.budget


def _projection(
    found: Tuple[str, str, Any], history: GeneratorPlan, plan: GeneratorPlan, bounds: RunBounds
) -> ProjectionPlan:
    """The projection of *plan*'s emit, after the checks that need the history's plan.

    With *bounds*' ``after`` (every new plan), a column drawn given a column of the version is drawn
    given the level the version holds; without it (a recorded plan without ``projectedGivens``) it
    is drawn as engine 0.11.1 drew it, given the level the column's own draw made. With its
    ``overrides`` as well, a kind's override is held as a column of the version is.
    """
    key, of, options = found
    if key not in KINDS:
        raise _refuse(f"{key} ({plan.expose.expose_id}) has no generator")
    if key == SNAPSHOTS_KEY:
        names = {column.column.name for column in history.columns}
        missing = [column.column.name for column in plan.columns if column.column.name not in names]
        if missing:
            raise _refuse(
                f"{key} ({plan.expose.expose_id}): {missing[0]!r} is not a column of {of!r}"
            )
        return ProjectionPlan(key, of, history, options)
    (held, fallback, marginals), overridden = _draw_after(key, options, history, plan, bounds)
    _refuse_rules_on_projected_cells(key, projected_cells(key, options, history, plan), plan)
    clip = None
    if key == PERIODS_KEY and bounds.ranges and plan.time_bounds is not None:
        declared = plan.column_plan(options.column).column.declared_range
        if declared is not None and options.grain is not None:
            clip = _periods.period_range(options, plan.time_bounds, declared)
    return ProjectionPlan(
        key,
        of,
        history,
        entry=options,
        window=plan.time_bounds,
        budget=_budget_of(bounds),
        clip=clip,
        held=held,
        fallback=fallback,
        marginals=marginals,
        overridden=overridden,
    )


#: What a projected emit holds for its columns drawn given a cell the entry sets:
#: :class:`ProjectionPlan`'s ``held``, ``fallback`` and ``marginals``.
HeldDraw = Tuple[
    Tuple[str, ...], Tuple[str, ...], Tuple[Tuple[str, Tuple[Tuple[str, str], ...]], ...]
]


def _draw_after(
    key: str, entry: Any, history: GeneratorPlan, plan: GeneratorPlan, bounds: RunBounds
) -> Tuple[HeldDraw, bool]:
    """What the emit holds (:func:`held_givens`), and whether engine 0.12.0 would have held other.

    The second member is false for a plan made under the bounds of a recorded plan, which holds
    what that plan held.
    """
    if not bounds.after:
        _unheld_givens(key, entry, projected_cells(key, entry, history, plan), plan)
        return ((), (), ()), False
    found = held_givens(key, entry, history, plan, bounds)
    if not bounds.overrides:
        return found, False
    return found, found != _held_before_overrides(key, entry, history, plan)


def _held_before_overrides(
    key: str, entry: Any, history: GeneratorPlan, plan: GeneratorPlan
) -> Optional[HeldDraw]:
    """What engine 0.12.0 held for the emit, or ``None`` where it refused a given over an override."""
    sets = projected_cells(key, entry, history, plan)
    overridden = {name for _, name, _ in _overrides_of(key, entry)}
    if any(parent in overridden for _, parent in _given_over_projected(sets, plan)):
        return None
    return held_givens(key, entry, history, plan, RunBounds(overrides=False))


def projected_cells(
    key: str, entry: Any, history: GeneratorPlan, plan: GeneratorPlan
) -> Dict[str, str]:
    """The columns an events or a periods entry sets on its emit's rows, each with the role it sets it in.

    Periods set the period column, its dates, each kind's overrides and every column that names a
    column of the history's emit; events set ``op``, ``at``, ``date``, the ``type`` column, the
    before and after images and every column that names a column of the history's emit (ADR 0027
    sections 4 and 5).
    """
    return projected_cell_names(
        key,
        entry,
        [column.column.name for column in history.columns],
        [column.column.name for column in plan.columns],
    )


def projected_cell_names(
    key: str, entry: Any, history_columns: Iterable[str], emit_columns: Iterable[str]
) -> Dict[str, str]:
    """:func:`projected_cells` from the names of the history's columns and of the emit's own.

    Known before any plan is built, so a column the entry sets can be told from one the emit draws.
    """
    found, about = _period_cells(entry) if key == PERIODS_KEY else _event_cells(entry)
    version = set(history_columns)
    for name in emit_columns:
        if name in version:
            found.setdefault(name, about)
    return found


def _period_cells(entry: Any) -> Tuple[Dict[str, str], str]:
    """The columns a periods entry sets besides the history's own, and what the others are."""
    found = {entry.column: "its period column"}
    for name in entry.dates:
        found.setdefault(name, "one of its dates")
    for index, kind in enumerate(entry.kinds):
        for name, _ in kind.overrides:
            found.setdefault(name, f"an override of kinds[{index}]")
    return found, "a column of the version the row carries"


def _event_cells(entry: Any) -> Tuple[Dict[str, str], str]:
    """The columns an events entry sets besides the history's own, and what the others are."""
    found: Dict[str, str] = {}
    for name, role in (
        (entry.op, "its op column"),
        (entry.at, "its at column"),
        (entry.date, "its date column"),
        (entry.type_column, "its type column"),
    ):
        if name is not None:
            found.setdefault(name, role)
    for name, _ in entry.before:
        found.setdefault(name, "a before image")
    for name, _ in entry.after:
        found.setdefault(name, "an after image")
    return found, "a column of the version the event is about"


def _rule_setters(rules: Any) -> Dict[str, str]:
    """The columns a plan's rules set, each with what sets it; none for a plan with no rules."""
    setters: Dict[str, str] = {}
    if rules is None:
        return setters
    for rule in rules.rules:
        for column in (*rule.determines, *rule.to_columns):
            setters.setdefault(column, f"the rule {rule.id!r}")
    for column in rules.determined:
        setters.setdefault(column, "a rule")
    for rate in rules.rates:
        setters.setdefault(rate.column, "its seasonal rates")
    return setters


def _refuse_rules_on_projected_cells(
    key: str, sets: Mapping[str, str], plan: GeneratorPlan
) -> None:
    """Refuse (``FLX-6203``) a rule of the emit that sets a column the projection sets.

    The emit's rules run over its rows once the projection has set its cells, so a rule that set
    one of them would be a second source for it.
    """
    rules = plan.rules
    if rules is None:
        return
    from flux_engine.expr2.errors import FLX_6203

    setters = _rule_setters(rules)
    for column, role in sets.items():
        if column in setters:
            raise FluxError(
                FLX_6203,
                f"column {column!r} has more than one source: the {key} entry "
                f"({plan.expose.expose_id}) sets it as {role}, and {setters[column]} sets it too",
            )
    _refuse_reads_through_projected_keys(key, sets, plan)


def _given_over_projected(
    sets: Mapping[str, str], plan: GeneratorPlan, drawn: FrozenSet[str] = frozenset()
) -> Iterable[Tuple[ColumnPlan, str]]:
    """Each column the emit draws given a column the projection sets, with that column.

    A column the entry sets itself is replaced as well and is no source of a disagreement, unless
    it is one of *drawn*: a column some kinds of a periods entry override and the others leave to
    the emit's draw (:func:`drawn_in_some_kind`).
    """
    for column_plan in plan.columns:
        if column_plan.column.name in sets and column_plan.column.name not in drawn:
            continue
        for parent in column_plan.statistics.parents:
            if parent in sets:
                yield column_plan, parent


def held_givens(
    key: str,
    entry: Any,
    history: GeneratorPlan,
    plan: GeneratorPlan,
    bounds: RunBounds = RunBounds(),
) -> HeldDraw:
    """The columns the entry sets a column of the emit is drawn given, those that may hold no level, and the draws there.

    Such a column's level is the one the row holds: the entry's cells are set before the emit
    draws its own, so the column drawn given it reads the version's level for a column of the
    version (ADR 0027, the amendment of 2026-11-25). With *bounds*' ``overrides`` (every new plan)
    it reads, for a column a kind of a periods entry overrides, the override's level on that
    kind's rows, and on the other kinds' rows the version's, or the level of the row's own draw
    for a column of the emit's own (the amendment of 2026-11-26); a column some kinds override is
    drawn on the other kinds' rows, so it is drawn given the level those rows hold. Refused
    (``FLX-3403``), as a draw this cannot serve, is a column drawn given any other cell the entry
    sets (an op, at, date, type or period column, a before or after image, and without
    ``overrides`` a kind's override), whose values are not drawn from the column's levels; and a
    column with ``allocation: exact``, whose classes are allotted by the draw of its parent.

    A column the entry may fill with a value that is none of the emit's levels
    (:func:`_held_reason`) is the second member. Where a row holds such a value, the column drawn
    given it is drawn from the marginal its parent's level weights and its own table imply
    (:func:`implied_marginal`, the third member, one entry for each such column), else from its
    own declared support, evenly, and is refused when it has neither.
    """
    sets = projected_cells(key, entry, history, plan)
    own, _ = _period_cells(entry) if key == PERIODS_KEY else _event_cells(entry)
    kinds = bounds.overrides and key == PERIODS_KEY
    if kinds:
        own = {name: own[name] for name in (entry.column, *entry.dates)}
    drawn = drawn_in_some_kind(entry, _names_of(history)) if kinds else frozenset()
    held: Dict[str, None] = {}
    fallback: Dict[str, None] = {}
    marginals: Dict[str, Tuple[Tuple[str, str], ...]] = {}
    for column_plan, parent in _given_over_projected(sets, plan, drawn):
        name = column_plan.column.name
        where = (
            f"{key} entry ({plan.expose.expose_id}): column {name!r} is drawn given {parent!r}, "
            f"which the entry sets as {sets[parent]}"
        )
        _refuse_unservable(where, column_plan, parent, parent in own, kinds)
        reason = (
            _held_reason(entry, history, plan, parent)
            if kinds
            else _unheld_reason(history, plan, parent)
        )
        if reason is not None:
            unnamed = f"{where}, and {reason}, which no level of {parent!r} names"
            shares = _fallback_draw(unnamed, column_plan, parent, history, plan)
            fallback[parent] = None
            if shares is not None:
                marginals[name] = tuple((level, str(share)) for level, share in shares.items())
        held[parent] = None
    return tuple(sorted(held)), tuple(sorted(fallback)), tuple(sorted(marginals.items()))


def _refuse_unservable(
    where: str, column_plan: ColumnPlan, parent: str, is_own: bool, kinds: bool
) -> None:
    """Refuse (``FLX-3403``) a column drawn given a cell of the entry's own, or allotted by its parent.

    With *kinds* a kind's override is served, and the cell is a periods entry's period column.
    """
    name = column_plan.column.name
    if is_own and kinds:
        raise _refuse(
            f"{where}; only a column of the version or a kind's override holds the level a column "
            f"of a periodic emit is drawn given; draw {name!r} given one of those, or on its own"
        )
    if is_own:
        raise _refuse(
            f"{where}; only a column of the version can be drawn given, since its level is the "
            "version's, and this one holds no level the history draws; draw "
            f"{name!r} given a column of the version, or on its own"
        )
    if column_plan.allocated_rows is not None:
        raise _refuse(
            f"{where}; {name!r} declares allocation: exact, whose classes are allotted by the "
            f"draw of {parent!r}, not by the level the row holds; drop the allocation, or "
            f"draw {name!r} on its own"
        )


def _fallback_draw(
    unnamed: str, column_plan: ColumnPlan, parent: str, history: GeneratorPlan, plan: GeneratorPlan
) -> Optional[Dict[str, Fraction]]:
    """The marginal a column draws where its parent holds no level, ``None`` for its support, or the refusal.

    *unnamed* is the refusal's opening: the column, its parent and what sets the value no level names.
    """
    found = implied_marginal(column_plan, parent, history, plan)
    if found is not None:
        return found[0]
    gap = _own_distribution_gap(column_plan)
    if gap is not None:
        name = column_plan.column.name
        raise _refuse(
            f"{unnamed}; {name!r} has no distribution of its own to draw from there ({gap}); "
            f"declare level weights for {parent!r} that name the levels the table of {name!r} is "
            f"keyed by, or declare a support for {name!r} that names the levels its table names, "
            "or draw it on its own"
        )
    return None


def _own_distribution_gap(column_plan: ColumnPlan) -> Optional[str]:
    """Why a column drawn given another has no support to draw from, or ``None`` when it has one.

    The support is its declared ``support``, equal weights over it, and it must name exactly the
    levels the column's table names, so no column given this one meets a level it has no row for.
    """
    statistics = column_plan.statistics
    if column_plan.family is not Family.CATEGORICAL or is_binned(column_plan):
        return "it is drawn from bins"
    if not statistics.support:
        return "it declares no support"
    table = statistics.level_weights_given
    named = set(next(iter(table.values()))) if table else set()
    if set(statistics.support) != named:
        return f"its support names {sorted(statistics.support)} and its table {sorted(named)}"
    return None


def implied_marginal(
    column_plan: ColumnPlan, parent: str, history: GeneratorPlan, plan: GeneratorPlan
) -> Optional[Tuple[Dict[str, Fraction], str]]:
    """The marginal of a column drawn given *parent*, and whose level weights gave it; ``None`` for none.

    ``P(D = d) = sum over c of w_c * P(D = d | C = c)``, from the level weights ``w`` that the
    declaration of *parent* gives the levels the column's table is keyed by, and the table's rows
    taken as shares. It needs no declaration of its own and fits nothing to data. The emit's column
    is read first, and the history's where the emit's declares no level weights (``"the emit's"``
    or ``"the history's"``, the second member). Exact (:class:`~fractions.Fraction`), summed over
    the levels in sorted order and normalised, so no run order or kernel path moves a digit.
    ``None`` when the column is drawn from bins, from several parents or by no table, or neither
    declaration gives a weight to every level of the table.
    """
    statistics = column_plan.statistics
    table = statistics.level_weights_given
    if (
        table is None
        or column_plan.family is not Family.CATEGORICAL
        or is_binned(column_plan)
        or tuple(statistics.parents) != (parent,)
    ):
        return None
    for source, label in ((plan, "the emit's"), (history, "the history's")):
        if not _has_column(source, parent):
            # A kind's override of a column the history does not have: the emit's weights alone.
            continue
        weights = _level_weights_of(source.column_plan(parent), table)
        if weights is not None:
            found = _mix(weights, table)
            if found is not None:
                return found, label
    return None


def _level_weights_of(
    column_plan: ColumnPlan, table: Mapping[str, Mapping[str, Any]]
) -> Optional[Dict[str, Fraction]]:
    """The declared level weights of *column_plan* at each level *table* is keyed by, or ``None``."""
    statistics = column_plan.statistics
    if (
        column_plan.family is not Family.CATEGORICAL
        or is_binned(column_plan)
        or statistics.levels is None
        or statistics.level_weights_given is not None
    ):
        return None
    if any(level not in statistics.levels for level in table):
        return None
    return {level: Fraction(statistics.levels[level]) for level in sorted(table)}


def _mix(
    weights: Mapping[str, Fraction], table: Mapping[str, Mapping[str, Any]]
) -> Optional[Dict[str, Fraction]]:
    """``sum over c of w_c * P(D | C = c)``, normalised, or ``None`` when no weight or no row is above zero."""
    mixed: Dict[str, Fraction] = {}
    for level in sorted(weights):
        row = table[level]
        total = sum((Fraction(weight) for weight in row.values()), Fraction(0))
        if total <= 0:
            if weights[level] > 0:
                return None
            continue
        for drawn in sorted(row):
            mixed[drawn] = (
                mixed.get(drawn, Fraction(0)) + weights[level] * Fraction(row[drawn]) / total
            )
    whole = sum(mixed.values(), Fraction(0))
    if whole <= 0:
        return None
    return {drawn: share / whole for drawn, share in sorted(mixed.items())}


def fallback_notes(plan: GeneratorPlan) -> Tuple[str, ...]:
    """One sentence for each column of *plan*'s emit drawn from its own distribution where its parent holds no level.

    The sentence names the column, its parent in the version, what sets the parent's unnamed
    values and which distribution is used. Advice only: nothing here changes how a value is drawn,
    and the plan document and its digests carry the columns (``fallbackGivens``) and their
    marginals (``fallbackMarginals``) rather than the sentence.

    Only the plan stage prints it, and only for a plan made with the draw after the projection:
    a plan recorded without ``projectedGivens`` holds no fallback (:func:`_draw_after`), so it has
    no sentence, and a replay prints none.
    """
    projection = plan.projection
    if projection is None or not projection.fallback:
        return ()
    expose_id = plan.expose.expose_id
    sets = projected_cells(projection.kind, projection.entry, projection.history, plan)
    kinds = projection.kind == PERIODS_KEY
    partly = (
        drawn_in_some_kind(projection.entry, _names_of(projection.history))
        if kinds
        else frozenset()
    )
    notes = []
    for column_plan, parent in _given_over_projected(sets, plan, partly):
        if parent not in projection.fallback:
            continue
        name = column_plan.column.name
        reason = (
            _held_reason(projection.entry, projection.history, plan, parent)
            if kinds
            else _unheld_reason(projection.history, plan, parent)
        )
        shares = implied_marginal(column_plan, parent, projection.history, plan)
        if shares is None:
            drawn = f"{name} is drawn from {name}'s support, evenly"
        elif shares[1] == "the emit's":
            drawn = f"{name} is drawn from the marginal {parent}'s level weights and {name}'s table imply"
        else:
            drawn = (
                f"{name} is drawn from the marginal the history's level weights for {parent} and "
                f"{name}'s table imply"
            )
        notes.append(
            f"note: {expose_id}.{name} is drawn given {parent}; where {parent} holds a value no "
            f"level names ({reason}), {drawn}"
        )
    return tuple(notes)


def _unheld_givens(key: str, entry: Any, sets: Mapping[str, str], plan: GeneratorPlan) -> None:
    """Refuse (``FLX-3403``), for a plan recorded before the draw after the projection, what it refuses.

    Such a plan drew a column given a column of the version from the level the column's own draw
    made, which is what it replays. A column drawn given any other cell the entry sets is refused
    as a new plan refuses it.
    """
    own, _ = _period_cells(entry) if key == PERIODS_KEY else _event_cells(entry)
    for column_plan, parent in _given_over_projected(sets, plan):
        if parent in own:
            raise _refuse(
                f"{key} entry ({plan.expose.expose_id}): column {column_plan.column.name!r} is "
                f"drawn given {parent!r}, which the entry sets as {sets[parent]}; only a column of "
                "the version can be drawn given"
            )


def _unheld_reason(history: GeneratorPlan, plan: GeneratorPlan, name: str) -> Optional[str]:
    """Why the history's column *name* may hold a value with no level of the emit's, or ``None``.

    The history fills it with a value none of the emit's levels names when it declares a
    ``nullFraction``, when a rule, a relationship or the history's ``end`` sets it, and when it is
    drawn from levels (or bins) the emit's column does not hold.
    """
    from flux_engine.generator.relations import history_pick_of

    source = history.column_plan(name)
    statistics = source.statistics
    if statistics.null_fraction is not None:
        return "the history may leave it NULL: it declares a nullFraction"
    setter = _rule_setters(history.rules).get(name)
    if setter is not None:
        return f"{setter} of the history sets it"
    if history.relations is not None and history.relations.driver(name) is not None:
        return "a relationship of the history sets it"
    target = plan.column_plan(name)
    if is_binned(target):
        if source.column.logical_type.kind is not target.column.logical_type.kind:
            return f"the history's {name!r} is not of the type the emit's bins are"
        return None
    if source.family is not Family.CATEGORICAL:
        return "the history does not draw it from levels"
    index = level_index(target)
    for value, level in level_index(source).items():
        if value not in index:
            return f"the history draws {level!r} in it"
    pick = history_pick_of(history)
    end = None if pick is None else pick.entry.end
    if end is not None and end.column == name and end.value not in (None, *index.values()):
        return f"the history's end writes {end.value!r} in it"
    return None


def _held_reason(
    entry: Any, history: GeneratorPlan, plan: GeneratorPlan, name: str
) -> Optional[str]:
    """Why the column *name* a periods entry sets may hold a value no level of the emit's names.

    ``None`` for none. A kind's override that is no level of the emit's column (ADR 0027, the
    amendment of 2026-11-26); then, on the rows of the kinds that override none, what the version
    may hold (:func:`_unheld_reason`) for a column of the version. A column of the emit's own holds
    its own draw on those rows, and the level that draw makes.
    """
    target = plan.column_plan(name)
    overriding = [
        (index, text) for index, column, text in _overrides_of(PERIODS_KEY, entry) if column == name
    ]
    for index, text in overriding:
        if _override_level(target, text) is None:
            return f"kinds[{index}] overrides it with {text!r}"
    every = bool(overriding) and len(overriding) == len(entry.kinds)
    if every or not _has_column(history, name):
        return None
    return _unheld_reason(history, plan, name)


def _override_level(column_plan: ColumnPlan, text: str) -> Optional[str]:
    """The level of the emit's column a kind's override *text* holds, or ``None`` for none.

    The value the row holds (:func:`~flux_engine.generator.periods.override_value`), read as
    :func:`~flux_engine.generator.rows.held_levels` reads it: the level that renders to it, or the
    bin that holds it.
    """
    value = _periods.override_value(text, column_plan.column)
    if is_binned(column_plan):
        return bin_class(column_plan, value)
    return level_index(column_plan).get((type(value), value))


def _overrides_of(key: str, entry: Any) -> Tuple[Tuple[int, str, str], ...]:
    """Each override the kinds of a periods entry declare: the kind's index, the column, the value.

    None for any other entry.
    """
    if key != PERIODS_KEY:
        return ()
    return tuple(
        (index, name, text)
        for index, kind in enumerate(entry.kinds)
        for name, text in kind.overrides
    )


def _names_of(plan: GeneratorPlan) -> FrozenSet[str]:
    return frozenset(column_plan.column.name for column_plan in plan.columns)


def drawn_in_some_kind(entry: Any, version: Container[str]) -> FrozenSet[str]:
    """The columns some kinds of a periods entry override that the other kinds' rows draw.

    *version* is the names of the history's columns.

    A column of the version holds the version's value on those rows, and the period column the
    period's day (no kind overrides it), so neither is one.
    """
    counts: Dict[str, int] = {}
    for _, name, _ in _overrides_of(PERIODS_KEY, entry):
        counts[name] = counts.get(name, 0) + 1
    return frozenset(
        name for name, count in counts.items() if count < len(entry.kinds) and name not in version
    )


def _has_column(plan: GeneratorPlan, name: str) -> bool:
    """Whether *plan*'s emit has a column called *name*."""
    return name in _names_of(plan)


def _refuse_reads_through_projected_keys(
    key: str, sets: Mapping[str, str], plan: GeneratorPlan
) -> None:
    """Refuse (``FLX-3403``) a rule that reads through a relationship whose key the projection sets.

    A path through a relationship (a derive's ``relationship.column``, a copy, an as-of path) and a
    conditional link are read from the row's drawn pick of that relationship. When the entry sets
    the relationship's foreign-key columns the cell holds the version's value, not the pick, so
    the rule would read another row's value.
    """
    rules = plan.rules
    if rules is None:
        return
    links = rules.model.exposes[rules.expose_id].links
    reached: Dict[str, str] = {}
    for rule in rules.rules:
        for path in rule.paths:
            reached.setdefault(path[0], f"the rule {rule.id!r}")
    for step in rules.links:
        reached.setdefault(step.relationship, "a conditional link")
    for relationship, reader in reached.items():
        link = links.get(relationship)
        if link is None:
            continue
        for column in link.from_columns:
            if column in sets:
                raise _refuse(
                    f"{key} entry ({plan.expose.expose_id}): {reader} reads through the "
                    f"relationship {relationship!r}, and the entry sets its foreign-key column "
                    f"{column!r} as {sets[column]}, so the rule would read the row the relationship "
                    "drew, not the row the cell names; read the column on the row itself, or leave "
                    "the foreign key to the relationship"
                )


def refuse_links_over_projected_keys(
    plans: Mapping[str, GeneratorPlan],
    keys: ContractKeys,
    projected: Mapping[str, FrozenSet[str]],
    replaced: Mapping[str, FrozenSet[str]],
) -> None:
    """Refuse (``FLX-3403``) what reads through a projected emit's link whose key the projection sets.

    *plans* are one contract's, *projected* is the columns each projected emit's entry sets, and
    *replaced* those it sets on every row, whose own draw no row keeps. What
    :func:`_refuse_reads_through_projected_keys` refuses of the emit's own rules holds for a rule of
    another emit whose path crosses the link, for a column the emit draws ``given`` a column of
    the linked row, and for a foreign key the emit copies from it: the link reads the row the relationship drew, not the one the cell names. The
    key names an entity and not one of its versions, so no reading of the cell would say which row
    is meant.
    """
    for expose_id in sorted(plans):
        plan = plans[expose_id]
        own = projected.get(expose_id, frozenset())
        for name, relationship, what in _own_link_reads(plan):
            key = _projected_key(expose_id, relationship, keys, own)
            if key is not None and nfc(name) not in replaced.get(expose_id, frozenset()):
                raise _refuse(
                    f"column {name!r} of {expose_id!r} is {what}, and "
                    f"{_projected_link(expose_id, relationship, key)}. {_projected_advice(expose_id)}"
                )
        for rule in () if plan.rules is None else plan.rules.rules:
            for path in rule.paths:
                _refuse_projected_hop(expose_id, rule, path, keys, projected)


def _own_link_reads(plan: GeneratorPlan) -> Iterable[Tuple[str, str, str]]:
    """Each column of *plan* that reads a linked row with no rule of its own: its name, the relationship, and how."""
    for item in plan.columns:
        given = item.statistics.given_link
        if given is not None:
            yield item.column.name, given[0], f"drawn given {'.'.join(given)}"
    for copy in () if plan.rules is None else plan.rules.pick_copies:
        yield copy.column, copy.through, f"copied through the relationship {copy.through!r}"


def _projected_advice(expose_id: str) -> str:
    return (
        f"Read a column {expose_id!r} takes from its history, which holds the version's value; where "
        f"the history has no such column, set one there by a rule, and give {expose_id!r} a column of "
        "the same name"
    )


def _projected_key(
    expose_id: str, relationship: str, keys: ContractKeys, projected: FrozenSet[str]
) -> Optional[str]:
    """The first of *relationship*'s columns on *expose_id* that is among *projected*, or ``None``."""
    links = {link.name: link for link in keys.expose(expose_id).relationships}
    link = links.get(relationship)
    columns = () if link is None else link.from_columns
    return next((column for column in columns if nfc(column) in projected), None)


def _projected_link(expose_id: str, relationship: str, column: str) -> str:
    return (
        f"the projection of {expose_id!r} sets {column!r}, the key of its relationship "
        f"{relationship!r}: the read would reach the row the relationship drew, not the row the "
        "cell names"
    )


def _refuse_projected_hop(
    expose_id: str,
    rule: Any,
    path: Sequence[str],
    keys: ContractKeys,
    projected: Mapping[str, FrozenSet[str]],
) -> None:
    source = expose_id
    for hop, name in enumerate(path):
        link = next((item for item in keys.expose(source).relationships if item.name == name), None)
        if link is None:
            return
        # The emit's own rules are refused with the projection (ADR 0027), so a path starts free.
        held = projected.get(source, frozenset()) if hop else frozenset()
        column = _projected_key(source, name, keys, held)
        if column is not None:
            raise _refuse(
                f"the rule {rule.id!r} of {expose_id!r} reads through {'.'.join(path)}, and "
                f"{_projected_link(source, name, column)}. {_projected_advice(source)}"
            )
        source = link.target


def refuse_rows(label: str, rows: int) -> None:
    """Refuse (``FLX-3405``, as a declared count is) a derived count above ``MOST_ROWS``."""
    if rows > MOST_ROWS:
        raise FluxError(
            FLX_3405, f"{label} derives {rows} rows; a run holds at most {MOST_ROWS} rows"
        )


def _count(key: str, chain: Any, projection: ProjectionPlan, plan: GeneratorPlan) -> int:
    rows = KINDS[key].count(chain, projection)
    refuse_rows(f"{key} ({plan.expose.expose_id})", rows)
    return rows


def derived_rows(
    found: Tuple[str, str, Any],
    history: GeneratorPlan,
    plan: GeneratorPlan,
    root: SeedTreeRoot,
    bounds: RunBounds = RunBounds(),
) -> int:
    """The number of rows *plan*'s emit takes from *history*, worked out from the plan alone.

    *found* is the entry's key, its ``of`` and its options (:func:`projection_of`); *bounds* is
    what the run holds a projection to (:class:`RunBounds`).
    """
    projection = replace(_projection(found, history, plan, bounds), root=root)
    return _count(found[0], chain_of(history, root), projection, plan)


def project_plan(
    plan: GeneratorPlan,
    found: Tuple[str, str, Any],
    history: GeneratorPlan,
    root: SeedTreeRoot,
    bounds: RunBounds = RunBounds(),
) -> GeneratorPlan:
    """*plan* as a projected emit's: its ``rows`` the derived count, and the projection attached.

    *found* and *bounds* are :func:`derived_rows`'; the bounds stay on the projection, so the rows'
    pass reads them too.
    """
    projection = _projection(found, history, plan, bounds)
    count = _count(found[0], chain_of(history, root), replace(projection, root=root), plan)
    return replace(plan, rows=count, projection=projection)


# -- the rows -----------------------------------------------------------------------------------


def sources_of(plan: GeneratorPlan, root: SeedTreeRoot) -> Any:
    """The history row each row of the projected *plan* is read from, worked out once per process."""
    from flux_engine.generator.relations import run_set_key

    projection = plan.projection
    assert projection is not None  # the caller routes a projected plan only
    held = (
        root.digest,
        root.seed_tree_version,
        plan.digest().value,
        run_set_key(plan),
    )

    def build() -> Any:
        return KINDS[projection.kind].sources(
            chain_of(projection.history, root), replace(projection, root=root)
        )

    from flux_engine.generator import handover  # loaded on the first table, not at start-up

    return handover.table("projection sources", _SOURCES, _SOURCES_KEPT, held, build)


def clear_sources() -> None:
    """Drop the sources, the whole emits, the event layouts and the version views this process keeps."""
    _SOURCES.clear()
    _WHOLE.clear()
    _events.clear_layouts()
    _periods.clear_layouts()
    clear_views()


def projection_rows(
    plan: GeneratorPlan, start: int, stop: int, root: Optional[SeedTreeRoot]
) -> Tuple[Tuple[Any, ...], ...]:
    """Rows *start* to *stop* - 1 of the projected *plan*, each its source row's columns.

    The history's rows come as its own pass writes them, over the range its sources span, so a
    column holds its final value with the rules applied. An events or a periods emit builds its
    rows from its own cells and the history's, and its own rules then run over them, so a rule
    reads the cells the projection set (ADR 0027, the amendment of 2026-11-24).
    """
    projection = plan.projection
    assert projection is not None  # the caller routes a projected plan only
    if root is None:
        raise _refuse(
            f"projection of {projection.of!r}: a projected emit is generated over the run root"
        )
    if start == stop:
        return ()
    made = KINDS[projection.kind].rows
    if made is not None:
        own = replace(plan, projection=None)
        if own.rules is not None and own.rules.windowed:
            return _whole(plan, own, made, root)[start:stop]
        return with_rules(
            own, made(plan, sources_of(plan, root), start, stop, root), start, root=root
        )
    sources = sources_of(plan, root)[start:stop]
    low, high = int(sources[0]), int(sources[-1]) + 1
    rows = generate_row_slice(projection.history, low, high, root=root)
    position = {
        column.column.name: index for index, column in enumerate(projection.history.columns)
    }
    taken = [position[column.column.name] for column in plan.columns]
    return tuple(
        tuple(rows[int(source) - low][index] for index in taken) for source in sources.tolist()
    )


def _whole(
    plan: GeneratorPlan,
    own: GeneratorPlan,
    made: Callable[[GeneratorPlan, Any, int, int, SeedTreeRoot], Tuple[Tuple[Any, ...], ...]],
    root: SeedTreeRoot,
) -> Tuple[Tuple[Any, ...], ...]:
    """Every row of a projected emit whose rules hold a window over siblings, kept per process.

    The window reads rows of every slice, so the emit is made whole and its rules applied over
    all of it, as :func:`~flux_engine.generator.rows.generate_row_slice` makes any such emit.
    """
    from flux_engine.generator.relations import run_set_key

    held = (root.digest, root.seed_tree_version, plan.digest().value, run_set_key(plan))

    def build() -> Tuple[Tuple[Any, ...], ...]:
        sources = sources_of(plan, root)
        return with_rules(own, made(plan, sources, 0, plan.rows, root), 0, root=root)

    found = _WHOLE.get(held)
    if found is not None:
        # Every slice asks for the whole emit: it is checked once for the objects its build reads.
        memo_check.check_hit(
            "whole projected emits", found, build, once_for=(plan, own, made, root)
        )
        return found
    if len(_WHOLE) >= _WHOLE_KEPT:
        _WHOLE.clear()
    _WHOLE[held] = found = build()
    return found
