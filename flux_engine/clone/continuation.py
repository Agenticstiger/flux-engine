# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""One entity of a history, continued past its horizon (KERNEL-SPEC-2 section 8.8, ADR 0043 section 2).

Genesis is section 8.4's run, every version at or before ``G``, the instant of the history's
``until`` in the chain's unit (a whole day for a DATE chain, a millisecond for a TIMESTAMP chain).
Every entity that has not ended holds an open last version at ``G``, :class:`EntityAtHorizon`,
which :func:`horizon_state` reads from genesis and draws nothing for. :func:`continue_entity` then
takes it forward, one :class:`Step` at a time, in time order:

* the version open at ``G`` lasts as its dwell says given its age (:meth:`Continuation.remaining_life`);
* each later version starts where the last one changed, takes a reason, moves the tracked column
  the reason names and draws its own length;
* an optional hazard per year can end the entity first, and an end at the instant of a change wins.

**Nothing here reads a tick, a window or ``spec.timeBounds.end``.** Each draw is one ``uniform53``
at a position of one version's ``continue`` path (:data:`~flux_engine.generator.paths.CONTINUE_PATH_SHAPE`),
so the steps are the same however the time after ``G`` is cut: :class:`StepCursor` hands them
out up to any time and keeps its place. The functions are pure; no stream is kept and nothing is
saved between calls but an :class:`EntityCursor`, which :func:`advance` takes and gives back.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from decimal import Decimal, InvalidOperation
from fractions import Fraction
from functools import lru_cache
from typing import Any, Dict, Iterator, List, Mapping, Optional, Sequence, Tuple

from flux_engine.clone.block import YEAR_DAYS, ContinuedHistory, Hazard
from flux_engine.clone.refusals import refuse
from flux_engine.core import kernel2
from flux_engine.core.kernel2 import exponential_units
from flux_engine.core.seedtree import SeedTreeRoot, key_label, path_key
from flux_engine.generator.dwell import (
    Dwell,
    DwellFamily,
    ExponentialDwell,
    HistogramDwell,
    _rate_of,
    draw_dwell,
    draw_dwell_within,
    dwell_span,
)
from flux_engine.generator.history import (
    _DAY_MS,
    HistoryPlan,
    LevelTable,
    TrackedSpec,
    _exact_weights,
    _StartTable,
    _table_over,
    _weight,
    entity_chain,
    entity_states,
    length_table,
    level_table,
    unit_of,
)
from flux_engine.generator.paths import CONTINUE_PATH_SHAPE, continue_path
from flux_engine.seam.contract import LogicalKind
from flux_engine.seam.dates import (
    Duration,
    DwellDeclaration,
    DwellFamilyDeclaration,
    ExponentialDeclaration,
)
from flux_engine.seam.dates import Histogram as DwellHistogram
from flux_engine.seam.history import Histogram as LengthHistogram
from flux_engine.seam.history import HistoryEntry

__all__ = [
    "CHANGE",
    "END_CLOSE",
    "END_FINAL",
    "POSITION_END",
    "POSITION_LENGTH",
    "POSITION_LIFE",
    "POSITION_REASON",
    "POSITION_VALUE",
    "UNTRACKED",
    "Continuation",
    "ContinuationStats",
    "EntityAtHorizon",
    "EntityCursor",
    "Step",
    "StepCursor",
    "advance",
    "continuation_for",
    "continue_entity",
    "horizon_state",
    "horizon_states",
    "start_cursor",
]

#: The positions of a history's ``continue`` path (KERNEL-SPEC-2 section 8.8): the whole length of
#: the version open at ``G``; the length of each later version; the reason of the change into it;
#: its end draw; and, from 256, the next level of tracked column ``c`` at ``256 + c``.
POSITION_LIFE = 0
POSITION_LENGTH = 1
POSITION_REASON = 2
POSITION_END = 3
POSITION_VALUE = 256

#: What a step is: an ordinary change that moves a tracked column, one that moves none, a
#: ``closeLast`` end and a ``finalVersion`` end.
CHANGE = "change"
UNTRACKED = "untracked"
END_CLOSE = "end_close"
END_FINAL = "end_final"

