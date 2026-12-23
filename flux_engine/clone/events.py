# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The events of a continued history, and their record times (KERNEL-SPEC-2 section 8.8, ADR 0043 section 2).

Each change after ``G`` is a ``u`` about its new version and an end is a ``d``: about the last
version under ``closeLast``, which takes ordinal ``j + 1`` on the lag path, one past the last
version as section 8.5 has it, and about the final version under ``finalVersion``. A ``c`` is made
only by an entity that comes after ``G`` (:mod:`flux_engine.clone.arrivals`), about its version 0:
the recorded run holds every other entity's. ``on`` keeps the ops an events entry lists; ``when`` reads row values,
so it is the caller's, given as *keep*.

**The lag** is the entry's ``lag`` read as section 8.5 reads it, but uncut: over ``[0, 2**62]``,
with one ``uniform53`` at position 0 of the events emit's own ``continue`` path, so no lag is held
to the horizon or to anything else after ``G``. An entry with no ``lag`` has lag 0.

**Record time.** ``r_k = max(i_k + lag_k, r_(k-1))`` over the events a stream keeps for one entity, in
order, where ``i_k`` is the change's instant converted to the date column's unit, so no record goes
before the entity's previous one. ``r_0 = G+`` is the first unit after ``G`` in the date column's
unit, so every record falls after the horizon: a ``dayBefore`` ``d`` with no lag, whose instant is
the day before the first change, and a TIMESTAMP chain's change on ``G``'s day under a DATE column,
both record on ``G+`` and not on or before ``G``. Records of a stream go by record time, entity,
version, then ``c``, ``u``, ``d`` (:func:`record_order`).

**A cursor** (:class:`EventCursor`) holds an entity's :class:`~flux_engine.clone.continuation.EntityCursor`
and the record time it holds the next event to; :func:`advance_events` gives the next event kept, up to
a given instant, and the cursor after it, so a checkpoint resumes with the same events as an
uninterrupted run.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable, Dict, Iterable, Iterator, List, Mapping, Optional, Sequence, Tuple

from flux_engine.clone.continuation import (
    ARRIVE,
    CHANGE,
    END_CLOSE,
    END_FINAL,
    MAX_STEPS_PER_TICK,
    UNTRACKED,
    Continuation,
    EntityAtHorizon,
    EntityCursor,
    Step,
    advance,
    document_block,
    document_field,
    document_instant,
    start_cursor,
)
from flux_engine.clone.law import DWELL
from flux_engine.clone.refusals import refuse, refuse_steps
from flux_engine.core import kernel2
from flux_engine.core.seedtree import key_label, path_key
from flux_engine.generator.events import convert_unit, lag_table
from flux_engine.generator.history import _StartTable
from flux_engine.generator.paths import CONTINUE_PATH_SHAPE, continue_path
from flux_engine.seam.contract import LogicalKind
from flux_engine.seam.projections import EventsEntry

__all__ = [
    "OPS",
    "ContinuedEvent",
    "EventCursor",
    "EventStream",
    "advance_events",
    "continued_events",
    "event_stream",
    "record_order",
    "record_times",
    "start_events",
]

#: The op codes of an event, in the order records of one time and entity go by.
OPS = ("c", "u", "d")

#: The largest lag a draw is read over: the part of ``lag`` inside ``[0, 2**62]``, never cut to the horizon.
_TOP = 1 << 62


@dataclass(frozen=True)
class ContinuedEvent:
    """One event after ``G``.

    ``version`` is the ordinal the event's lag is drawn at (one past the last version for a
    ``closeLast`` ``d``) and ``about`` the version the event is about. ``instant`` is the change's
    instant in the chain's unit: the version's start, or for a ``closeLast`` ``d`` the last
    version's end. ``lag`` and ``record`` are in the date column's unit, ``record`` being
    ``instant`` converted to it, plus ``lag``, held to the entity's previous record and to ``G+``. ``word`` is the
    text key of the event's type: the tracked column a ``u`` moved, ``u`` for a change that moved
    none, ``c`` for a ``c`` and ``d`` for a ``d``. ``before`` and ``after`` are the tracked levels on each side (``None``
    for none, as genesis writes NULL).
    """

    entity: int
    version: int
    about: int
    op: str
    word: str
    instant: int
    lag: int
    record: int
    before: Optional[Tuple[str, ...]]
    after: Optional[Tuple[str, ...]]


def record_order(event: ContinuedEvent) -> Tuple[int, int, int, int]:
    """The key records of a stream go by: record time, entity, version, then ``c``, ``u``, ``d``."""
    return (event.record, event.entity, event.version, OPS.index(event.op))


def record_times(
    moments: Sequence[int], lags: Sequence[int], previous: Optional[int] = None
) -> List[int]:
    """``r_k = max(i_k + lag_k, r_(k-1))`` for the events of one entity, in order.

    *moments* are the changes' instants and *lags* their lags, in one unit; *previous* is
    ``r_0``, the entity's last record before the first event, or ``None`` when there is none. The
    result never goes back.
    """
    if len(moments) != len(lags):
        raise ValueError("record_times needs one lag for each instant")
    held = previous
    found: List[int] = []
    for moment, lag in zip(moments, lags, strict=True):
        held = _record(moment, lag, held)
        found.append(held)
    return found


