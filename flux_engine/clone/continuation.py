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

An entity that comes after ``G`` (:mod:`flux_engine.clone.arrivals`) has no state there: its cursor
is ``arriving`` until its first step, :data:`ARRIVE`, which opens version 0 and draws its length.

**Nothing here reads a tick, a window or ``spec.timeBounds.end``.** Each draw is one ``uniform53``
at a position of one version's ``continue`` path (:data:`~flux_engine.generator.paths.CONTINUE_PATH_SHAPE`),
so the steps are the same however the time after ``G`` is cut: :class:`StepCursor` hands them
out up to any time and keeps its place. The functions are pure; no stream is kept and nothing is
saved between calls but an :class:`EntityCursor`, which :func:`advance` takes and gives back.

**A tick** is one call that brings an entity's steps up to an instant (:meth:`StepCursor.through`,
:func:`~flux_engine.clone.events.advance_events`). One entity takes at most
:data:`MAX_STEPS_PER_TICK` steps in a call (``FLX-3406`` past it), and :func:`check_step_rate`
refuses a continuation whose dwells would take more in a tick of a given length, before any draw.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field, replace
from decimal import Decimal, InvalidOperation
from fractions import Fraction
from functools import lru_cache
from typing import Any, Dict, Iterator, List, Mapping, Optional, Sequence, Tuple