#: The largest length a draw is cut to: the least a version's whole length can be capped at.
_TOP = 1 << 62


@dataclass(frozen=True)
class EntityAtHorizon:
    """One entity's state at ``G``, from genesis: its open last version, its start and its levels.

    ``levels`` holds each tracked column's level on that version, in the entry's tracked order.
    """

    entity: int
    version: int
    start: int
    levels: Tuple[str, ...]


@dataclass(frozen=True)
class Step:
    """One thing an entity does after ``G``, at ``start``, in the chain's unit.

    ``kind`` is :data:`CHANGE` or :data:`UNTRACKED` (a change into version ``version``, whose
    ``levels`` are the new version's), :data:`END_CLOSE` (the entity's last version ``version``
    closes at ``start``, and ``levels`` are its own) or :data:`END_FINAL` (version ``version``, the
    final one, starts at ``start`` and carries ``levels``, with the end column's value set after).
    ``reason`` is the place in ``tracked`` of the column a :data:`CHANGE` moves, and ``None``
    for every other kind. ``set_values`` is, for :data:`END_FINAL`, the ``(column, value)`` the
    end entry sets on the final version, whether the column is tracked or not; empty otherwise.
    """

    entity: int
    version: int
    start: int
    levels: Tuple[str, ...]
    reason: Optional[int]
    kind: str
    set_values: Tuple[Tuple[str, str], ...] = ()


@dataclass
class ContinuationStats:
    """What a continuation counted, for ``plan`` and ``verify`` to report.

    ``past_last_edge`` is how many versions open at ``G`` were older than every bin of their
    dwell reaches, so their remaining life was drawn as an uncut dwell added to their age.
    """

    past_last_edge: int = 0


# -- the dwell a declaration or the history's own length gives ---------------------------------


def _dwell(declared: DwellDeclaration) -> Dwell:
    """The generator's dwell for a declared histogram or exponential (ADR 0025 section 3)."""
    if isinstance(declared, DwellHistogram):
        return HistogramDwell(declared)
    return ExponentialDwell(
        mean=Fraction(declared.mean),
        open=Fraction(declared.open) if declared.open is not None else Fraction(0),
    )


def _family(declared: Duration) -> DwellFamily:
    """The dwell family of a declared duration: one dwell for every version, or one by level."""
    if isinstance(declared, (DwellHistogram, ExponentialDeclaration)):
        return DwellFamily(given=None, states=(), otherwise=_dwell(declared))
    assert isinstance(declared, DwellFamilyDeclaration)
    return DwellFamily(
        given=declared.given,
        states=tuple((text, _dwell(dwell)) for text, dwell in declared.states),
        otherwise=None if declared.otherwise is None else _dwell(declared.otherwise),
    )


@lru_cache(maxsize=4096)
def _length_over(
    histogram: LengthHistogram, kind: LogicalKind, emit: str, first: int
) -> Optional[_StartTable]:
    """``length`` as a table over whole units in ``[first, 2**62]``: the part of it a version older than ``first - 1`` can still have.

    ``None`` when no bin of weight above zero meets the interval, which is a version older than
    every bin reaches. The edges are whole days, read at the chain's unit, as :func:`length_table`
    reads them.
    """
    scale = _DAY_MS if kind is LogicalKind.TIMESTAMP else 1
    where = f"history ({emit}).length"
    try:
        edges = [int(Decimal(text)) * scale for text in histogram.edges]
    except (InvalidOperation, ValueError):
        raise refuse(emit, "length", "the bin edges are whole days") from None
    return _table_over(histogram, edges, first, _TOP, where)


# -- the setup ----------------------------------------------------------------------------------