def _record(moment: int, lag: int, previous: Optional[int]) -> int:
    reached = moment + lag
    return reached if previous is None or reached >= previous else previous


@dataclass(frozen=True, eq=False)
class EventStream:
    """What one events emit reads of a continued history: its entry, its lag table and the key of its path."""

    history: Continuation
    entry: EventsEntry
    date_kind: LogicalKind
    key: kernel2.Key
    table: Optional[_StartTable]

    @property
    def first_record(self) -> int:
        """``G+``: the first unit after the horizon in the date column's unit, where no record may fall before."""
        chain = self.history
        return convert_unit(chain.horizon, chain.kind, self.date_kind) + 1

    @property
    def longest_lag(self) -> int:
        """The longest lag an event can draw, in the date column's unit; 0 with no ``lag``."""
        if self.table is None:
            return 0
        held = zip(self.table.firsts, self.table.counts, strict=True)
        return max(first + count - 1 for first, count in held)

    def lag_of(self, entity: int, version: int) -> int:
        """The lag of the event about ``(entity, version)``, in the date column's unit; 0 with no ``lag``."""
        if self.entry.lag is None:
            return 0
        assert self.table is not None
        u = kernel2.philox_block((entity, version, 0, 0), self.key)[0] >> 11
        return self.table.value(u)


def event_stream(
    history: Continuation, entry: EventsEntry, *, date_kind: LogicalKind
) -> EventStream:
    """The events emit *entry* of the continued *history*, whose ``date`` column has type *date_kind*.

    The key is that of the continue path under the events emit's own ``exposeId``
    (``entry.emit``). Refused (``FLX-3403``): an entry that is not of this history, a date column
    that is not DATE or TIMESTAMP, and a ``lag`` with no bin of weight above zero.
    """
    if entry.of != history.expose_id:
        raise refuse(
            entry.emit,
            "of",
            f"is an events emit of {entry.of!r}, not of {history.expose_id!r}",
        )
    if date_kind not in (LogicalKind.DATE, LogicalKind.TIMESTAMP):
        raise refuse(
            entry.emit, "date", f"is {date_kind.value}; a record time is DATE or TIMESTAMP"
        )
    table = None
    if entry.lag is not None:
        table = lag_table(entry.lag, date_kind, _TOP, entry.emit)
        if table is None:
            raise refuse(entry.emit, "lag", "holds no bin of weight above zero")
    label, _ordinals = key_label(
        continue_path(history.sim_id, entry.emit, 0, 0), CONTINUE_PATH_SHAPE
    )
    return EventStream(
        history=history,
        entry=entry,
        date_kind=date_kind,
        key=path_key(history.root, label),
        table=table,
    )


@dataclass(frozen=True)
class EventCursor:
    """Where one entity's events stand: its steps' cursor and the record time the next event is held to.

    ``record`` is ``r_(k-1)``, the record of the last event the stream kept, and ``G+``
    (:attr:`EventStream.first_record`) before the first. Plain values, like
    :class:`~flux_engine.clone.continuation.EntityCursor`, which it holds.
    """

    steps: EntityCursor
    record: int

    def as_document(self, *, stream: "EventStream") -> Dict[str, Any]:
        """The cursor as a JSON document of the *stream* it belongs to: its steps, ``record`` as a decimal string, and ``block``."""
        return {
            "steps": self.steps.as_document(continuation=stream.history),
            "record": str(self.record),
            "block": stream.history.block,
        }

    @classmethod
    def from_document(cls, document: Mapping[str, Any], *, stream: "EventStream") -> "EventCursor":
        """The cursor :meth:`as_document` wrote for *stream*, or a ``ValueError`` naming the field.

        The steps are read as :meth:`EntityCursor.from_document` reads them under the stream's
        continuation. ``record`` is a canonical decimal in ``[0, 2**64)`` and at least ``G+``
        (:attr:`EventStream.first_record`), where records start; ``block`` is the digest of the
        continuation block the stream reads.
        """
        steps = document_field(document, "steps", Mapping)
        record = document_instant(document, "record")
        if record < stream.first_record:
            raise ValueError("cursor field 'record' must not be before the first record, G+")
        document_block(document, stream.history.block)
        return cls(EntityCursor.from_document(steps, continuation=stream.history), record)


def start_events(stream: EventStream, steps: EntityCursor) -> EventCursor:
    """The events cursor of an entity at *steps*, before any record: held to ``G+``."""
    return EventCursor(steps, stream.first_record)