from flux_engine.clone.block import YEAR_DAYS, ContinuedHistory, Hazard
from flux_engine.clone.law import (
    DWELL,
    HAZARD,
    TRANSITIONS,
    Law,
    cumulative_hazard,
    time_changed,
)
from flux_engine.clone.refusals import clip, refuse, refuse_rate, refuse_steps
from flux_engine.core import kernel2
from flux_engine.core.errors import FluxError
from flux_engine.core.kernel2 import exponential_units
from flux_engine.core.seedtree import SeedTreeRoot, key_label, path_key
from flux_engine.generator.dates import duration_table
from flux_engine.generator.dwell import (
    UNIFORM53,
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
    "ARRIVE",
    "CHANGE",
    "END_CLOSE",
    "END_FINAL",
    "EXPECTED_STEPS_UNDER_ENTRY",
    "MAX_STEPS_PER_TICK",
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
    "check_step_rate",
    "continuation_for",
    "continue_entity",
    "horizon_state",
    "horizon_states",
    "leaves_no_room",
    "most_dwell_rate",
    "retime",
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
#: ``closeLast`` end, a ``finalVersion`` end, and the first version of an entity that comes after ``G``.
ARRIVE = "arrive"
CHANGE = "change"
UNTRACKED = "untracked"
END_CLOSE = "end_close"
END_FINAL = "end_final"

#: The most steps one entity takes in one call, a tick (KERNEL-SPEC-2 section 8.8): a call brings an
#: entity's steps or events up to an instant, and refuses (``FLX-3406``) past this many.
MAX_STEPS_PER_TICK = 4096
#: The most steps an entity may be expected to take in a tick under an entry. Steps come at random, so
#: this leaves eight standard deviations of a Poisson count below the cap: the largest whole ``n``
#: with ``n + 8 * sqrt(n) <= MAX_STEPS_PER_TICK``.
EXPECTED_STEPS_UNDER_ENTRY = 3615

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
    closes at ``start``, and ``levels`` are its own), :data:`END_FINAL` (version ``version``, the
    final one, starts at ``start`` and carries ``levels``, with the end column's value set after) or
    :data:`ARRIVE` (version 0 of a new entity starts at ``start``, at ``levels``).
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
    #: The digest of the continuation block this continuation reads (:meth:`ContinuationBlock.digest`):
    #: a cursor document carries it, so a cursor is read back only under the block that wrote it.
    block: str
    #: What the entries log says about the draws below (``clone/law.py``); empty, it changes nothing.
    law: Law = field(default_factory=Law)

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
            drawn = self._exponential_units(dwell, u, self.horizon, levels)
            return None if drawn is None else max(1, drawn)
        if _meets(dwell, self.day, age + 1):
            fits, units = draw_dwell_within(dwell, u, self.day, age + 1, _TOP)
            assert fits
            return None if units is None else units - age
        _count(stats)
        uncut = draw_dwell(dwell, u, self.day)
        return None if uncut is None else max(1, uncut)

    def length_of(
        self, entity: int, version: int, levels: Sequence[str], start: Optional[int] = None
    ) -> Optional[int]:
        """The length of a version after ``G`` at *levels*, in whole units of at least 1; ``None`` for no change.

        *start* is the instant the version starts at, which the law in force reads; it is needed
        only when an entry changes the rate of an exponential dwell.
        """
        u = self.draw(entity, version, POSITION_LENGTH)
        dwell = self._dwell_at(levels)
        if dwell is None:
            return length_table(self.entry, self.kind).value(u)
        drawn = self._exponential_units(dwell, u, start, levels)
        return None if drawn is None else max(1, drawn)

    def _exponential_units(
        self, dwell: Dwell, u: int, start: Optional[int], levels: Sequence[str]
    ) -> Optional[int]:
        """:func:`draw_dwell`, with the rate of an exponential dwell under the law in force from *start*.

        With no piece for the group it is the kernel's draw. Otherwise the exponential's own cut
        (the ``open`` share draws no end) and rescaling are the kernel's, and the length is the
        time at which the cumulative hazard of the rescaled uniform is reached under the pieces
        (:func:`~flux_engine.clone.law.time_changed`).
        """
        if not isinstance(dwell, ExponentialDwell):
            return draw_dwell(dwell, u, self.day)
        pieces = self.law.multiplier_pieces(DWELL, levels)
        if not pieces:
            return draw_dwell(dwell, u, self.day)
        assert start is not None
        cut = (dwell.open.numerator * UNIFORM53) // dwell.open.denominator
        if u < cut:
            return None
        v = (u - cut) * UNIFORM53 // (UNIFORM53 - cut)
        moved = time_changed(
            cumulative_hazard(v), float(_rate_of(dwell.mean, self.day)), start, pieces
        )
        return None if moved is None else round(moved)

    # -- a change --

    def change(
        self,
        entity: int,
        version: int,
        levels: Tuple[str, ...],
        instant: Optional[int] = None,
    ) -> Tuple[Optional[int], Tuple[str, ...]]:
        """The change into *version*: the tracked place it moves (``None`` if none) and the new levels.

        With two or more reason classes one draw at position 2 picks the class; with one it is the
        reason and nothing is drawn. A tracked class ``c`` moves its column by one draw at
        ``256 + c`` over the row of ``transitions`` of its level, and the others carry. *instant* is
        the instant of the change, which the law in force reads for a row an entry replaced.
        """
        if self.classes is None:
            place = self.class_places[0]
        else:
            place = self.class_places[
                int(self.classes.pick(self.draw(entity, version, POSITION_REASON)))
            ]
        if place >= len(self.specs):
            return None, levels
        u = self.draw(entity, version, POSITION_VALUE + place)
        table = None
        if instant is not None and self.law.active:
            table = self.law.row_at(TRANSITIONS + self.specs[place].column, levels, instant)
        moved = self.specs[place].move(levels[place], u) if table is None else table.pick(u)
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
        u = self.draw(entity, version, POSITION_END)
        pieces = self.law.multiplier_pieces(HAZARD, levels)
        if not pieces:
            return origin + max(1, exponential_units(u, rate, 0))
        moved = time_changed(cumulative_hazard(u), float(rate), origin, pieces)
        return None if moved is None else origin + max(1, round(moved))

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


def _table_mean(table: _StartTable) -> Fraction:
    """The mean of the values *table* picks, in whole units: each bin by its share of the thresholds, at its middle."""
    held = Fraction(0)
    before = 0
    for threshold, first, count in zip(table.thresholds, table.firsts, table.counts, strict=True):
        held += (threshold - before) * (first + Fraction(count - 1, 2))
        before = threshold
    return held / table.thresholds[-1]


def _histogram_mean(histogram: DwellHistogram, unit: int) -> Fraction:
    """The mean of a histogram dwell in units of *unit*, each bin at the middle of the units it holds.

    The ``open`` weight, which draws no end, counts at the lower edge of the last bin, so the
    mean is never above what the dwell's finite bins say.
    """
    days = duration_table(histogram).days
    weights = [Fraction(weight) for weight in histogram.bin_weights]
    opened = Fraction(0) if histogram.open is None else Fraction(histogram.open)
    held = opened * days[-1][0] * unit
    for weight, (first, last) in zip(weights, days, strict=True):
        held += weight * (first * unit + Fraction((last - first + 1) * unit - 1, 2))
    return held / (sum(weights, Fraction(0)) + opened)


def _means(continuation: Continuation) -> List[Tuple[str, Fraction]]:
    """Each dwell and length a continuation can draw a version's length from, with its mean in the chain's unit."""
    unit = continuation.day
    found: List[Tuple[str, Fraction]] = []
    family = continuation.family
    members: List[Tuple[str, Dwell]] = []
    uses_length = family is None
    if family is not None and family.given is None:
        assert family.otherwise is not None
        members = [("dwell", family.otherwise)]
    elif family is not None:
        members = [(f"dwell.states[{clip(state)}]", dwell) for state, dwell in family.states]
        if family.otherwise is not None:
            members.append(("dwell.otherwise", family.otherwise))
        else:
            # A level the family does not list takes the history's own length.
            assert continuation.family_place is not None
            held = continuation.entry.tracked[continuation.family_place]
            levels = {name for name, _ in held.transitions}
            levels.update(target for _, row in held.transitions for target, _ in row)
            uses_length = not levels <= {state for state, _ in family.states}
    for place, dwell in members:
        if isinstance(dwell, ExponentialDwell):
            found.append((place, dwell.mean * unit))
        else:
            found.append((place, _histogram_mean(dwell.histogram, unit)))
    if uses_length:
        found.append(("length", _table_mean(length_table(continuation.entry, continuation.kind))))
    return found


def check_step_rate(
    continuation: Continuation,
    window_units: int,
    *,
    tick_units: Optional[int] = None,
    widening: int = 0,
) -> None:
    """Refuse (``FLX-3406``) a continuation that takes more than :data:`MAX_STEPS_PER_TICK` steps per entity in a window, before any draw.

    *window_units* is the span one call reaches past the tick before it, in the chain's unit: the tick, the tick
    widened to whole days when a TIMESTAMP chain's records are dates, or one day more on a ``dayBefore`` DATE
    chain's first call (see ``lookahead_units``). A step takes a unit
    at least, and the expected steps of an entity in a window are ``window_units / mean`` for the
    mean of the dwell (an exponential's ``mean``, a histogram's weighted mean with its ``open``
    weight at the last bin's lower edge) or of the history's own ``length`` that its versions draw
    from: every member of a dwell family, and ``length`` where the rule declares no dwell or a level
    has none. The refusal names the emit and the dwell or length, from the declarations alone, and
    the window it checked.

    *tick_units* is the tick in the chain's unit, which the message names when the window is wider
    than it, and *widening* is the most units a window can exceed its tick by. The message advises
    a shorter tick only when one can help: a tick of at most the cap less the widening. Otherwise
    it advises a longer mean alone.
    """
    if isinstance(window_units, bool) or not isinstance(window_units, int) or window_units < 1:
        raise ValueError(
            f"a tick (the window of a call) is a whole number of units of at least 1, not {window_units!r}"
        )
    emit = continuation.entry.emit
    widened = tick_units is not None and window_units > tick_units
    for place, mean in _means(continuation):
        mean = max(mean, Fraction(1))
        if window_units > MAX_STEPS_PER_TICK * mean:
            held, advice = _rate_words(
                continuation,
                window_units,
                tick_units if widened else None,
                int(MAX_STEPS_PER_TICK * mean) - (widening if widened else 0),
            )
            raise refuse_rate(
                emit,
                place,
                f"a mean of {float(mean):.6g} units gives more than {MAX_STEPS_PER_TICK} expected "
                f"steps for one entity in {held}; {advice}",
            )


def _long(spans: Sequence[Tuple[int, int]]) -> List[Tuple[int, int]]:
    """The stretches an entry holds in that can hold more steps than the cap: a step takes a unit at least."""
    return [held for held in spans if held[1] > 0 and sum(held) > MAX_STEPS_PER_TICK]


def leaves_no_room(continuation: Continuation, spans: Sequence[Tuple[int, int]]) -> bool:
    """Whether the shortest dwell or length alone can pass :data:`EXPECTED_STEPS_UNDER_ENTRY` over a stretch.

    *spans* are the stretches :func:`most_dwell_rate` reads. Where this holds, only the bundle's own
    law keeps an entity's steps under the cap, since the entity leaves that level or ends, so no
    entry may bring it there more often or keep it longer. Where it does not hold, an entity has room
    in whichever level it stays.
    """
    quickest = max(Fraction(1), min(mean for _, mean in _means(continuation)))
    return any(sum(held) > EXPECTED_STEPS_UNDER_ENTRY * quickest for held in _long(spans))


def most_dwell_rate(
    continuation: Continuation,
    spans: Sequence[Tuple[int, int]],
    state: Optional[str] = None,
) -> Optional[Fraction]:
    """The largest multiplier on the dwell's rate that keeps an entity's steps in a tick under the cap.

    *spans* are the stretches one call can read, each as the units before the multiplier holds and the
    units after. An entity can move through any level in one stretch, so its steps are bounded by the
    fastest rate it can meet: before the multiplier holds that of the shortest dwell or length there
    is, at the bundle's rate, and after it the faster of that and the multiplied one. Where the
    shortest alone gives more than the room over a stretch, no multiplier above 1 is safe. *state* is the level
    of the family's ``given`` column the multiplier is for, or ``None`` for every level: then the
    shortest dwell decides. The multiplier gives :data:`EXPECTED_STEPS_UNDER_ENTRY` expected steps in
    the tightest span, and is never below 1: a slower rate is what frees a clone, never what stops it.
    ``None`` when no multiplier can pass the cap: a step takes a unit at least, so a span of at most
    :data:`MAX_STEPS_PER_TICK` units holds no more steps. The dwell is exponential for every level, as
    a multiplier on it needs.
    """
    family = continuation.family
    assert family is not None
    dwells = [family.dwell_for(state)] if state is not None else [held for _, held in family.states]
    if state is None and family.otherwise is not None:
        dwells.append(family.otherwise)
    mean = min(dwell.mean for dwell in dwells if isinstance(dwell, ExponentialDwell))
    if leaves_no_room(continuation, spans):
        return Fraction(1)
    quickest = max(Fraction(1), min(held for _, held in _means(continuation)))
    limits = [
        (EXPECTED_STEPS_UNDER_ENTRY - before / quickest) * mean * continuation.day / after
        for before, after in _long(spans)
    ]
    return max(Fraction(1), min(limits)) if limits else None


def _rate_words(
    continuation: Continuation, window_units: int, tick_units: Optional[int], tick: int
) -> Tuple[str, str]:
    """The window a step-rate refusal names, and its advice: a tick of at most *tick* units, or a longer mean.

    *tick_units* is the tick when the window is wider than it, else ``None``.
    """
    if tick_units is not None:
        if continuation.kind is LogicalKind.DATE:
            # A DATE chain counts whole days already; only dayBefore's first call widens.
            why = "and one day more, as a dayBefore chain's first call reaches a day on"
        else:
            why = "widened to whole days, because records are dates"
        held = f"a window of {window_units} units (the tick of {tick_units} units {why})"
    else:
        held = f"a tick of {window_units} units"
    if tick >= 1:
        return held, f"raise the mean or take a tick of at most {tick} units"
    return held, (
        f"raise the mean to at least {-(-window_units // MAX_STEPS_PER_TICK)} units: "
        "no shorter tick helps, as a window is whole days"
    )


def continuation_for(
    root: SeedTreeRoot,
    sim_id: str,
    expose_id: str,
    entry: HistoryEntry,
    *,
    kind: LogicalKind,
    specs: Sequence[TrackedSpec],
    rule: Optional[ContinuedHistory] = None,
    block: str,
) -> Continuation:
    """The continuation of *entry*'s emit under *rule* (the block's entry for it, or ``None`` for none).

    *block* is the digest of the continuation block *rule* is from (:meth:`ContinuationBlock.digest`),
    which cursor documents carry; it is required, so a cursor is never bound to a digest made up here.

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
        block=block,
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
    never does; ``ended`` is true once the entity's end step has been handed out. ``arriving`` is
    true for an entity that came after ``G`` until its first step is handed out: ``origin`` is then
    the instant it comes, ``version`` 0 and ``change_at`` ``None``, as its length is not drawn yet. A cursor is
    plain values, so a checkpoint can hold it as :meth:`as_document` and resume from
    :meth:`from_document` with the same steps as an uninterrupted run.
    """

    entity: int
    version: int
    levels: Tuple[str, ...]
    origin: int
    change_at: Optional[int]
    ended: bool = False
    arriving: bool = False

    def as_document(self, *, continuation: "Continuation") -> Dict[str, Any]:
        """The cursor as a JSON document of the *continuation* it belongs to.

        The entity and every instant are decimal strings, since a JSON number above ``2**53`` is
        not read back exactly (RFC 7493 section 2.2); ``version`` is an integer, ``levels`` a list
        of level texts, ``ended`` a boolean and ``block`` the digest of the continuation block.
        ``arriving`` is a member only when it is true.
        """
        document: Dict[str, Any] = {
            "entity": str(self.entity),
            "version": self.version,
            "levels": list(self.levels),
            "origin": str(self.origin),
            "changeAt": None if self.change_at is None else str(self.change_at),
            "ended": self.ended,
            "block": continuation.block,
        }
        if self.arriving:
            document["arriving"] = True
        return document

    @classmethod
    def from_document(
        cls, document: Mapping[str, Any], *, continuation: "Continuation"
    ) -> "EntityCursor":
        """The cursor :meth:`as_document` wrote for *continuation*, or a ``ValueError`` naming the field.

        Refused: a field of the wrong type; an entity or an instant that is not a canonical
        decimal in ``[0, 2**64)`` (no sign, no leading zero, no space); a negative ``version``;
        an ``origin`` before ``G``; a ``changeAt`` that is not after ``origin``; a ``levels`` list
        that is not one level for each tracked column; an ``arriving`` that is not true, or on a
        cursor past its arrival; and a ``block`` that is not the digest of the continuation block
        *continuation* reads.
        """
        levels = document_field(document, "levels", (list, tuple))
        if not all(isinstance(text, str) for text in levels):
            raise ValueError("cursor field 'levels' must hold only text")
        if len(levels) != len(continuation.entry.tracked):
            raise ValueError(
                f"cursor field 'levels' must hold one level for each of the "
                f"{len(continuation.entry.tracked)} tracked columns"
            )
        entity = document_instant(document, "entity")
        version = document_field(document, "version", int)
        if version < 0:
            raise ValueError("cursor field 'version' must be 0 or more")
        origin = document_instant(document, "origin")
        if origin < continuation.horizon:
            raise ValueError("cursor field 'origin' must not be before the horizon")
        change_at = document_instant(document, "changeAt", null=True)
        if change_at is not None and change_at <= origin:
            raise ValueError("cursor field 'changeAt' must be after 'origin'")
        document_block(document, continuation.block)
        ended = document_field(document, "ended", bool)
        arriving = "arriving" in document
        if arriving and (
            document["arriving"] is not True or version or ended or change_at is not None
        ):
            raise ValueError(
                "cursor field 'arriving' must be true, on version 0 with no change and no end"
            )
        return cls(
            entity=entity,
            version=version,
            levels=tuple(levels),
            origin=origin,
            change_at=change_at,
            ended=ended,
            arriving=arriving,
        )


#: A canonical decimal below ``2**64``: no sign, no leading zero, no space, at most 20 digits.
_DECIMAL_TEXT = re.compile(r"0|[1-9][0-9]{0,19}")
_BELOW = 1 << 64


def document_instant(document: Mapping[str, Any], name: str, *, null: bool = False) -> Any:
    """Field *name* of a cursor document, an entity or an instant: a canonical decimal string in ``[0, 2**64)``.

    A cursor writes its entity and its instants as decimal strings, since a JSON number above
    ``2**53`` does not round-trip (RFC 7493 section 2.2), and reads back no other form: not a
    number, not a sign, a leading zero, a space or a digit outside ``0`` to ``9``. ``None`` is
    read for a field *null* allows.
    """
    kinds: Any = (str, type(None)) if null else str
    text = document_field(document, name, kinds)
    if text is None:
        return None
    if _DECIMAL_TEXT.fullmatch(text) is None or int(text) >= _BELOW:
        raise ValueError(f"cursor field {name!r} must be a decimal string below 2**64")
    return int(text)


def document_block(document: Mapping[str, Any], block: str) -> None:
    """Refuse a cursor document whose ``block`` is not *block*, the digest of the block in use."""
    if document_field(document, "block", str) != block:
        raise ValueError("cursor field 'block' is not the digest of the continuation block in use")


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


def retime(cont: Continuation, cursor: EntityCursor) -> EntityCursor:
    """*cursor* with the change of its open version drawn again under the law in force.

    A version's change is drawn once, when it starts, from one recorded quantile. When an entry
    changes the rate of an exponential dwell the version's remaining life is re-timed on that same
    quantile: it ends when the cumulative hazard, under the multiplier on each piece of its life,
    reaches the same amount (ADR 0043 section 6). A version no entry touches keeps the kernel's
    draw, and so does a change that falls before the entry's first piece, since the arithmetic up to
    it is the one the kernel made. A version a multiplier of 0 kept from changing is drawn again too,
    so a later entry that raises the multiplier ends it. Nothing is drawn that was not drawn before.
    """
    if cursor.ended or cursor.arriving:
        return cursor
    dwell = cont._dwell_at(cursor.levels)
    if not isinstance(dwell, ExponentialDwell):
        return cursor
    if not cont.law.multiplier_pieces(DWELL, cursor.levels):
        return cursor
    place = POSITION_LIFE if cursor.origin == cont.horizon else POSITION_LENGTH
    u = cont.draw(cursor.entity, cursor.version, place)
    drawn = cont._exponential_units(dwell, u, cursor.origin, cursor.levels)
    change_at = None if drawn is None else cursor.origin + max(1, drawn)
    return cursor if change_at == cursor.change_at else replace(cursor, change_at=change_at)


def advance(cont: Continuation, cursor: EntityCursor) -> Tuple[Optional[Step], EntityCursor]:
    """The next step of the entity at *cursor* and the cursor after it; ``(None, cursor)`` when nothing more can happen.

    Pure: the step and the cursor are a function of *cont* and *cursor* alone, so the cursor can
    be saved after any step and resumed. An end at the instant of a change wins. An arriving
    entity's first step is its arrival, which draws the length of version 0 as any later version's.
    """
    if cursor.ended:
        return None, cursor
    entity, version, levels = cursor.entity, cursor.version, cursor.levels
    if cursor.arriving:
        length = cont.length_of(entity, version, levels, cursor.origin)
        return Step(entity, version, cursor.origin, levels, None, ARRIVE), replace(
            cursor,
            change_at=None if length is None else cursor.origin + length,
            arriving=False,
        )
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
    place, levels = cont.change(entity, version, levels, cursor.change_at)
    step = Step(
        entity, version, cursor.change_at, levels, place, UNTRACKED if place is None else CHANGE
    )
    length = cont.length_of(entity, version, levels, cursor.change_at)
    return step, EntityCursor(
        entity=entity,
        version=version,
        levels=levels,
        origin=cursor.change_at,
        change_at=None if length is None else cursor.change_at + length,
    )


class _StepCap(FluxError):
    """The iterator's own cap, with the step it drew past it: :class:`StepCursor` reads where that step starts."""

    def __init__(self, code: Any, detail: str, step: "Step") -> None:
        super().__init__(code, detail)
        self.step = step


def continue_entity(
    cont: Continuation,
    state: EntityAtHorizon,
    stats: Optional[ContinuationStats] = None,
    *,
    max_steps: int = MAX_STEPS_PER_TICK,
) -> Iterator[Step]:
    """The steps of one entity after ``G``, in time order, drawn lazily: :func:`advance` from :func:`start_cursor`.

    Starts are strictly increasing. The iterator takes no time, tick or reach: the caller stops
    reading at a time (:class:`StepCursor`) or at the reach. It ends of its own accord only when
    nothing more can happen: the entity ended, or its version never changes (a dwell drew no end)
    and no hazard ends it. *stats* counts the versions drawn past the last edge of their dwell.

    The iterator is one call: it hands out at most *max_steps* steps, and asked for one more it
    refuses (``FLX-3406``, naming the emit, the entity and the start of the last step it handed
    out). A driver that reads across ticks holds a :class:`StepCursor` and gives the iterator a
    *max_steps* for the whole read.
    """
    cursor = start_cursor(cont, state, stats)
    handed = 0
    last = cont.horizon
    while True:
        step, cursor = advance(cont, cursor)
        if step is None:
            return
        if handed >= max_steps:
            refusal = refuse_steps(cont.entry.emit, state.entity, last, max_steps)
            raise _StepCap(refusal.code, refusal.detail, step)
        handed += 1
        last = step.start
        yield step


class StepCursor:
    """A held place in one entity's steps: :meth:`through` hands out those at or before a time.

    The steps do not depend on how the time after ``G`` is cut, so any split of ``(G, T]`` into
    consecutive pieces gives the same steps as one read to ``T``.

    *emit* is the history's emit, which a refusal names. *steps* is the entity's
    :func:`continue_entity`, given a ``max_steps`` for the whole read, since the cap of
    :meth:`through` is the one that holds a tick.
    """

    def __init__(self, steps: Iterator[Step], *, emit: str) -> None:
        self._emit = emit
        self._steps = steps
        self._held: Optional[Step] = None
        self._done = False
        self._capped: Optional[FluxError] = None

    def through(self, until: int, *, max_steps: int = MAX_STEPS_PER_TICK) -> List[Step]:
        """Every step not yet handed out whose ``start`` is at or before *until*.

        A call is a tick: more than *max_steps* steps in it is ``FLX-3406``, naming the emit, the
        entity and *until*. The steps that call had taken are not kept, so a cursor that refused
        is not read again.
        """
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
                except _StepCap as capped:
                    # The step the iterator drew past its cap is only looked at: it counts against
                    # the cap when it is handed out, and not when it starts after *until*.
                    self._held, self._capped = capped.step, capped
            if self._held.start > until:
                break
            if self._capped is not None:
                raise self._capped
            if len(found) >= max_steps:
                raise refuse_steps(self._emit, self._held.entity, until, max_steps)
            found.append(self._held)
            self._held = None
        return found