@dataclass(frozen=True, eq=False)
class Continuation:
    """Everything one history's continuation reads, worked out once: :func:`continuation_for` builds it.

    It holds the history's entry, the run's root and the continuation rule, and answers each of
    the draws of section 8.8 by one ``uniform53`` at a position of a version's ``continue`` path.
    """

    root: SeedTreeRoot
    sim_id: str
    expose_id: str
    entry: HistoryEntry
    kind: LogicalKind
    specs: Tuple[TrackedSpec, ...]
    rule: Optional[ContinuedHistory]
    #: ``G``: the history's ``until`` as an instant in the chain's unit.
    horizon: int
    #: One day in the chain's unit.
    day: int
    key: kernel2.Key
    family: Optional[DwellFamily]
    family_place: Optional[int]
    classes: Optional[LevelTable]
    class_places: Tuple[int, ...]
    hazard: Optional[Hazard]
    hazard_place: Optional[int]
    day_before: bool

    # -- draws --

    def draw(self, entity: int, version: int, position: int) -> int:
        """The ``uniform53`` at *position* of ``(entity, version)``'s ``continue`` path, at attempt 0."""
        return kernel2.philox_block((entity, version, position, 0), self.key)[0] >> 11

    # -- the dwell --

    def _dwell_at(self, levels: Sequence[str]) -> Optional[Dwell]:
        """The dwell of a version at *levels*, or ``None`` for the history's own ``length``."""
        if self.family is None:
            return None
        level = None if self.family_place is None else levels[self.family_place]
        return self.family.dwell_for(level)

    def remaining_life(
        self,
        entity: int,
        version: int,
        levels: Sequence[str],
        age: int,
        stats: Optional[ContinuationStats] = None,
    ) -> Optional[int]:
        """How long the version open at ``G`` goes on: ``R = L - A``, at least 1; ``None`` when it never changes.

        *age* is ``A = G - s0``, at least one unit; one ``uniform53`` at position 0 of
        ``(entity, version)`` picks the whole length ``L``. Under the history's ``length`` it is
        the value the draw picks in the part of ``length`` inside ``[A + 1, 2**62]``, and past the
        last edge, where no bin meets that part, ``A + d`` for ``d`` the draw in the whole of
        ``length``. A histogram dwell is cut to the same interval as ADR 0024 cuts an offset when a
        finite bin meets it; otherwise (past its last bin, whatever its ``open`` weight) it takes
        ``A + max(1, d)`` with ``d`` the uncut draw, its ``open`` weight included, so the ``open``
        share holds as declared. An exponential dwell has no memory and takes ``A + max(1, d)``. A
        draw of no end (an ``open`` share or weight) is ``None``.
        """
        u = self.draw(entity, version, POSITION_LIFE)
        dwell = self._dwell_at(levels)
        if dwell is None:
            table = _length_over(self.entry.length, self.kind, self.entry.emit, age + 1)
            if table is not None:
                return table.value(u) - age
            _count(stats)
            return length_table(self.entry, self.kind).value(u)
        if isinstance(dwell, ExponentialDwell):
            drawn = draw_dwell(dwell, u, self.day)
            return None if drawn is None else max(1, drawn)
        if _meets(dwell, self.day, age + 1):
            fits, units = draw_dwell_within(dwell, u, self.day, age + 1, _TOP)
            assert fits
            return None if units is None else units - age
        _count(stats)
        uncut = draw_dwell(dwell, u, self.day)
        return None if uncut is None else max(1, uncut)

    def length_of(self, entity: int, version: int, levels: Sequence[str]) -> Optional[int]:
        """The length of a version after ``G`` at *levels*, in whole units of at least 1; ``None`` for no change."""
        u = self.draw(entity, version, POSITION_LENGTH)
        dwell = self._dwell_at(levels)
        if dwell is None:
            return length_table(self.entry, self.kind).value(u)
        drawn = draw_dwell(dwell, u, self.day)
        return None if drawn is None else max(1, drawn)

    # -- a change --

    def change(
        self, entity: int, version: int, levels: Tuple[str, ...]
    ) -> Tuple[Optional[int], Tuple[str, ...]]:
        """The change into *version*: the tracked place it moves (``None`` if none) and the new levels.

        With two or more reason classes one draw at position 2 picks the class; with one it is the
        reason and nothing is drawn. A tracked class ``c`` moves its column by one draw at
        ``256 + c`` over the row of ``transitions`` of its level, and the others carry.
        """
        if self.classes is None:
            place = self.class_places[0]
        else:
            place = self.class_places[
                int(self.classes.pick(self.draw(entity, version, POSITION_REASON)))
            ]
        if place >= len(self.specs):
            return None, levels
        moved = self.specs[place].move(
            levels[place], self.draw(entity, version, POSITION_VALUE + place)
        )
        return place, (*levels[:place], moved, *levels[place + 1 :])

    # -- an end --

    def end_instant(
        self, entity: int, version: int, levels: Sequence[str], origin: int
    ) -> Optional[int]:
        """The instant the entity ends during *version*, or ``None``.

        *origin* is ``G`` for the version open at ``G`` and the version's start otherwise. The
        rate is the hazard of the version's level per 365.2425 days, in the chain's unit and
        rounded to binary64 once, within section 5.4's bounds; the draw is at position 3 and the
        end falls ``max(1, x)`` units after *origin*. A hazard of zero draws nothing.
        """
        if self.hazard is None:
            return None
        level = None if self.hazard_place is None else levels[self.hazard_place]
        hazard = self.hazard.for_level(level)
        if hazard == 0:
            return None
        rate = _rate_of(YEAR_DAYS / hazard, self.day)
        return origin + max(1, exponential_units(self.draw(entity, version, POSITION_END), rate, 0))

    def final_set(self) -> Tuple[Tuple[str, str], ...]:
        """The ``(column, value)`` a ``finalVersion`` end sets, or none when the entry names no column and value."""
        end = self.entry.end
        if end is None or end.column is None or end.value is None:
            return ()
        return ((end.column, end.value),)

    def final_levels(self, levels: Tuple[str, ...]) -> Tuple[str, ...]:
        """The levels of a ``finalVersion`` entity's final version: every one carried, the end column set after."""
        end = self.entry.end
        if end is None or end.column is None or end.value is None:
            return levels
        for place, tracked in enumerate(self.entry.tracked):
            if tracked.column == end.column:
                return (*levels[:place], end.value, *levels[place + 1 :])
        return levels