def _event_of(
    stream: EventStream, step: Step, before_levels: Tuple[str, ...], held: int
) -> Optional[ContinuedEvent]:
    """The event *step* makes for *stream*, or ``None`` when ``on`` leaves its op out; *held* is ``r_(k-1)``."""
    chain = stream.history
    names = [tracked.column for tracked in chain.entry.tracked]
    before: Optional[Tuple[str, ...]]
    after: Optional[Tuple[str, ...]]
    if step.kind in (CHANGE, UNTRACKED):
        op, about, ordinal = "u", step.version, step.version
        instant = step.start
        word = names[step.reason] if step.reason is not None else "u"
        before, after = before_levels, step.levels
    elif step.kind == ARRIVE:
        op, about, ordinal = "c", step.version, step.version
        instant = step.start
        word, before, after = "c", None, step.levels
    elif step.kind == END_CLOSE:
        # The d closes the last version: it is about that version, and its lag is drawn one
        # past it. Its instant is the version's end.
        op, about, ordinal = "d", step.version, step.version + 1
        instant = step.start - (1 if chain.day_before else 0)
        word, before, after = "d", before_levels, None
    elif step.kind == END_FINAL:
        op, about, ordinal = "d", step.version, step.version
        instant = step.start
        word, before, after = "d", before_levels, None
    else:
        raise ValueError(f"a step of kind {step.kind!r} makes no event")
    if op not in stream.entry.on:
        return None
    lag = stream.lag_of(step.entity, ordinal)
    moment = convert_unit(instant, chain.kind, stream.date_kind)
    return ContinuedEvent(
        entity=step.entity,
        version=ordinal,
        about=about,
        op=op,
        word=word,
        instant=instant,
        lag=lag,
        record=_record(moment, lag, held),
        before=before,
        after=after,
    )


def advance_events(
    stream: EventStream,
    cursor: EventCursor,
    *,
    through: int,
    keep: Optional[Callable[[ContinuedEvent], bool]] = None,
    max_steps: int = MAX_STEPS_PER_TICK,
    observe: Optional[Callable[[Step, Tuple[str, ...], Optional[ContinuedEvent]], None]] = None,
) -> Tuple[Optional[ContinuedEvent], EventCursor]:
    """The next event *stream* keeps for the entity at *cursor*, up to *through*, and the cursor after it.

    *through* is an instant in the chain's unit. Steps are taken with
    :func:`~flux_engine.clone.continuation.advance` only while the next change starts at or before
    it. An event whose op ``on`` does not list is left out, and so is one *keep* returns false for
    (``when``, which reads row values, so it is the caller's): neither takes a record time, so the
    rule runs over the events the stream keeps. ``(None, cursor)`` comes back, with the cursor
    where the steps stopped, when the next change starts past *through*, when there is none or the
    entity ended, and no event was kept on the way. That cursor is the one to resume from with a
    later *through*, and the events then are those of one call to the later *through*. A feed that
    drops every event therefore returns, however long the entity goes on.

    A call is a tick: more than *max_steps* steps taken in it, kept or dropped, is ``FLX-3406``,
    naming the history's emit, the entity and *through*.

    *observe*, when given, is called once for each step taken, with the step, the levels before it
    and the event it makes (``None`` when ``on`` leaves its op out), before *keep* is asked. It reads
    and draws nothing: a verifier uses it to learn the versions a step opens and closes.
    """
    steps, held = cursor.steps, cursor.record
    taken = 0
    while True:
        before = steps.levels
        step, after = advance(stream.history, steps)
        if step is None:
            return None, EventCursor(after, held)
        if step.start > through:
            return None, EventCursor(steps, held)
        if taken >= max_steps:
            history = stream.history
            raise refuse_steps(
                history.entry.emit,
                step.entity,
                through,
                max_steps,
                sped_up=history.law.speeds_up(DWELL),
            )
        taken += 1
        steps = after
        event = _event_of(stream, step, before, held)
        if observe is not None:
            observe(step, before, event)
        if event is None or (keep is not None and not keep(event)):
            continue
        return event, EventCursor(steps, event.record)


def continued_events(
    stream: EventStream,
    state: EntityAtHorizon,
    steps: Optional[Iterable[Step]] = None,
    *,
    through: Optional[int] = None,
    keep: Optional[Callable[[ContinuedEvent], bool]] = None,
) -> Iterator[ContinuedEvent]:
    """The events one entity makes for *stream*, in order, each with its lag and record time.

    *state* is the entity at ``G``. Without *steps* every event up to *through*, an instant in the
    chain's unit that is required then (a ``TypeError`` without it), is read by
    :func:`advance_events` from :func:`start_events`. With *steps*, its steps from there
    (:func:`~flux_engine.clone.continuation.continue_entity`, in order, as many as the caller
    reads) are the ones that make events, and *through*, if given, stops at the first step that
    starts past it. Either way records are held to ``G+`` and to the entity's previous record, an
    event whose op ``on`` does not list is left out, and so is one *keep* returns false for.
    """
    if steps is None:
        if through is None:
            raise TypeError(
                "continued_events without steps needs through, an instant in the chain's unit"
            )
        cursor = start_events(stream, start_cursor(stream.history, state))
        while True:
            found, cursor = advance_events(stream, cursor, through=through, keep=keep)
            if found is None:
                return
            yield found
    held = stream.first_record
    levels = state.levels
    for step in steps:
        if through is not None and step.start > through:
            return
        event = _event_of(stream, step, levels, held)
        levels = step.levels
        if event is None or (keep is not None and not keep(event)):
            continue
        held = event.record
        yield event