def _meets(dwell: Dwell, unit: int, low: int) -> bool:
    """Whether a finite bin of the histogram *dwell* meets ``[low, 2**62]``: its ``open`` weight alone does not."""
    span = dwell_span(dwell, unit)
    return span is not None and span[1] is not None and span[1] >= low


def _count(stats: Optional[ContinuationStats]) -> None:
    if stats is not None:
        stats.past_last_edge += 1


def _places(entry: HistoryEntry) -> Dict[str, int]:
    return {tracked.column: place for place, tracked in enumerate(entry.tracked)}


def _reason_classes(entry: HistoryEntry) -> Tuple[Optional[LevelTable], Tuple[int, ...]]:
    """The reason classes of an ordinary change and the table that picks one, as ``_reason_plan`` builds them.

    The tracked columns' ``reasons`` weights times ``1 - s`` and, when ``untracked`` is ``s``, one
    class at place ``len(tracked)`` with weight ``s``, keyed by their places written in decimal
    with leading zeros to one width. ``(None, (place,))`` when there is one class.
    """
    share = None if entry.untracked is None else _weight(entry.untracked, "untracked")
    if len(entry.tracked) < 2 and share is None:
        return None, (0,)
    reasons = entry.reasons
    if reasons is None and len(entry.tracked) > 1:
        raise refuse(entry.emit, "reasons", "the tracked columns' shares are required")
    places = _places(entry)
    if reasons is None:
        columns: Tuple[int, ...] = (0,)
        weights = [Fraction(1)]
    else:
        try:
            columns = tuple(places[name] for name in reasons.values)
        except KeyError as unknown:
            raise refuse(entry.emit, "reasons", f"names {unknown}, which is not tracked") from None
        weights = _exact_weights(reasons.weights, f"history ({entry.emit}).reasons.levelWeights")
    if share is not None:
        weights = [weight * (1 - share) for weight in weights] + [share]
        columns = (*columns, len(entry.tracked))
    if len(columns) == 1:
        # One class is the reason of every change, and nothing is drawn for it.
        return None, columns
    width = len(str(len(weights) - 1))
    keyed = [(str(place).zfill(width), weight) for place, weight in enumerate(weights)]
    return level_table(keyed, f"continuation ({entry.emit}).reasons"), columns


def _check_rates(hazard: Optional[Hazard], family: Optional[DwellFamily], day: int) -> None:
    """Refuse (``FLX-5021``) a rate section 5.4's binary64 draw cannot hold, before any draw.

    Each hazard and each exponential dwell mean is checked once, in the chain's unit, with both of section 5.4's bounds, as
    :meth:`Continuation.end_instant` and :func:`~flux_engine.generator.dwell.draw_dwell` will read
    it, so a rate too large or too small is refused when the continuation is built and not at the
    first entity that draws it.
    """
    if hazard is not None:
        texts = [hazard.per_year, hazard.otherwise, *(text for _, text in hazard.states)]
        for text in texts:
            if text is not None and Fraction(text) > 0:
                exponential_units(0, _rate_of(YEAR_DAYS / Fraction(text), day), 0)
    if family is not None:
        members = [dwell for _, dwell in family.states]
        if family.otherwise is not None:
            members.append(family.otherwise)
        for dwell in members:
            if isinstance(dwell, ExponentialDwell):
                # Both bounds of section 5.4: the rate's own and the one for scale 0.
                exponential_units(0, _rate_of(dwell.mean, day), 0)


def continuation_for(
    root: SeedTreeRoot,
    sim_id: str,
    expose_id: str,
    entry: HistoryEntry,
    *,
    kind: LogicalKind,
    specs: Sequence[TrackedSpec],
    rule: Optional[ContinuedHistory] = None,
) -> Continuation:
    """The continuation of *entry*'s emit under *rule* (the block's entry for it, or ``None`` for none).

    *specs* are the entry's tracked columns' draws in tracked order (:func:`~flux_engine.generator.history.tracked_spec`).
    Refused (``FLX-3403``): a hazard on a history with no ``end`` entry, a ``dayBefore`` chain
    that is not a DATE chain, and a dwell family or a hazard whose ``given`` is not a tracked
    column; a hazard or an exponential dwell mean whose rate is outside section 5.4's bounds is
    ``FLX-5021``, checked here and not at the first entity that draws it.
    """
    if kind not in (LogicalKind.DATE, LogicalKind.TIMESTAMP):
        raise refuse(entry.emit, None, f"a validity chain is DATE or TIMESTAMP, not {kind.value}")
    if len(specs) != len(entry.tracked):
        raise refuse(entry.emit, "tracked", "one draw spec is needed for each tracked column")
    places = _places(entry)
    hazard = None if rule is None else rule.end
    if hazard is not None and entry.end is None:
        raise refuse(entry.emit, "end", "a hazard of ending needs the history's own end entry")
    day_before = entry.chain == "dayBefore"
    if day_before and kind is not LogicalKind.DATE:
        raise refuse(entry.emit, "chain", "dayBefore is for DATE columns")
    dwell = None if rule is None else rule.dwell
    family = None if dwell is None else _family(dwell)
    for given, where in (
        (None if family is None else family.given, "dwell.given"),
        (None if hazard is None else hazard.given, "end.given"),
    ):
        if given is not None and given not in places:
            raise refuse(
                entry.emit,
                where,
                f"{given!r} is not a tracked column of the history (tracked: {sorted(places)})",
            )
    _check_rates(hazard, family, _DAY_MS if kind is LogicalKind.TIMESTAMP else 1)
    classes, class_places = _reason_classes(entry)
    label, _ordinals = key_label(continue_path(sim_id, expose_id, 0, 0), CONTINUE_PATH_SHAPE)
    return Continuation(
        root=root,
        sim_id=sim_id,
        expose_id=expose_id,
        entry=entry,
        kind=kind,
        specs=tuple(specs),
        rule=rule,
        horizon=unit_of(entry.until, kind),
        day=_DAY_MS if kind is LogicalKind.TIMESTAMP else 1,
        key=path_key(root, label),
        family=family,
        family_place=(None if family is None or family.given is None else places.get(family.given)),
        classes=classes,
        class_places=class_places,
        hazard=hazard,
        hazard_place=(None if hazard is None or hazard.given is None else places.get(hazard.given)),
        day_before=day_before,
    )


# -- the state at G -----------------------------------------------------------------------------


def horizon_state(cont: Continuation, plan: HistoryPlan, entity: int) -> Optional[EntityAtHorizon]:
    """Entity *entity*'s state at ``G``, or ``None`` when it ended in genesis.

    Genesis's, with nothing new drawn: the open last version's ordinal and start from the chain
    (:func:`~flux_engine.generator.history.entity_chain`) and its tracked levels from
    :func:`~flux_engine.generator.history.entity_states`.
    """
    if plan.has_ended(entity):
        return None
    if plan.cut is not None:
        raise refuse(cont.entry.emit, "parent.lifetime", "a parent's lifetime cuts the chains")
    chain = entity_chain(
        cont.root, cont.sim_id, cont.expose_id, cont.entry, cont.kind, plan, entity
    )
    version = len(chain.starts) - 1
    start = chain.starts[version]
    if start >= cont.horizon:
        raise refuse(
            cont.entry.emit,
            "until",
            f"entity {entity} has its open version start at {start}, not before the horizon "
            f"{cont.horizon}",
        )
    levels: Tuple[str, ...] = ()
    if cont.specs:
        levels = entity_states(cont.root, cont.sim_id, cont.expose_id, cont.specs, plan, entity)[
            version
        ]
    return EntityAtHorizon(entity=entity, version=version, start=start, levels=levels)


def horizon_states(
    cont: Continuation, plan: HistoryPlan, entities: Optional[Sequence[int]] = None
) -> Iterator[EntityAtHorizon]:
    """Each entity's state at ``G`` in entity order, one at a time; an entity that ended in genesis is skipped.

    *entities* limits it to those entities, in the order given; by default every entity of *plan*.
    """
    for entity in range(plan.entities) if entities is None else entities:
        found = horizon_state(cont, plan, entity)
        if found is not None:
            yield found


# -- the steps ----------------------------------------------------------------------------------


@dataclass(frozen=True)
class EntityCursor:
    """Where one entity's steps stand: everything :func:`advance` reads to give the next, and nothing else.

    ``version`` and ``levels`` are the entity's current version and its tracked levels; ``origin``
    is the instant its next end draw counts from (``G`` for the version open at ``G``, the
    version's start otherwise); ``change_at`` is the instant the version changes, ``None`` when it
    never does; ``ended`` is true once the entity's end step has been handed out. A cursor is
    plain values, so a checkpoint can hold it as :meth:`as_document` and resume from
    :meth:`from_document` with the same steps as an uninterrupted run.
    """

    entity: int
    version: int
    levels: Tuple[str, ...]
    origin: int
    change_at: Optional[int]
    ended: bool = False

    def as_document(self) -> Dict[str, Any]:
        """The cursor as a JSON document: integers, a list of level texts, ``null`` and a boolean."""
        return {
            "entity": self.entity,
            "version": self.version,
            "levels": list(self.levels),
            "origin": self.origin,
            "changeAt": self.change_at,
            "ended": self.ended,
        }

    @classmethod
    def from_document(cls, document: Mapping[str, Any]) -> "EntityCursor":
        """The cursor :meth:`as_document` wrote; a field of the wrong type is a ``ValueError`` naming it."""
        levels = document_field(document, "levels", (list, tuple))
        if not all(isinstance(text, str) for text in levels):
            raise ValueError("cursor field 'levels' must hold only text")
        change_at = document_field(document, "changeAt", (int, type(None)))
        return cls(
            entity=document_field(document, "entity", int),
            version=document_field(document, "version", int),
            levels=tuple(levels),
            origin=document_field(document, "origin", int),
            change_at=change_at,
            ended=document_field(document, "ended", bool),
        )


def document_field(document: Mapping[str, Any], name: str, kinds: Any) -> Any:
    """Field *name* of a cursor document, which must be one of *kinds*; else a ``ValueError`` naming it.

    Nothing is coerced (``bool("false")`` is true), and a boolean is not an integer here: an
    ``int`` or ``bool`` kind matches that exact type only.
    """
    if not isinstance(document, Mapping):
        raise ValueError(f"a cursor document must be a mapping, not {type(document).__name__}")
    if name not in document:
        raise ValueError(f"cursor field {name!r} is missing")
    value = document[name]
    allowed = kinds if isinstance(kinds, tuple) else (kinds,)
    for kind in allowed:
        if kind is type(None):
            if value is None:
                return value
        elif kind in (int, bool):
            if type(value) is kind:
                return value
        elif isinstance(value, kind):
            return value
    names = " or ".join("null" if kind is type(None) else kind.__name__ for kind in allowed)
    raise ValueError(f"cursor field {name!r} must be {names}, not {type(value).__name__}")


def start_cursor(
    cont: Continuation, state: EntityAtHorizon, stats: Optional[ContinuationStats] = None
) -> EntityCursor:
    """The cursor of an entity at ``G``: its open version, whose life is drawn once, here.

    *stats* counts a version drawn past the last edge of its dwell.
    """
    life = cont.remaining_life(
        state.entity, state.version, state.levels, cont.horizon - state.start, stats
    )
    return EntityCursor(
        entity=state.entity,
        version=state.version,
        levels=state.levels,
        origin=cont.horizon,
        change_at=None if life is None else cont.horizon + life,
    )


def advance(cont: Continuation, cursor: EntityCursor) -> Tuple[Optional[Step], EntityCursor]:
    """The next step of the entity at *cursor* and the cursor after it; ``(None, cursor)`` when nothing more can happen.

    Pure: the step and the cursor are a function of *cont* and *cursor* alone, so the cursor can
    be saved after any step and resumed. An end at the instant of a change wins.
    """
    if cursor.ended:
        return None, cursor
    entity, version, levels = cursor.entity, cursor.version, cursor.levels
    ends = cont.end_instant(entity, version, levels, cursor.origin)
    if ends is not None and (cursor.change_at is None or ends <= cursor.change_at):
        if cont.entry.end is not None and cont.entry.end.mode == "closeLast":
            step = Step(entity, version, ends, levels, None, END_CLOSE)
        else:
            step = Step(
                entity,
                version + 1,
                ends,
                cont.final_levels(levels),
                None,
                END_FINAL,
                cont.final_set(),
            )
        return step, replace(cursor, ended=True)
    if cursor.change_at is None:
        return None, cursor
    version += 1
    place, levels = cont.change(entity, version, levels)
    step = Step(
        entity, version, cursor.change_at, levels, place, UNTRACKED if place is None else CHANGE
    )
    length = cont.length_of(entity, version, levels)
    return step, EntityCursor(
        entity=entity,
        version=version,
        levels=levels,
        origin=cursor.change_at,
        change_at=None if length is None else cursor.change_at + length,
    )


def continue_entity(
    cont: Continuation, state: EntityAtHorizon, stats: Optional[ContinuationStats] = None
) -> Iterator[Step]:
    """The steps of one entity after ``G``, in time order, drawn lazily: :func:`advance` from :func:`start_cursor`.

    Starts are strictly increasing. The iterator takes no time, tick or reach: the caller stops
    reading at a time (:class:`StepCursor`) or at the reach. It ends of its own accord only when
    nothing more can happen: the entity ended, or its version never changes (a dwell drew no end)
    and no hazard ends it. *stats* counts the versions drawn past the last edge of their dwell.
    """
    cursor = start_cursor(cont, state, stats)
    while True:
        step, cursor = advance(cont, cursor)
        if step is None:
            return
        yield step


class StepCursor:
    """A held place in one entity's steps: :meth:`through` hands out those at or before a time.

    The steps do not depend on how the time after ``G`` is cut, so any split of ``(G, T]`` into
    consecutive pieces gives the same steps as one read to ``T``.
    """

    def __init__(self, steps: Iterator[Step]) -> None:
        self._steps = steps
        self._held: Optional[Step] = None
        self._done = False

    def through(self, until: int) -> List[Step]:
        """Every step not yet handed out whose ``start`` is at or before *until*."""
        found: List[Step] = []
        while True:
            if self._held is None:
                if self._done:
                    break
                try:
                    self._held = next(self._steps)
                except StopIteration:
                    self._done = True
                    break
            if self._held.start > until:
                break
            found.append(self._held)
            self._held = None
        return found
