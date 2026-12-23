# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The driver of a living clone: start, step, resume, status and replay (ADR 0043 sections 1, 3 and 4).

**Genesis is a recorded run.** :func:`start_clone` reads the recorded plan of a run, checks that
the bundle's ``inputDigest`` is the plan's and that ``run-digest.json`` binds that plan, and
generates the run again into a scratch directory (``apply`` of the recorded plan, as ``replay``
does), refusing unless its ``runDigest`` is the recorded one. The continuations start from the
histories exactly as that execution laid them out. Leaf 0 holds the run digest.

**What a tick holds.** The streams are the events emits of the histories the bundle's
``continuation`` block continues, in exposeId order. Tick ``k`` holds, for each stream, every
event whose record time falls in ``(G + (k - 1) t, G + k t]``, in record order, each framed as the
emit's writer frames a genesis row (:func:`flux_engine.seam.emit.frame_block`). An entity's events
are stepped with :func:`~flux_engine.clone.events.advance_events` up to the end of the tick. A
lag can put an event's record after that end, so the one event an entity holds past it waits for
the tick its record falls in: no tick size moves a row, and the concatenated stream of any two
tick sizes is one file.

**New entities.** A history whose rule declares ``arrivals`` gains entities after ``G``
(:mod:`flux_engine.clone.arrivals`). A stream takes each one up when its lookahead reaches the
entity's start: its first event is a ``c``, and it goes on from there as every other entity does.

**A row is a genesis row.** The history's columns an event carries are the entity's open version
at ``G``, with the tracked columns at the event's levels ("the other columns carry", KERNEL-SPEC-2
section 8.8); every other column is drawn on the generator's cell path at row ``N + p`` with the
emit's rules run over it. A column that reads the history's validity window or its surrogate key
has no value before the version closes, so an events emit that carries one is refused, and so is a
``when`` (it reads row values).

**Pace, signals and stop conditions** are outside every digest. ``max`` never waits, ``realtime``
and ``xN`` map world time to wall time from an anchor reset at each call, ``live`` catches up and
then follows the wall clock as it read at that anchor, on a clock that is never stepped and counts
a sleep of the machine (a later step of the wall clock does not move a tick). ``SIGINT`` and ``SIGTERM`` ask the run to stop: the tick in hand
is committed, then the run ends and says the tick it paused at.

**Checkpoints and resume** (ADR 0043 section 4, :mod:`flux_engine.clone.checkpoint`). A start
writes the genesis checkpoint; a run writes one after a committed tick every
:data:`~flux_engine.clone.checkpoint.EVERY_TICKS` ticks or
:data:`~flux_engine.clone.checkpoint.EVERY_SECONDS` wall seconds, whichever comes first, and at
every stop. Which ticks get one is outside every digest: the head never reads a checkpoint.
:func:`step_clone` and :func:`resume_clone` restore the latest kept checkpoint that holds, then
regenerate the ticks after it up to the committed tick, refusing at the first leaf that is not
the recorded one. ``from_genesis`` reads no checkpoint and regenerates every tick from the bundle.
"""

from __future__ import annotations

import contextlib
import dataclasses
import os
import re
import signal
import sys
import threading
import time
from bisect import bisect_right
from dataclasses import dataclass
from datetime import datetime, timezone
from fractions import Fraction
from pathlib import Path
from typing import (
    Any,
    Callable,
    Dict,
    Iterator,
    List,
    Mapping,
    Optional,
    Protocol,
    Sequence,
    Tuple,
    Union,
)

from flux_engine.clone import checkpoint as checkpoint_mod
from flux_engine.clone import entries as entries_mod
from flux_engine.clone import leaf as leaf_mod
from flux_engine.clone import tree
from flux_engine.clone.arrivals import (
    Arrival,
    ArrivalRows,
    Arrivals,
    arrival_holds,
    check_arrival_rate,
)
from flux_engine.clone.calls import (
    MODEL_AUTHORS,
    OUTCOMES_DIR,
    CadenceDriver,
    CallBinding,
    TickCalls,
)
from flux_engine.clone.checkpoint import BodyLine, CheckpointError, ReceiptEntry, UnknownCheckpoint
from flux_engine.clone.continuation import (
    MAX_STEPS_PER_TICK,
    Continuation,
    EntityAtHorizon,
    EntityCursor,
    Step,
    check_step_rate,
    horizon_states,
    retime,
    start_cursor,
)
from flux_engine.clone.directory import CloneDirectory, CloneDirectoryError, new_manifest
from flux_engine.clone.events import (
    ContinuedEvent,
    EventCursor,
    EventStream,
    advance_events,
    event_stream,
    record_order,
    start_events,
)
from flux_engine.clone.keys import Reach, check_reach, continued_key
from flux_engine.clone.law import DWELL
from flux_engine.clone.leaf import StreamTick
from flux_engine.clone.plan_lines import CheckedStream, check_continuation, check_version_keys
from flux_engine.clone.proposals import JudgingBook, TickKernel, cut_unbound
from flux_engine.clone.refusals import refuse, refuse_steps
from flux_engine.clone.scratch import scratch_directory
from flux_engine.clone.ticks import tick_bounds, tick_through
from flux_engine.core.canonical import nfc, sha256_hex
from flux_engine.core.clonecodes import FLX_3407
from flux_engine.core.digest import digest_of_document
from flux_engine.core.errors import FluxError
from flux_engine.generator.events import convert_unit
from flux_engine.generator.projections import chain_of
from flux_engine.generator.rows import (
    GeneratorPlan,
    cells_before_rules,
    generate_row_slice,
    held_levels,
    with_rules,
    written_rows,
)
from flux_engine.generator.versionview import DAY_MS, unit_value
from flux_engine.safeio import read_bytes_nofollow, write_bytes_atomic
from flux_engine.seam.contract import LogicalKind
from flux_engine.seam.emit import frame_block
from flux_engine.stages.layout import RUN_FILE_REMEDY, RunLayout, read_json_object

__all__ = [
    "POLL_SECONDS",
    "CloneError",
    "CloneReport",
    "CloneStatus",
    "CloneUsageError",
    "WallClock",
    "EntryReport",
    "add_entry",
    "parse_instant",
    "parse_pace",
    "replay_clone",
    "resume_clone",
    "start_clone",
    "clone_status",
    "step_clone",
]


#: The longest a writer goes between two reads of its control file while it waits for a paced tick or
#: is paused (ADR 0045 section 4). It is also how long a stop or a new pace can wait.
POLL_SECONDS = 0.2
#: How long a writer leaves ``live.json`` as it is while nothing is asked of it.
_PUBLISH_SECONDS = 1.0


class Relay(Protocol):
    """Where a run relays its rows besides the clone directory (:mod:`flux_engine.clone.targets`).

    A target that reaches another system (the Kafka target) also has ``bind(directory)``, which the
    drive calls first, with the clone directory open and its writer lock held. It is optional: a
    file and standard output have none.
    """

    def begin(self, leaves: Sequence[bytes]) -> None:
        """The clone's leaves, genesis first, as the run starts."""

    def tick(self, tick: int, streams: Mapping[str, bytes], leaf: bytes) -> None:
        """A tick whose manifest is committed: its stream bytes in the clone's order, and its leaf."""


class CloneError(ValueError):
    """A refusal of the clone driver that has no catalogued code (a run that is too late, say).

    A record that does not hold is ``FLX-3407`` and a directory that cannot be used ``FLX-3408``.
    """


class CloneUsageError(CloneError):
    """A bad argument of a clone command: a pace, a stop condition or a tick that is not usable."""


#: A clock that is never stepped and goes on counting while the machine sleeps: ``CLOCK_BOOTTIME``
#: on Linux, ``CLOCK_MONOTONIC`` on macOS (where ``time.monotonic`` stops during a sleep).
_SINCE_BOOT: Optional[int] = getattr(
    time,
    "CLOCK_BOOTTIME",
    getattr(time, "CLOCK_MONOTONIC", None) if sys.platform == "darwin" else None,
)


def _since_boot() -> float:
    """Seconds on :data:`_SINCE_BOOT`, or ``time.monotonic`` where there is no such clock."""
    if _SINCE_BOOT is None:
        return time.monotonic()
    return time.clock_gettime(_SINCE_BOOT)


@dataclass(frozen=True)
class WallClock:
    """The wall clock a paced run reads: monotonic seconds, a sleep, and the time of day in ms.

    *since_boot* is the clock ``live`` follows the time of day on: one that a step of the wall
    clock does not move and a sleep of the machine does not stop. Left out, it is the system's
    such clock with the default *monotonic*, and *monotonic* itself with any other.
    """

    monotonic: Callable[[], float] = time.monotonic
    sleep: Callable[[float], None] = time.sleep
    now_ms: Callable[[], int] = lambda: time.time_ns() // 1_000_000  # noqa: E731
    since_boot: Optional[Callable[[], float]] = None

    def elapsed(self) -> float:
        """Seconds on *since_boot* (see the class)."""
        if self.since_boot is not None:
            return self.since_boot()
        return _since_boot() if self.monotonic is time.monotonic else self.monotonic()


@dataclass(frozen=True)
class CloneReport:
    """What a start or a step did: the clone, the tick it paused at, its head and why it stopped."""

    clone_id: str
    tick: int
    head: str
    stopped: str
    stepped: int
    rows: Mapping[str, int]
    g_ms: int
    tick_ms: int
    #: The tick of the checkpoint a step or resume started from; ``None`` when it regenerated from genesis.
    resumed_from: Optional[int] = None
    #: The ticks regenerated and checked against their recorded leaves before the run went on.
    regenerated: int = 0
    #: What the run says about its checkpoints: off past the ceiling, or a store left unpruned.
    notes: Tuple[str, ...] = ()

    def as_document(self) -> Dict[str, Any]:
        return {
            "cloneId": self.clone_id,
            "tick": self.tick,
            "head": self.head,
            "stopped": self.stopped,
            "stepped": self.stepped,
            "rows": dict(self.rows),
            "g": str(self.g_ms),
            "tickMs": str(self.tick_ms),
            "resumedFrom": self.resumed_from,
            "regenerated": self.regenerated,
            "notes": list(self.notes),
        }


@dataclass(frozen=True)
class CloneStatus:
    """A clone directory as it stands: what ``status`` prints."""

    clone_id: str
    tick: int
    head: str
    g_ms: int
    tick_ms: int
    reach: Optional[Mapping[str, Any]]
    rows: Mapping[str, int]
    streams: Tuple[str, ...]
    #: The ticks of the checkpoints the receipt keeps, genesis first; empty when there is none.
    checkpoints: Tuple[int, ...] = ()
    #: Why the receipt does not hold, when it does not.
    checkpoint_problem: Optional[str] = None

    def as_document(self) -> Dict[str, Any]:
        return {
            "checkpoints": list(self.checkpoints),
            "checkpointProblem": self.checkpoint_problem,
            "cloneId": self.clone_id,
            "tick": self.tick,
            "head": self.head,
            "g": str(self.g_ms),
            "tickMs": str(self.tick_ms),
            "reach": None if self.reach is None else dict(self.reach),
            "rows": dict(self.rows),
            "streams": list(self.streams),
        }


# -- pace ---------------------------------------------------------------------------------------


@dataclass(frozen=True)
class _Pace:
    kind: str  # max | scaled | live
    factor: Fraction = Fraction(1)


#: A pace factor as written: digits, and at most one decimal point or one slash; no sign, no exponent.
_PACE_NUMBER = re.compile(r"[0-9]{1,15}(?:[./][0-9]{1,15})?\Z")


def parse_pace(text: str) -> _Pace:
    """``max``, ``realtime``, ``xN`` (N world seconds per wall second) or ``live``.

    ``N`` is a plain number of at most 32 characters (``3600``, ``0.5``, ``1/4``): an exponent is
    refused, since ``Fraction`` would build ``10**e`` for ``x1e999999999`` and hold the command.
    """
    if text == "max":
        return _Pace("max")
    if text == "realtime":
        return _Pace("scaled", Fraction(1))
    if text == "live":
        return _Pace("live")
    if text.startswith("x") and len(text) <= 33 and _PACE_NUMBER.match(text[1:]):
        try:
            factor = Fraction(text[1:])
        except ZeroDivisionError:
            factor = Fraction(0)
        if factor > 0:
            return _Pace("scaled", factor)
    raise CloneUsageError(
        f"pace is max, realtime, xN (N a plain number above zero, such as x3600 or x0.5) or live: "
        f"{text[:40]!r}"
    )


def parse_instant(text: str) -> int:
    """An ISO 8601 date or UTC instant as milliseconds since the epoch, for ``--until``."""
    try:
        if len(text) == 10:
            moment = datetime.fromisoformat(text).replace(tzinfo=timezone.utc)
        else:
            moment = datetime.fromisoformat(text.replace("Z", "+00:00"))
            if moment.tzinfo is None:
                moment = moment.replace(tzinfo=timezone.utc)
    except ValueError:
        raise CloneUsageError(f"--until is an ISO 8601 date or UTC instant: {text!r}") from None
    return (
        int(moment.timestamp() * 1000)
        if moment.microsecond == 0
        else round(moment.timestamp() * 1000)
    )


# -- the world a clone steps ---------------------------------------------------------------------


def _ms_of(record: int, kind: LogicalKind) -> int:
    return record * DAY_MS if kind is LogicalKind.DATE else record


def _tick_text(tick_ms: int) -> str:
    """A tick length as an ISO 8601 duration: ``P1D``, ``PT6H``, ``P1DT12H``, as ``--tick`` takes it.

    A part of a second, which the library takes and ``--tick`` does not, is a decimal fraction of
    the seconds (``PT0.5S``, ``P1DT0.001S``), so the text always gives the tick the head was made with.
    """
    days, rest = divmod(tick_ms, DAY_MS)
    hours, rest = divmod(rest, 3_600_000)
    minutes, rest = divmod(rest, 60_000)
    seconds, millis = divmod(rest, 1000)
    second_text = f"{seconds}.{millis:03d}".rstrip("0") if millis else str(seconds)
    clock = "".join(
        f"{count}{unit}"
        for count, unit in ((hours, "H"), (minutes, "M"), (second_text, "S"))
        if count not in (0, "0")
    )
    return "P" + (f"{days}D" if days else "") + (f"T{clock}" if clock else "")


def _leaf_digest(leaf: bytes) -> str:
    return "sha256:" + sha256_hex(leaf)


def steps_between(before: EntityCursor, after: EntityCursor) -> int:
    """The steps an entity took from the cursor *before* to the cursor *after*.

    A change takes the version on one, and the end step, which leaves the version where it is,
    sets ``ended``: so the steps are the versions gone by and one more for an end. A new entity's
    arrival, which leaves the version at 0, is a step too.
    """
    ends = 1 if after.ended and not before.ended else 0
    arrives = 1 if before.arriving and not after.arriving else 0
    return (after.version - before.version) + ends + arrives


def check_change_reach(
    reach: Optional[Reach], instant: int, *, chain_kind: LogicalKind, emit: str
) -> None:
    """Refuse (``FLX-3403``) a change at *instant*, in the chain's unit, that is past the reach."""
    check_reach(reach, instant, kind=chain_kind, emit=emit, what="a change")


def check_record_reach(
    reach: Optional[Reach], record: int, *, date_kind: LogicalKind, emit: str
) -> None:
    """Refuse (``FLX-3403``) a record at *record*, in the date column's unit, past the reach."""
    check_reach(reach, record, kind=date_kind, emit=emit, what="a record")


def _lookahead_end(cont: Continuation, date_kind: LogicalKind, end_ms: int) -> int:
    """The latest step start, in the chain's unit, one :func:`advance_events` call reads for a tick ending at *end_ms*."""
    if cont.kind is LogicalKind.DATE:
        return end_ms // DAY_MS + (1 if cont.day_before else 0)
    if date_kind is LogicalKind.DATE:
        return (end_ms // DAY_MS + 1) * DAY_MS - 1
    return end_ms


def lookahead_units(cont: Continuation, date_kind: LogicalKind, tick_ms: int, g_ms: int) -> int:
    """The span, in the chain's unit, one :func:`advance_events` call reaches past the tick before it.

    This is what the step-rate pre-check (:func:`~flux_engine.clone.continuation.check_step_rate`)
    reads, and not the tick. A call of tick ``k`` takes the steps that start after the last
    lookahead end and by the one of ``G + k * tick``, so the first call covers the time from ``G``
    to the lookahead end of ``G + tick`` and a later call the difference of two lookahead ends.
    Both are worked out exactly from *g_ms* and *tick_ms*; the later ones are widest where the
    tick's end falls just short of a day boundary, and they are ``ceil(tick / day)`` days at most:

    * a DATE chain counts days (the first call, one more under ``dayBefore``);
    * a TIMESTAMP chain under a DATE column counts the whole days the lookahead reaches the end
      of, so a tick from an unaligned ``G`` can cover up to one day more than the tick;
    * a TIMESTAMP chain under a TIMESTAMP column counts the tick itself.
    """
    through = _lookahead_end
    if cont.kind is LogicalKind.DATE:
        first = through(cont, date_kind, g_ms + tick_ms) - g_ms // DAY_MS
        later = -(-tick_ms // DAY_MS)
    elif date_kind is LogicalKind.DATE:
        first = through(cont, date_kind, g_ms + tick_ms) - g_ms
        later = -(-tick_ms // DAY_MS) * DAY_MS
    else:
        first = later = tick_ms
    return max(1, first, later)


def _widest_call(stream: EventStream, tick_ms: int) -> int:
    """The most units one call of a later tick reads: the tick, and what the longest lag held back.

    An event whose record is past the tick waits, and its entity takes no further step until the tick
    that record falls in. That call then reads from the event on, which is at most the longest lag
    before the tick. A chain or a record in days makes it whole days: the event's day and the day the
    call reads to are the same distance apart as the ticks' ends, plus the lag.
    """
    days = stream.date_kind is LogicalKind.DATE
    reach = tick_ms + stream.longest_lag * (DAY_MS if days else 1)
    if stream.history.kind is LogicalKind.TIMESTAMP and not days:
        return reach
    return -(-reach // DAY_MS) * stream.history.day


def _tick_in_units(cont: Continuation, tick_ms: int) -> Tuple[int, int]:
    """A tick in the chain's unit, and the most units a call's window can exceed it by.

    A DATE chain counts whole days (a call covers one more under ``dayBefore``) and a TIMESTAMP
    chain milliseconds (a call under a DATE column covers up to a day more than the tick).
    """
    if cont.kind is LogicalKind.DATE:
        return max(1, -(-tick_ms // DAY_MS)), 1 if cont.day_before else 0
    return tick_ms, DAY_MS


class _Stream:
    """One events emit of a continued history, and what it needs to write a tick of it.

    The emit has passed :func:`~flux_engine.clone.plan_lines.check_continuation`, the check ``plan``
    makes too, so what it refuses of the emit's columns and key is not repeated here.
    """

    def __init__(
        self,
        result: Any,
        held: CheckedStream,
        states: Sequence[EntityAtHorizon],
        reach: Optional[Reach] = None,
    ) -> None:
        assert held.history is not None
        cont, entry, outcome = held.history.cont, held.entry, held.outcome
        self.expose_id = nfc(entry.emit)
        self.entry = entry
        self.cont = cont
        self.outcome = outcome
        self.root = result.root
        plan: GeneratorPlan = outcome.plan
        self.plan = plan
        projection = plan.projection
        assert projection is not None
        self.projection = projection
        self.history_plan: GeneratorPlan = projection.history
        self.chain = chain_of(self.history_plan, self.root)
        #: The history emit's own outcome: its contract and extension, which a verifier reads.
        self.history_outcome = held.history.outcome
        self.names = [column.column.name for column in plan.columns]
        self.kinds = {
            column.column.name: column.column.logical_type.kind for column in plan.columns
        }
        self.date_kind = self.kinds[entry.date]
        self.position = {
            column.column.name: index for index, column in enumerate(self.history_plan.columns)
        }
        self.tracked = [tracked.column for tracked in cont.entry.tracked]
        self.stream: EventStream = event_stream(cont, entry, date_kind=self.date_kind)
        self.genesis_rows = int(outcome.result.rows)
        self.rule = held.rule
        self.reach = reach
        self.states = {state.entity: state for state in states}
        self.cursors: Dict[int, EventCursor] = {
            state.entity: start_events(self.stream, start_cursor(cont, state)) for state in states
        }
        self.pending: Dict[int, ContinuedEvent] = {}
        # The cursor each pending event was taken from: a checkpoint holds it, and a resume takes
        # the event again from it (the same event, the same cursor after, the same steps counted).
        self.waiting_from: Dict[int, EventCursor] = {}
        self.carried: Dict[int, List[Any]] = {}
        #: The history's new entities (``None`` for a history that gains none), shared by its streams,
        #: how many of them this stream has taken up, and each one's arrival by entity.
        self.arrivals: Optional[Arrivals] = held.history.arrivals
        self.arrived: Dict[int, Arrival] = {}
        self.arrival_rows: Optional[ArrivalRows] = None
        if self.arrivals is not None:
            assert held.history.entity_key is not None
            self.arrival_rows = ArrivalRows(
                self.arrivals, self.history_plan, self.root, held.history.entity_key
            )
        self.placed = 0
        #: Called for each step an entity takes (see :func:`advance_events`); a verifier sets it.
        self.observe: Optional[
            Callable[[Step, Tuple[str, ...], Optional[ContinuedEvent]], None]
        ] = None

    # -- stepping --

    def _through(self, end_ms: int) -> int:
        """The latest step start, in the chain's unit, whose record could still fall by *end_ms*.

        A DATE chain with ``dayBefore`` reaches one day on, for an end whose instant is its start
        less a day. A TIMESTAMP chain under a DATE column reaches the end of the day, since a record
        is its day's midnight. A step taken past *end_ms* is held until its record's tick.
        """
        return _lookahead_end(self.cont, self.date_kind, end_ms)

    def latest_end(self, until: int) -> int:
        """The latest tick end, in milliseconds, at or before *until* whose lookahead is still by *until*.

        Under a TIMESTAMP chain with a DATE column the lookahead of a tick reaches the end of the
        day it ends in, so a reach in the middle of a day holds the ticks of the days before it.
        """
        if self.cont.kind is LogicalKind.TIMESTAMP and self.date_kind is LogicalKind.DATE:
            return ((until + 1) // DAY_MS) * DAY_MS - 1
        return until

    def arrivals_by(self, end_ms: int, first: int = 0) -> List[Arrival]:
        """The new entities a tick ending at *end_ms* has taken up or takes up, from the *first* on, in the order they come."""
        if self.arrivals is None:
            return []
        through = self._through(end_ms)
        self.arrivals.draw_through(through)
        accepted = self.arrivals.accepted
        return accepted[first : bisect_right(accepted, through, key=lambda held: held.start)]

    def take_up(self, end_ms: int) -> None:
        """Give each entity that comes by the tick's lookahead a cursor, before its first step."""
        if self.arrivals is None:
            return
        assert self.arrival_rows is not None
        for arrival in self.arrivals_by(end_ms, len(self.arrived)):
            self.arrival_rows.hold_key(arrival)
            cursor = self.arrivals.cursor(arrival)
            self.arrived[cursor.entity] = arrival
            self.cursors[cursor.entity] = start_events(self.stream, cursor)

    def events_through(self, end_ms: int) -> List[ContinuedEvent]:
        """Every event of the stream recorded by *end_ms* that is not yet written, in record order.

        An entity takes at most ``MAX_STEPS_PER_TICK`` steps in one tick, counted across every call
        of :func:`advance_events` the tick makes for it (each call counts its own steps only). The
        lookahead takes steps past the tick, so a change and a record are checked against the reach
        when the event is written, which is when its record falls in the tick, and never as it is
        taken: an event held for a later tick is checked in that tick.
        """
        through = self._through(end_ms)
        emit, reach = self.cont.entry.emit, self.reach
        self.take_up(end_ms)
        found: List[ContinuedEvent] = []
        for entity in self.cursors:
            cursor = self.cursors[entity]
            first = cursor.steps
            held = self.pending.pop(entity, None)
            prior = self.waiting_from.pop(entity, cursor)
            while True:
                if held is None:
                    prior = cursor
                    held, cursor = advance_events(
                        self.stream, cursor, through=through, observe=self.observe
                    )
                    if steps_between(first, cursor.steps) > MAX_STEPS_PER_TICK:
                        raise refuse_steps(
                            emit,
                            entity,
                            through,
                            MAX_STEPS_PER_TICK,
                            sped_up=self.cont.law.speeds_up(DWELL),
                        )
                    if held is None:
                        break
                if _ms_of(held.record, self.date_kind) > end_ms:
                    self.pending[entity] = held
                    self.waiting_from[entity] = prior
                    break
                check_change_reach(reach, held.instant, chain_kind=self.cont.kind, emit=emit)
                check_record_reach(reach, held.record, date_kind=self.date_kind, emit=emit)
                found.append(held)
                held = None
            self.cursors[entity] = cursor
        found.sort(key=record_order)
        return found

    # -- rows --

    def _carry(self, entity: int) -> List[Any]:
        found = self.carried.get(entity)
        if found is None and entity in self.arrived:
            assert self.arrival_rows is not None
            found = self.arrival_rows.row(self.arrived[entity])
            self.carried[entity] = found
        if found is None:
            versions = self.chain.versions
            row = int(versions.offsets[entity]) + int(versions.counts[entity]) - 1
            found = list(generate_row_slice(self.history_plan, row, row + 1, root=self.root)[0])
            self.carried[entity] = found
        return found

    def _version_row(self, entity: int, levels: Optional[Sequence[str]]) -> Optional[List[Any]]:
        if levels is None:
            return None
        row = list(self._carry(entity))
        for place, name in enumerate(self.tracked):
            row[self.position[name]] = levels[place]
        return row

    def rows_of(self, events: Sequence[ContinuedEvent]) -> Tuple[Tuple[Any, ...], ...]:
        """The rows of *events*, the first at row ``N + placed``, before the stream's framing."""
        if not events:
            return ()
        entry, plan, cont = self.entry, self.plan, self.cont
        first = self.genesis_rows + self.placed
        before_map, after_map = dict(entry.before), dict(entry.after)
        end = cont.entry.end
        about: List[List[Any]] = []
        befores: List[Optional[List[Any]]] = []
        afters: List[Optional[List[Any]]] = []
        for event in events:
            if event.op == "d":
                last = self._version_row(event.entity, event.before)
                assert last is not None
                # A d is about the version the entity ends in, and its before image is the version
                # it leaves: under finalVersion the end entry's value is set on the final version
                # only (genesis reads `before` at the row before), never on the one before it.
                final = list(last)
                if end is not None and end.mode == "finalVersion" and end.column in self.position:
                    final[self.position[end.column]] = end.value
                about.append(final)
                befores.append(last)
                afters.append(None)
            else:
                made = self._version_row(event.entity, event.after)
                assert made is not None
                about.append(made)
                befores.append(self._version_row(event.entity, event.before))
                afters.append(made)
        positions = self.position
        free = [
            name
            for name in self.names
            if name
            not in (
                entry.op,
                entry.at,
                entry.date,
                entry.type_column,
                *before_map,
                *after_map,
                *positions,
            )
        ]
        own_plan = dataclasses.replace(plan, projection=None)
        own: Sequence[Tuple[Any, ...]] = ()
        if free or self.projection.held:
            held = held_levels(
                own_plan,
                {name: [row[positions[name]] for row in about] for name in self.projection.held},
                self.projection.fallback,
            )
            own = cells_before_rules(
                own_plan, first, first + len(events), root=self.root, held=held
            )
        texts = dict(entry.type_values)
        columns: List[List[Any]] = []
        for index, name in enumerate(self.names):
            if name == entry.op:
                columns.append([event.op for event in events])
            elif name in (entry.at, entry.date):
                kind = self.kinds[name]
                if name == entry.date:
                    columns.append([unit_value(kind, event.record) for event in events])
                else:
                    columns.append(
                        [
                            unit_value(kind, convert_unit(event.instant, cont.kind, kind))
                            for event in events
                        ]
                    )
            elif name == entry.type_column:
                found = []
                for event in events:
                    if event.word not in texts:
                        raise refuse(
                            self.expose_id,
                            "type.values",
                            f"has no text for {event.word!r}",
                        )
                    found.append(texts[event.word])
                columns.append(found)
            elif name in before_map:
                at = positions[before_map[name]]
                columns.append([None if row is None else row[at] for row in befores])
            elif name in after_map:
                at = positions[after_map[name]]
                columns.append([None if row is None else row[at] for row in afters])
            elif name in positions:
                at = positions[name]
                columns.append([row[at] for row in about])
            else:
                columns.append([row[index] for row in own])
        rows = tuple(zip(*columns, strict=True))
        return with_rules(own_plan, rows, first, root=self.root)

    # -- entries --

    def retime(self) -> None:
        """Re-time each entity's open version under the law an entry has just set.

        The law holds from past the lookahead of the tick before (:meth:`_World.boundary`), so every
        step the stream has taken, written or waiting, starts before it and stays as it was. Only
        the change of each open version, drawn when the version started, is drawn again on its
        recorded quantile (:func:`~flux_engine.clone.continuation.retime`).
        """
        for entity, held in list(self.cursors.items()):
            moved = retime(self.cont, held.steps)
            if moved is not held.steps:
                self.cursors[entity] = EventCursor(moved, held.record)

    # -- checkpoints --

    def snapshot(self) -> Iterator[BodyLine]:
        """The stream's lines of a checkpoint, by entity: each entity's cursor, or the one its waiting event came from."""
        for entity in sorted(self.cursors):
            if entity in self.pending:
                cursor, waiting = self.waiting_from[entity], True
            else:
                cursor, waiting = self.cursors[entity], False
            yield BodyLine(self.expose_id, entity, cursor.as_document(stream=self.stream), waiting)

    def restore(self, lines: Sequence[BodyLine], placed: int, end_ms: int, tick: int) -> None:
        """Put the stream where a checkpoint at *tick* (ending at *end_ms*) says it stood.

        Every entity of the stream is named exactly once; each cursor is read as
        :meth:`EventCursor.from_document` reads it, bound to this continuation block, and must be of
        its own entity. A waiting event is taken again from its cursor with the tick's own
        lookahead, the most any call up to the tick reached, and must exist and fall past the tick:
        a checkpoint cannot make an event wait that the bundle does not, nor take one early. The
        entities are the recorded run's and the new ones the tick has taken up, which are drawn
        again here, and a new entity's cursor starts nowhere before the entity does.
        """
        # Genesis is written before any step, so nothing has been taken up at tick 0.
        base = 0 if self.arrivals is None else self.arrivals.entities
        arrived = {base + a.candidate: a for a in (self.arrivals_by(end_ms) if tick else [])}
        wanted = {*self.states, *arrived}
        named = [line.entity for line in lines]
        if set(named) != wanted or len(named) != len(wanted):
            raise _checkpoint_refused(tick, f"stream {self.expose_id} does not name its entities")
        cursors: Dict[int, EventCursor] = {}
        pending: Dict[int, ContinuedEvent] = {}
        waiting: Dict[int, EventCursor] = {}
        for line in lines:
            cursor = self._stored_cursor(line, arrived.get(line.entity), tick)
            if line.pending:
                held, after = advance_events(self.stream, cursor, through=self._through(end_ms))
                if held is None or _ms_of(held.record, self.date_kind) <= end_ms:
                    raise _checkpoint_refused(
                        tick,
                        f"stream {self.expose_id}, entity {line.entity}: no event waits past the tick",
                    )
                pending[line.entity], waiting[line.entity] = held, cursor
                cursors[line.entity] = after
            else:
                cursors[line.entity] = cursor
        self.arrived = arrived
        self.cursors = {entity: cursors[entity] for entity in (*self.states, *arrived)}
        self.pending, self.waiting_from = pending, waiting
        self.placed = placed

    def _stored_cursor(self, line: BodyLine, came: Optional[Arrival], tick: int) -> EventCursor:
        """The cursor of a checkpoint's *line*, held to its stream, its entity and the arrival the seed gives it."""
        try:
            cursor = EventCursor.from_document(line.cursor, stream=self.stream)
        except ValueError as error:
            raise _checkpoint_refused(
                tick, f"stream {self.expose_id}, entity {line.entity}: {error}"
            ) from None
        if cursor.steps.entity != line.entity:
            raise _checkpoint_refused(
                tick, f"stream {self.expose_id}: a cursor of another entity than its line's"
            )
        if not arrival_holds(self.arrivals, came, cursor.steps, line.pending):
            raise _checkpoint_refused(
                tick,
                f"stream {self.expose_id}, entity {line.entity}: its arrival is not the one "
                "the seed gives",
            )
        return cursor

    def tick_bytes(self, end_ms: int) -> bytes:
        events = self.events_through(end_ms)
        if not events:
            return b""
        # A row past the key's room is refused (FLX-3403) before any row is made or placed. The
        # keys themselves are made by rows_of, on the generator's key path at row N + p; the
        # rule's key of the tick's last row is the room check, and a test pins that it is the
        # row's key.
        continued_key(self.rule, self.placed + len(events) - 1)
        first = self.genesis_rows + self.placed
        # As genesis writes them: the plan's hidden columns, which come last, are left off.
        rows = written_rows(self.plan, self.rows_of(events))
        block, count = frame_block(rows, self.outcome.expose, first_row=first)
        self.placed += count
        return block


def _due_calls(world: "_World", tick: int) -> Optional[TickCalls]:
    """The calls due at *tick* that its leaf binds: ``None`` for a clone that asks no model.

    A model-assisted clone's every tick leaf binds its calls, an empty list on a tick none is due
    at, so a driver that answers anything but a :class:`TickCalls` is refused. The driver is lent
    the tick's kernel, through which what a model proposed reaches the entries log before any row of
    the tick is made (ADR 0044 section 4); a writer's kernel writes the log, a replay's never does.
    """
    driver = world.driver
    if driver is None:
        return None
    assert world.book is not None
    if world.judging is None:
        world.judging = JudgingBook(world.book)
    kernel = TickKernel(world.book, world.judging, world.streams, tick, world.entry_log)
    called = driver.before_tick(tick, kernel)
    if not isinstance(called, TickCalls):
        raise TypeError(
            "a cadence driver gives the calls due at a tick, none as an empty TickCalls"
        )
    kernel.finish()
    return called


def _outcomes_held(world: "_World", tick: int) -> int:
    """How many outcomes a model-assisted clone's index holds for calls due at or before *tick*."""
    return 0 if world.driver is None else world.driver.held_through(tick)


def _checkpoint_refused(tick: int, check: str) -> CheckpointError:
    return CheckpointError(f"the checkpoint of tick {tick}: {check}")


class _World:
    """Genesis of one recorded run, and the streams a clone of it steps."""

    def __init__(self) -> None:
        self.streams: List[_Stream] = []
        self.g_ms = 0
        self.tick_ms = 0
        self.reach: Optional[Reach] = None
        self.run_digest = ""
        self.plan_digest = ""
        self.input_digest = ""
        self.kernel = ""
        self.block_digest = ""
        self.history_emit = ""
        self.simulation_id = ""
        #: The entries log in memory, over the Simulation's ``spec.clone.open``.
        self.book: Optional[entries_mod.EntryBook] = None
        #: A model-assisted clone's skills (ADR 0044); ``None`` for every other clone.
        self.driver: Optional[CadenceDriver] = None
        #: The book its proposals are judged on while ticks the log has entries past are made again.
        self.judging: Optional[JudgingBook] = None
        #: The entries log a writer's model-assisted clone appends accepted proposals to; ``None``
        #: for a replay and while committed ticks are regenerated, which write nothing.
        self.entry_log: Optional[Path] = None

    def load_entries(self, lines: Sequence[bytes]) -> List[str]:
        """Read the stored entries log into the world's book; what does not hold in it, in words.

        The world stands at genesis: each entry takes effect when :meth:`step` reaches its tick,
        or when :meth:`restore` stands the world at a tick it is in force by.
        """
        assert self.book is not None
        self.judging = None
        return self.book.load(lines)

    def boundary(self, cont: Continuation, tick: int) -> int:
        """The first instant, in *cont*'s chain unit, the law an entry sets at *tick* holds from.

        One past the latest step start the tick before could take: the lookahead of every stream
        that reads *cont*, at the end of tick ``tick - 1`` (at ``G`` for tick 1). A stream takes steps
        past the end of a tick to find the events recorded in it, so a law that held from the tick's
        own start would meet steps already taken under the old one.
        """
        end = self.g_ms + (tick - 1) * self.tick_ms
        return 1 + max(stream._through(end) for stream in self.streams if stream.cont is cont)

    def spans(self, cont: Continuation, tick: int) -> List[Tuple[int, int]]:
        """What one call can read once an entry sets the law from *tick*: units before it holds, and after.

        A call of a later tick reads at most :func:`_widest_call`, under laws that each fit it. No
        record falls before ``G+``, so the first tick that reaches it reads every step since ``G``.
        An entry given by then holds from one instant, whichever of those ticks it is given in, and
        the units before it run at the bundle's rate.
        """
        found: List[Tuple[int, int]] = []
        for held in self.streams:
            if held.cont is not cont:
                continue
            found.append((0, _widest_call(held.stream, self.tick_ms)))
            first = _ms_of(held.stream.first_record, held.date_kind) - self.g_ms
            opens = max(1, -(-first // self.tick_ms))
            if tick <= opens:
                start = self.boundary(cont, tick) - 1
                end = held._through(self.g_ms + opens * self.tick_ms)
                found.append((max(0, start - cont.horizon), end - start))
        return found

    def entries_through(self, tick: int) -> int:
        """How many entries are in force by *tick*."""
        return 0 if self.book is None else self.book.count_through(tick)

    def arrival_cursor(self, tick: int) -> int:
        """How many candidates for a new entity, kept or not, come by the end of *tick*, over every history.

        It reads the seed and the tick's end alone, so it is 0 for a clone with no ``arrivals`` and
        at genesis, and a checkpoint that states another number is not of this clone.
        """
        if tick == 0:
            return 0
        end = self.g_ms + tick * self.tick_ms
        sources = {id(s.arrivals): s.arrivals for s in self.streams if s.arrivals is not None}
        return sum(source.count_through(end) for source in sources.values())

    def entities_by(self, tick: int) -> int:
        """How many entities the streams hold a cursor for at *tick*, one for each stream and entity."""
        end = self.g_ms + tick * self.tick_ms
        return sum(
            len(stream.states) + (len(stream.arrivals_by(end)) if tick else 0)
            for stream in self.streams
        )

    def last_tick(self) -> Optional[int]:
        """The last tick whose whole lookahead is by the reach; ``None`` for no reach."""
        if self.reach is None:
            return None
        until = min(stream.latest_end(self.reach.until) for stream in self.streams)
        return tick_through(self.g_ms, self.tick_ms, until)

    def step(self, k: int) -> Tuple[Dict[str, bytes], bytes]:
        """Tick *k*'s stream bytes and its leaf; the tick is the next one this world has not made.

        The reach is checked on each change and record as it is written, not on the end of the tick:
        a tick that ends past the reach is refused only when a change or a record does.
        """
        _, end = tick_bounds(self.g_ms, self.tick_ms, k)
        # The calls due are stored and synced before any row of the tick is made (ADR 0044 s. 4).
        called = _due_calls(self, k)
        bound: Optional[str] = None
        if self.book is not None and self.book.at_tick(k):
            # An entry takes effect at its tick: the law is set from past the last tick's
            # lookahead, and each open version is re-timed on its recorded quantile.
            self.book.compile(k)
            for stream in self.streams:
                stream.retime()
            bound = self.book.digest_at(k)
        data = {stream.expose_id: stream.tick_bytes(end) for stream in self.streams}
        # Counted at every tick, not only at a checkpoint, so no candidate behind the tick is held.
        self.arrival_cursor(k)
        parts = {name: StreamTick.of(content) for name, content in data.items()}
        return data, leaf_mod.tick_leaf(k, parts, bound, called)

    def snapshot(self) -> Iterator[BodyLine]:
        """Every stream's lines, sorted by stream then entity, made one at a time."""
        for stream in sorted(self.streams, key=lambda held: held.expose_id):
            yield from stream.snapshot()

    def rows(self) -> Dict[str, int]:
        return {stream.expose_id: stream.placed for stream in self.streams}

    def restore(self, rows: Mapping[str, int], lines: Sequence[BodyLine], tick: int) -> None:
        if self.book is not None and tick > 0:
            # The cursors of the body stand under the law in force by this tick.
            self.book.compile(tick)
        end = self.g_ms if tick == 0 else tick_bounds(self.g_ms, self.tick_ms, tick)[1]
        by_stream: Dict[str, List[BodyLine]] = {stream.expose_id: [] for stream in self.streams}
        for line in lines:
            by_stream[line.stream].append(line)
        for stream in self.streams:
            stream.restore(by_stream[stream.expose_id], int(rows[stream.expose_id]), end, tick)


def _genesis(
    bundle_dir: Union[str, Path],
    *,
    run_id: str,
    state_dir: Union[str, Path, None],
    simulation_id: Optional[str],
    zone: Optional[str],
    tick_ms: int,
) -> _World:
    """The recorded run's world: its bindings checked, its execution regenerated, its streams built."""
    from flux_engine.stages.apply import apply as run_apply
    from flux_engine.stages.apply import (
        copy_privacy_receipt,
        load_recorded_plan,
        plan_kernel,
        require_run_digest_binds_plan,
    )
    from flux_engine.stages.errors import FLX_2110, InputDigestMoved
    from flux_engine.stages.verify import recompute_input_digest

    state = Path(state_dir) if state_dir is not None else Path(".flux")
    layout = RunLayout.for_state_dir(state, run_id)
    layout.require_real_dirs()
    plan_document = load_recorded_plan(layout)
    if "clone" in plan_document:
        raise FluxError(
            FLX_3407,
            f"run {run_id!r} is a clone export, a record of a clone as of a tick, not a recorded "
            "run a clone can start from: start a clone from the run it was made from, check the "
            "export with `fluxsim verify`, or replay its clone with `fluxsim clone replay`",
        )
    kernel = plan_kernel(plan_document)
    current = recompute_input_digest(bundle_dir, kernel=kernel)
    if current != plan_document["inputDigest"]:
        raise InputDigestMoved(planned=str(plan_document["inputDigest"]), current=current)
    run_digest_document = read_json_object(
        layout.run_digest_path, code=FLX_2110, remedy=RUN_FILE_REMEDY
    )
    require_run_digest_binds_plan(layout, plan_document, run_digest_document)
    run_digest = digest_of_document(run_digest_document, subject="runDigest").value

    # The scratch directory is locked while it is used and swept by a later command if this one
    # is killed before it removes it (clone/scratch.py).
    with scratch_directory() as scratch:
        copy = RunLayout.for_state_dir(scratch, run_id).ensure()
        write_bytes_atomic(copy.plan_path, read_bytes_nofollow(layout.plan_path))
        copy_privacy_receipt(layout, copy)
        applied = run_apply(
            bundle_dir,
            run_id=run_id,
            simulation_id=simulation_id,
            state_dir=scratch,
            zone=zone,
            auto_plan=False,
            use_stage=False,
        )
        if not applied.success:
            raise FluxError(
                _code_of(applied.error_code), applied.stderr or "the recorded run did not generate"
            )
        regenerated = applied.artifacts["run_digest"]
        if regenerated != run_digest:
            raise FluxError(
                FLX_3407,
                f"tick 0: the recorded run's digest is {run_digest} and generating it again gives "
                f"{regenerated}; a clone starts from a run that replays",
            )
        result = applied.artifacts["pipeline"]

    world = _World()
    world.run_digest = run_digest
    world.plan_digest = str(plan_document["planDigest"])
    world.input_digest = str(plan_document["inputDigest"])
    world.kernel = kernel.version
    world.tick_ms = tick_ms
    _build(world, result, tick_ms)
    return world


def _code_of(code: Optional[str]) -> Any:
    from flux_engine.core.errors import get

    return get(code or "FLX-2101")


def _build(world: _World, result: Any, tick_ms: int) -> None:
    checked = check_continuation(result)
    if checked is None or checked.block is None:
        raise refuse(
            result.cast.simulation_id,
            "continuation",
            "the bundle declares no continuation block, so there is nothing to clone: add "
            "extensions['com.agentics.flux/1'].continuation.histories",
        )
    world.block_digest = checked.block.digest()
    world.simulation_id = str(result.cast.simulation_id)
    world.g_ms = checked.g_ms
    world.history_emit = sorted(nfc(held.rule.emit) for held in checked.histories)[0]
    world.reach = checked.reach
    # The pre-check reads the span one advance of a stream reaches past the tick before it, which its date
    # column, the chain's day-before and G set, not the tick alone.
    units: Dict[str, int] = {}
    for held in checked.streams:
        assert held.history is not None
        emit = nfc(held.history.rule.emit)
        kind = held.outcome.plan.column_plan(held.entry.date).column.logical_type.kind
        span = lookahead_units(held.history.cont, kind, tick_ms, checked.g_ms)
        units[emit] = max(units.get(emit, 1), span)
    states: Dict[str, List[EntityAtHorizon]] = {}
    for history in checked.histories:
        emit = nfc(history.rule.emit)
        tick, widening = _tick_in_units(history.cont, tick_ms)
        check_step_rate(history.cont, units.get(emit, 1), tick_units=tick, widening=widening)
        if history.arrivals is not None:
            check_arrival_rate(history.arrivals, units.get(emit, 1))
        chain = chain_of(history.outcome.plan, result.root)
        states[emit] = list(horizon_states(history.cont, chain))
    for held in checked.streams:
        assert held.history is not None
        world.streams.append(
            _Stream(result, held, states[nfc(held.history.rule.emit)], world.reach)
        )
    continuations: List[Any] = []
    for stream in world.streams:
        if all(stream.cont is not seen for seen in continuations):
            continuations.append(stream.cont)
    world.book = entries_mod.EntryBook.build(
        result.cast.simulation, continuations, boundary=world.boundary, spans=world.spans
    )


# -- the directory --------------------------------------------------------------------------------


def _reach_document(reach: Optional[Reach]) -> Optional[Dict[str, Any]]:
    if reach is None:
        return None
    return {"until": str(reach.until), "emit": reach.emit, "column": reach.column}


@contextlib.contextmanager
def _signals(stop: threading.Event) -> Iterator[None]:
    """SIGINT and SIGTERM set *stop* for the run's duration; the previous handlers come back."""
    if threading.current_thread() is not threading.main_thread():
        yield
        return
    previous: Dict[int, Any] = {}

    def handler(_number: int, _frame: Any) -> None:
        stop.set()

    names = ["SIGINT"] + (["SIGTERM"] if hasattr(signal, "SIGTERM") else [])
    try:
        for name in names:
            number = getattr(signal, name)
            previous[number] = signal.signal(number, handler)
        yield
    finally:
        for number, old in previous.items():
            signal.signal(number, old)


def _rows_of(directory: CloneDirectory) -> Dict[str, int]:
    totals = {name: 0 for name in directory.manifest["streams"]}
    for tick in range(1, directory.committed_tick() + 1):
        for name, part in directory.segment_manifest(tick)["streams"].items():
            totals[name] += part.rows
    return totals


class _Checkpoints:
    """Writes a clone's checkpoints on their cadence, and at a stop, through one writer handle."""

    def __init__(
        self,
        world: _World,
        directory: CloneDirectory,
        clock: WallClock,
        entries: Sequence[ReceiptEntry],
    ) -> None:
        self.world = world
        self.directory = directory
        self.clock = clock
        self.entries = list(entries)
        self.last_tick = self.entries[-1].tick if self.entries else -1
        self.last_wall = clock.monotonic()
        #: Why checkpoints are off for this run (a body above the ceiling), or ``None``.
        self.off: Optional[str] = None
        #: Why the store was not pruned (a kept header that does not read), or ``None``.
        self.unpruned: Optional[str] = None

    def due(self) -> bool:
        if self.off is not None:
            return False
        tick = self.directory.committed_tick()
        if tick - self.last_tick >= checkpoint_mod.EVERY_TICKS:
            return True
        return self.clock.monotonic() - self.last_wall >= checkpoint_mod.EVERY_SECONDS

    def body(self) -> Optional[bytes]:
        """The plain body of the world as it stands, or ``None`` when it would pass the ceiling."""
        plain = checkpoint_mod.encode_body(
            self.world.snapshot(), limit=checkpoint_mod.PLAIN_CEILING
        )
        if plain is None or checkpoint_mod.over_ceiling(plain):
            return None
        return plain

    def write(
        self,
        tick: Optional[int] = None,
        *,
        plain: Optional[bytes] = None,
        rows: Optional[Mapping[str, int]] = None,
    ) -> None:
        """A checkpoint of the world at *tick* (the committed tick by default): body, header, receipt, prune.

        The world must stand at *tick*, unless *plain* and *rows* give the body and the row counts
        it had there: a resume from genesis takes them before it regenerates a tick, and writes
        the genesis checkpoint once every tick has been checked.
        """
        directory, world = self.directory, self.world
        tick = directory.committed_tick() if tick is None else tick
        if self.off is not None:
            return
        leaves = directory.leaves()[: tick + 1]
        if plain is None:
            plain, rows = self.body(), world.rows()
        if plain is None:
            # A checkpoint is a cache: the run goes on without one, and says so in its report.
            self.off = f"checkpoints are off from tick {tick}: the body would be above the ceiling of 1 GiB"
            return
        entry = checkpoint_mod.write_checkpoint(
            directory.checkpoint_store,
            tick=tick,
            head=leaf_mod.head(leaves),
            kernel=world.kernel,
            plan_digest=world.plan_digest,
            clone_id=directory.clone_id,
            rows=rows if rows is not None else world.rows(),
            tree_edge=["sha256:" + node.hex() for node in tree.edge_of(leaves)],
            plain=plain,
            entries=world.entries_through(tick),
            outcomes=_outcomes_held(world, tick),
            arrival_cursor=world.arrival_cursor(tick),
        )
        entries = checkpoint_mod.kept([item for item in self.entries if item.tick < tick] + [entry])
        directory.write_receipt(checkpoint_mod.encode_receipt(entries))
        self.entries = entries
        self._prune()
        self.last_tick = tick
        self.last_wall = self.clock.monotonic()

    def _prune(self) -> None:
        """Remove every blob of the store that the receipt on disk does not cite, or nothing at all.

        Fails closed: the receipt is read back from disk, and when it, or any header it keeps,
        cannot be read, nothing is deleted. The store's own prune stays under the store's root and
        follows no link.
        """
        directory = self.directory
        try:
            on_disk = _receipt_entries(directory)
        except CheckpointError:
            self.unpruned = (
                "the store is not pruned: the receipt just written does not read back; resume "
                "--from genesis starts the checkpoints again"
            )
            return
        if not on_disk:
            return
        cited, why = checkpoint_mod.cited_blobs(
            directory.checkpoint_store, on_disk, streams=list(directory.manifest["streams"])
        )
        if cited is None:
            self.unpruned = (
                f"the store is not pruned while {why}; resume --from genesis starts the "
                "checkpoints again"
            )
            return
        from flux_engine.store.blobs import prune_blobs

        try:
            prune_blobs(directory.checkpoint_store, cited)
        except FluxError:
            # A store the prune refuses (a directory among the blobs) keeps what it holds; the
            # checkpoint just written stands, and the run goes on.
            self.unpruned = "the store is not pruned: it holds a directory among its blobs"
            return
        self.unpruned = None

    def reset(self) -> None:
        """Start the checkpoints again: the receipt removed, then every blob of the store.

        For a resume from genesis, which trusts nothing the directory holds, and for a clone that
        has no receipt. A store the prune would refuse is refused first (``FLX-3802``, naming the
        store), before anything is removed, so the receipt and the checkpoints stay as they were.
        Then the receipt goes, so a crash part way leaves a clone with no receipt, which the next
        resume starts again the same way, and then the blobs.
        """
        directory = self.directory
        from flux_engine.store.blobs import prune_blobs

        store = directory.checkpoint_store
        if os.path.lexists(store):
            prune_blobs(store, [], dry_run=True)
        directory.remove_receipt()
        if os.path.lexists(store):
            prune_blobs(store, [])
        self.entries = []
        self.last_tick = -1

    def notes(self) -> Tuple[str, ...]:
        return tuple(note for note in (self.off, self.unpruned) if note is not None)

    def at_stop(self) -> None:
        if self.directory.committed_tick() != self.last_tick:
            self.write()


def _receipt_entries(directory: CloneDirectory) -> Optional[List[ReceiptEntry]]:
    data = directory.read_receipt()
    return None if data is None else checkpoint_mod.decode_receipt(data)


def _rows_through(directory: CloneDirectory, tick: int) -> Dict[str, int]:
    totals = {name: 0 for name in directory.manifest["streams"]}
    for k in range(1, tick + 1):
        for name, part in directory.segment_manifest(k)["streams"].items():
            totals[name] += part.rows
    return totals


def _require_entry_leaves(world: _World, leaves: Sequence[bytes], tick: int) -> None:
    """Each tick up to *tick* an entry takes effect at binds the digest of the log's entries there, in its stored leaf.

    The stored leaves through *tick* are the ones the receipt's head and the checkpoint's edge
    give, so an entry of the log that was changed after it was bound no longer matches its leaf.
    """
    book = world.book
    if book is None:
        return
    for entry_tick in sorted({entry.from_tick for entry in book.through(tick)}):
        try:
            stored = leaf_mod.read_leaf(leaves[entry_tick]).get("entries")
        except leaf_mod.LeafError as error:
            raise _checkpoint_refused(
                tick, f"the leaf of tick {entry_tick} is not a leaf: {error}"
            ) from error
        if stored != book.digest_at(entry_tick):
            raise _checkpoint_refused(
                tick,
                f"the leaf of tick {entry_tick} binds other entries than the log holds there",
            )


def _restore_latest(
    world: _World,
    directory: CloneDirectory,
    entries: Optional[Sequence[ReceiptEntry]],
    *,
    limit: Optional[int] = None,
) -> Optional[int]:
    """Restore *world* from the latest kept checkpoint that holds; its tick, or ``None`` for none.

    ``None`` when the clone has no receipt or every checkpoint it keeps is of a format this
    engine does not read: the caller regenerates from genesis. Any other checkpoint that does not
    hold is refused (``FLX-3409``) rather than passed over, so a damaged or forged checkpoint is
    said, and ``--from genesis`` is the way past it.

    With *limit* the world is restored for a check of the ticks after the checkpoint, not for a
    resume: only a checkpoint at or before *limit* counts, genesis is never restored (the caller
    regenerates from it), a receipt entry past the last tick this handle loaded is passed over (a
    live writer has committed since), and the checkpoint's row counts are not compared with the
    segments of every earlier tick. Nothing but the header and the receipt binds a count: one that
    is not the stream's moves the keys of every later row of a stream that keys by its row number,
    which the check regenerates and compares, so it shows as a tail that does not hold. Each entry
    in force by the checkpoint is held to the digest its own leaf binds, since the check does not
    regenerate that tick.
    """
    if not entries:
        return None
    committed = directory.committed_tick()
    if limit is not None:
        entries = [entry for entry in entries if entry.tick <= committed]
        if not entries:
            return None
    if entries[-1].tick > committed:
        raise CheckpointError(
            f"the checkpoint receipt records tick {entries[-1].tick}, after the last committed "
            f"tick {committed}: the directory was restored from an older copy or edited"
        )
    leaves = directory.leaves()
    streams = list(directory.manifest["streams"])
    for entry in reversed(entries):
        tick = entry.tick
        if limit is not None and tick > limit:
            continue
        if limit is not None and tick == 0:
            return None
        recorded = leaf_mod.head(leaves[: tick + 1])
        if entry.head != recorded:
            raise _checkpoint_refused(tick, "the receipt's head is not the recorded leaves' head")
        try:
            header = checkpoint_mod.read_header(directory.checkpoint_store, entry, streams=streams)
        except UnknownCheckpoint:
            continue
        # Every cheap check before the body is opened: a header that does not hold costs no
        # inflation and no line.
        wanted = {
            "kernel": (header.kernel, world.kernel),
            "clone id": (header.clone_id, directory.clone_id),
            "plan digest": (header.plan_digest, world.plan_digest),
        }
        for what, (held, own) in wanted.items():
            if held != own:
                raise _checkpoint_refused(tick, f"it is of another {what} than this clone's")
        edge = [bytes.fromhex(item[len("sha256:") :]) for item in header.tree_edge]
        if "sha256:" + tree.edge_root(edge, tick + 1).hex() != recorded:
            raise _checkpoint_refused(tick, "its tree edge does not give the recorded head")
        if limit is None and dict(header.rows) != _rows_through(directory, tick):
            raise _checkpoint_refused(tick, "its row counts are not the segments' counts")
        if header.entries != world.entries_through(tick):
            raise _checkpoint_refused(
                tick, "its count of entries is not the count the entries log has in force by it"
            )
        if header.arrival_cursor != world.arrival_cursor(tick):
            raise _checkpoint_refused(
                tick, "its arrivalCursor is not the count of candidates the seed gives by it"
            )
        if header.outcomes > _outcomes_held(world, tick):
            raise _checkpoint_refused(
                tick, "the outcome index holds fewer outcomes than the checkpoint states it held"
            )
        if limit is not None:
            _require_entry_leaves(world, leaves, tick)
        lines = checkpoint_mod.read_body(
            directory.checkpoint_store,
            header,
            streams=streams,
            entities=world.entities_by(tick),
        )
        world.restore(header.rows, lines, tick)
        return tick
    return None


@dataclass(frozen=True)
class _Drive:
    """How one drive is steered and relayed: its stop, its pace, its clock and where ticks go.

    *target* is the last tick to make (``None`` runs to the reach, a stop request or a signal),
    *behind_fail* turns a whole tick of lateness into a refusal, *channel* is the writer's control
    channel (``None`` where there is none) and *relay* receives each tick once it is committed.
    """

    target: Optional[int]
    pace: _Pace
    pace_text: str
    behind_fail: bool
    clock: WallClock
    stop: threading.Event
    channel: Optional[Any] = None
    relay: Optional[Relay] = None


class _Steer:
    """What a clone's control file changes in one drive: the pace, its anchor, a pause and a stop.

    With no channel (Windows, or a directory whose ``live.json`` cannot be written) it only holds
    the pace and its anchor. A pause writes a checkpoint, then waits with the directory's lock held;
    a resume and a new pace set the anchor again, as a start does, so the ticks that follow are not
    counted late and ``--behind fail`` does not fire on them. Nothing here is in a digest.
    """

    def __init__(
        self,
        world: "_World",
        directory: CloneDirectory,
        checkpoints: "_Checkpoints",
        options: _Drive,
    ) -> None:
        self.world = world
        self.directory = directory
        self.channel = options.channel
        self.clock = options.clock
        self.stop = options.stop
        self.checkpoints = checkpoints
        self.behind_fail = options.behind_fail
        self.pace = options.pace
        self.pace_text = options.pace_text
        self.paused = False
        self.stopped = False
        #: A stop request read and not yet acknowledged: it is, once the stop's checkpoint is written.
        self._stop_request: Optional[Any] = None
        #: Milliseconds the tick last waited for was late (0 when it was early or on time).
        self.lag_ms = 0
        self.anchor_wall = 0.0
        self.anchor_elapsed = 0.0
        self.anchor_now_ms = 0
        self.anchor_tick = 0
        self.anchor_world_ms = 0
        self.state: Dict[str, bool] = {}
        self._rate_from = 0.0
        self._rate_ticks = 0
        self._published = 0.0
        self.reset_anchor()

    def reset_anchor(self) -> None:
        """Start the pace again from here, as a start does."""
        self.anchor_wall = self.clock.monotonic()
        self.anchor_elapsed = self.clock.elapsed()
        self.anchor_now_ms = self.clock.now_ms()
        self.anchor_tick = self.directory.committed_tick()
        self.anchor_world_ms = self.world.g_ms + self.anchor_tick * self.world.tick_ms
        self.state = {}
        self._rate_from = self._published = self.anchor_wall
        self._rate_ticks = 0

    def _name(self) -> str:
        return "stopped" if self.stopped else "paused" if self.paused else "running"

    def _report(self) -> Dict[str, Any]:
        from flux_engine.clone.control import rate_text

        seconds = Fraction(self.clock.monotonic()) - Fraction(self._rate_from)
        rate = "0.000" if self.paused else rate_text(self._rate_ticks, seconds)
        return {
            "state": self._name(),
            "pace": self.pace_text,
            "ticks_per_second": rate,
            "lag_ms": self.lag_ms,
        }

    def started(self) -> None:
        """Say the writer is up: ``live.json`` at the sequence it adopted."""
        if self.channel is not None:
            self.channel.publish(**self._report())

    def ticked(self) -> None:
        """A tick was committed: count it, and refresh ``live.json`` when a second has gone."""
        self._rate_ticks += 1
        self._refresh()

    def _refresh(self) -> None:
        """Rewrite ``live.json`` when a second has gone since it was written."""
        if (
            self.channel is not None
            and self.clock.monotonic() - self._published >= _PUBLISH_SECONDS
        ):
            self._published = self.clock.monotonic()
            self.channel.publish(**self._report())

    def finished(self) -> None:
        """Say the writer is done, whatever the reason."""
        self.stopped = True
        if self.channel is not None:
            self.channel.publish(**self._report())

    def poll(self) -> bool:
        """Read the control file; ``True`` when a request changed the pace, a pause or a stop."""
        if self.channel is None:
            return False
        request = self.channel.poll()
        if request is None:
            # While it waits for a paced tick or is paused it still says it is there, so a reader
            # that cannot probe the lock can tell a writer that is alive from one that is gone.
            self._refresh()
            return False
        if request.writer != self.channel.writer:
            # Written for a writer that is gone: nothing it asks is done, and it is said so.
            from flux_engine.clone.control import IGNORED_FOR_OTHER_WRITER

            self.channel.acknowledge(request, ignored=IGNORED_FOR_OTHER_WRITER, **self._report())
            return False
        if request.pace is not None:
            self.pace, self.pace_text = parse_pace(request.pace), request.pace
            self.reset_anchor()
        if request.state == "pause" and not self.paused:
            self.checkpoints.at_stop()
            self.paused = True
        elif request.state == "run" and self.paused:
            self.paused = False
            self.reset_anchor()
        elif request.state == "stop":
            self.stopped = True
            # Acknowledged once the stop's checkpoint is written (:meth:`acknowledge_stop`), so an
            # acknowledged stop is a stop whose checkpoint exists.
            self._stop_request = request
            return True
        self.channel.acknowledge(request, **self._report())
        return True

    def acknowledge_stop(self) -> None:
        """Acknowledge the stop request this drive read, now that its checkpoint is written."""
        request, self._stop_request = self._stop_request, None
        if request is not None and self.channel is not None:
            self.channel.acknowledge(request, **self._report())

    def hold(self) -> None:
        """While paused, wait and read the file every :data:`POLL_SECONDS`, the lock held."""
        while self.paused and not self.stopped and not self.stop.is_set():
            self.clock.sleep(POLL_SECONDS)
            self.poll()

    def before_tick(self, k: int, target: Optional[int], limit: Optional[int]) -> Optional[str]:
        """Why the run ends before tick *k*, or ``None`` when it goes on.

        The control file is read first, and a pause is held here with the lock held. *limit* is the
        last tick the world can write, which ends a run with no *target*.
        """
        if self.stop.is_set():
            return "signal"
        self.poll()
        if self.paused:
            self.hold()
        if self.stopped:
            return "stopped"
        if self.stop.is_set():
            return "signal"
        if target is not None and k > target:
            return "ticks"
        if target is None and limit is not None and k > limit:
            return "reach"
        return None

    def _lateness(self, end_ms: int) -> Tuple[Fraction, Fraction, Fraction]:
        """How long until a tick ending at *end_ms* is due, how late it is, and how long a tick lasts, in seconds."""
        if self.pace.kind == "scaled":
            due = (
                Fraction(self.anchor_wall)
                + Fraction(end_ms - self.anchor_world_ms, 1000) / self.pace.factor
            )
            late = Fraction(self.clock.monotonic()) - due
            return -late, late, Fraction(self.world.tick_ms, 1000) / self.pace.factor
        # The time of day is read once, at the anchor, and then followed on a clock that is never
        # stepped and counts a sleep of the machine: a step of the wall clock (a time sync, a
        # manual change) does not move a tick, and after a sleep the clone catches up.
        now_ms = (
            Fraction(self.anchor_now_ms)
            + (Fraction(self.clock.elapsed()) - Fraction(self.anchor_elapsed)) * 1000
        )
        wait = (end_ms - now_ms) / 1000
        if wait > 0:
            self.state["caught_up"] = True
        return wait, -wait, Fraction(self.world.tick_ms, 1000)

    def _sleep_through(self, wait: Fraction) -> bool:
        """Sleep *wait* seconds in chunks of at most :data:`POLL_SECONDS`, reading the control file after each.

        ``False`` says a request changed the pace, a pause or a stop; ``True`` says the wait is
        over, or a signal ended it.
        """
        remaining = wait
        step = Fraction(POLL_SECONDS).limit_denominator(1000)
        while remaining > 0 and not self.stop.is_set():
            chunk = remaining if remaining < step else step
            self.clock.sleep(float(chunk))
            remaining -= chunk
            if self.poll():
                return False
        return True

    def wait(self, k: int, end_ms: int) -> bool:
        """Wait for tick *k*, ending at *end_ms*, to be due; refuse when ``--behind fail`` and it is a whole tick late.

        The wait is made in chunks of at most :data:`POLL_SECONDS`, and the control file is read
        after each (ADR 0045 section 4). ``False`` says a request changed the pace, a pause or a
        stop, so the caller works out the wait again; ``True`` says the tick is due, or a signal
        ended the wait.
        """
        if self.pace.kind == "max":
            return True
        wait, late, length = self._lateness(end_ms)
        self.lag_ms = max(0, int(late * 1000))
        if wait > 0:
            return self._sleep_through(wait)
        if self.behind_fail and late >= length:
            if self.pace.kind == "scaled" or self.state.get("caught_up"):
                raise CloneError(
                    f"tick {k} is {float(late):.3f} s late, a whole tick or more (--behind fail)"
                )
        return True


def _announce(directory: CloneDirectory, pace_text: str) -> Optional[Any]:
    """The writer's control channel, with its identity in ``live.json`` from the moment it holds the directory.

    A requester that finds the lock held reads who the writer is from ``live.json``, so it is
    published before anything slow (a regeneration, a genesis checkpoint) and well before the first
    tick, not left to the previous writer's file.
    """
    from flux_engine.clone import control as control_mod

    channel = control_mod.open_channel(directory.path)
    if channel is not None:
        channel.publish(state="running", pace=pace_text, ticks_per_second="0.000", lag_ms=0)
    return channel


def _drive(
    world: _World, directory: CloneDirectory, checkpoints: _Checkpoints, options: _Drive
) -> Tuple[str, int]:
    """Commit ticks until the target, the reach, a stop request or a signal; the reason and the ticks made.

    The relay, when there is one, is called with each tick once its manifest is committed.

    A checkpoint follows a tick when one is due, and the tick a run stops at always has one. A
    run that fails writes none at the failure: the checkpoint before it stands.
    """
    steer = _Steer(world, directory, checkpoints, options)
    # The stop's checkpoint is written under the same handlers as the ticks: a second signal
    # while it is written asks again to stop, and does not cut the write.
    try:
        with _signals(options.stop):
            steer.started()
            if options.relay is not None:
                # A target that reaches another system checks the clone against it first, with the
                # clone directory open and its writer lock held (a file or standard output has no
                # such step).
                bind = getattr(options.relay, "bind", None)
                if callable(bind):
                    bind(directory)
                options.relay.begin(directory.leaves())
            stopped, made = _drive_ticks(world, directory, checkpoints, steer, options)
            checkpoints.at_stop()
            steer.acknowledge_stop()
    finally:
        steer.finished()
    return stopped, made


def _drive_ticks(
    world: _World,
    directory: CloneDirectory,
    checkpoints: _Checkpoints,
    steer: _Steer,
    options: _Drive,
) -> Tuple[str, int]:
    limit = world.last_tick()
    made = 0
    while True:
        k = directory.committed_tick() + 1
        ended = steer.before_tick(k, options.target, limit)
        if ended is not None:
            return ended, made
        _, end = tick_bounds(world.g_ms, world.tick_ms, k)
        if not steer.wait(k, end):
            continue
        data, leaf = world.step(k)
        directory.write_tick(k, data, leaf)
        made += 1
        if options.relay is not None:
            # After the commit: a target never holds a tick the directory does not.
            options.relay.tick(k, data, leaf)
        steer.ticked()
        if options.stop.is_set():
            return "signal", made
        if checkpoints.due():
            checkpoints.write()


def _utc_text(ms: int) -> str:
    """*ms* as a UTC instant, ``2026-01-01T00:00:00Z``, or the number when it is out of range."""
    try:
        moment = datetime.fromtimestamp(ms // 1000, tz=timezone.utc)
    except (ValueError, OverflowError, OSError):
        return f"{ms} ms"
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


def check_until_after_g(to: int, g_ms: int) -> None:
    """Refuse (a usage error) an ``--until`` at or before G, where a clone starts."""
    if to <= g_ms:
        raise CloneUsageError(
            f"--until {_utc_text(to)} is at or before G, {_utc_text(g_ms)}, where the "
            "clone starts; give an instant after it"
        )


def _target(
    world: _World, committed: int, ticks: Optional[int], to: Optional[int]
) -> Optional[int]:
    if ticks is not None and to is not None:
        raise CloneUsageError("--ticks and --until are two ways to stop; give one")
    target: Optional[int] = None
    if ticks is not None:
        if isinstance(ticks, bool) or ticks < 0:
            raise CloneUsageError(f"--ticks is a whole number, 0 or more: {ticks!r}")
        target = committed + ticks
    elif to is not None:
        check_until_after_g(to, world.g_ms)
        target = max(committed, tick_through(world.g_ms, world.tick_ms, to))
        if world.reach is not None and to > world.reach.until:
            check_reach(
                world.reach, to, kind=LogicalKind.TIMESTAMP, emit=world.history_emit, what="--until"
            )
    if target is not None and world.reach is not None and target > committed:
        _, end = tick_bounds(world.g_ms, world.tick_ms, target)
        check_reach(
            world.reach,
            end,
            kind=LogicalKind.TIMESTAMP,
            emit=world.history_emit,
            what=f"the end of tick {target}",
        )
        last = world.last_tick()
        if last is not None and target > last:
            raise refuse(
                world.history_emit,
                None,
                f"tick {target} cannot be written; the last tick that can be written is tick "
                f"{last}. A record is a whole day, so a clone stops at the last tick whose window, "
                "taken in whole days, ends by the reach, which can be up to a day before it",
            )
    return target


def _require_a_stop(world: _World, target: Optional[int], pace: _Pace) -> None:
    """Refuse (a usage error) a run that nothing would stop: no ticks, no ``--until``, no reach, pace max."""
    if target is None and world.reach is None and pace.kind == "max":
        raise CloneUsageError(
            "the clone has no reach, so --ticks or --until is needed to stop a run at pace max"
        )


def _report(
    directory: CloneDirectory,
    world: _World,
    stopped: str,
    made: int,
    *,
    resumed_from: Optional[int] = None,
    regenerated: int = 0,
    notes: Tuple[str, ...] = (),
) -> CloneReport:
    manifest = directory.manifest
    return CloneReport(
        resumed_from=resumed_from,
        regenerated=regenerated,
        notes=notes,
        clone_id=directory.clone_id,
        tick=directory.committed_tick(),
        head=directory.head(),
        stopped=stopped,
        stepped=made,
        rows=_rows_of(directory),
        g_ms=int(manifest["g"]),
        tick_ms=int(manifest["tickMs"]),
    )


def _require_driver(agentic: Any) -> None:
    """Refuse (``TypeError``) an *agentic* that lacks a method of :class:`CadenceDriver`, naming each.

    It looks for the methods and calls none, so what a method takes and gives is checked where it is used.
    """
    if agentic is None:
        return
    if isinstance(agentic, type):
        raise TypeError(f"agentic is an instance of a driver, not the class {agentic.__name__}")
    methods = [name for name in vars(CadenceDriver) if not name.startswith("_")]
    lacks = [name for name in methods if not callable(getattr(agentic, name, None))]
    if lacks:
        raise TypeError(
            "agentic is a driver with the methods of flux_engine.clone.calls.CadenceDriver; "
            f"{type(agentic).__name__} lacks {', '.join(lacks)}"
        )


def start_clone(
    bundle_dir: Union[str, Path],
    *,
    run_id: str,
    state_dir: Union[str, Path, None] = None,
    clone_dir: Union[str, Path],
    tick_ms: int = 86_400_000,
    pace: str = "max",
    ticks: Optional[int] = None,
    to: Optional[int] = None,
    behind: str = "wait",
    simulation_id: Optional[str] = None,
    zone: Optional[str] = None,
    clock: Optional[WallClock] = None,
    stop: Optional[threading.Event] = None,
    relay: Optional[Relay] = None,
    agentic: Optional[CadenceDriver] = None,
) -> CloneReport:
    """Start a clone of a recorded run in *clone_dir* and step it to the stop condition.

    *agentic* is a model-assisted clone's skills (:mod:`flux_engine.clone.calls`); no command line
    gives one yet. A value that lacks a method of the driver is refused (``TypeError``) before the
    clone directory is made.
    """
    _require_driver(agentic)
    parsed = parse_pace(pace)
    world = _genesis(
        bundle_dir,
        run_id=run_id,
        state_dir=state_dir,
        simulation_id=simulation_id,
        zone=zone,
        tick_ms=tick_ms,
    )
    for stream in world.streams:
        # A clone is refused here, and not at its export, for a key its versions could not take.
        check_version_keys(stream.cont.entry, stream.history_outcome, stream.entry, stream.names)
    world.driver = agentic
    target = _target(world, 0, ticks, to)
    _require_a_stop(world, target, parsed)
    manifest = new_manifest(
        clone=world.block_digest,
        plan_digest=world.plan_digest,
        g_ms=world.g_ms,
        tick_ms=tick_ms,
        input_digest=world.input_digest,
        genesis=world.run_digest,
        kernel=world.kernel,
        streams=[stream.expose_id for stream in world.streams],
    )
    source = {
        "bundle": str(Path(bundle_dir).resolve()),
        "stateDir": str(Path(state_dir if state_dir is not None else ".flux").resolve()),
        "runId": run_id,
        "simulationId": simulation_id,
        "zone": zone,
        "reach": _reach_document(world.reach),
    }
    directory = CloneDirectory.create(clone_dir, manifest, source=source)
    with directory:
        if agentic is not None:
            # The store's directory marks the clone as one that asks a model from before its first call.
            (directory.path / OUTCOMES_DIR).mkdir(exist_ok=True)
            agentic.bind(directory.path)
            world.entry_log = entries_mod.log_path(directory.path)
        channel = _announce(directory, pace)
        wall = clock or WallClock()
        checkpoints = _Checkpoints(world, directory, wall, [])
        checkpoints.write()
        options = _Drive(
            target=target,
            pace=parsed,
            pace_text=pace,
            behind_fail=behind == "fail",
            clock=wall,
            stop=stop or threading.Event(),
            channel=channel,
            relay=relay,
        )
        stopped, made = _drive(world, directory, checkpoints, options)
        return _report(directory, world, stopped, made, notes=checkpoints.notes())


def step_clone(
    clone_dir: Union[str, Path],
    *,
    ticks: Optional[int] = None,
    to: Optional[int] = None,
    pace: str = "max",
    behind: str = "wait",
    bundle_dir: Union[str, Path, None] = None,
    state_dir: Union[str, Path, None] = None,
    clock: Optional[WallClock] = None,
    stop: Optional[threading.Event] = None,
    relay: Optional[Relay] = None,
    agentic: Optional[CadenceDriver] = None,
) -> CloneReport:
    """Step a clone on from its latest checkpoint; the ticks after it are regenerated and checked first."""
    return resume_clone(
        clone_dir,
        ticks=ticks,
        to=to,
        pace=pace,
        behind=behind,
        bundle_dir=bundle_dir,
        state_dir=state_dir,
        clock=clock,
        stop=stop,
        relay=relay,
        agentic=agentic,
    )


def resume_clone(
    clone_dir: Union[str, Path],
    *,
    from_genesis: bool = False,
    ticks: Optional[int] = None,
    to: Optional[int] = None,
    pace: str = "max",
    behind: str = "wait",
    bundle_dir: Union[str, Path, None] = None,
    state_dir: Union[str, Path, None] = None,
    clock: Optional[WallClock] = None,
    stop: Optional[threading.Event] = None,
    relay: Optional[Relay] = None,
    agentic: Optional[CadenceDriver] = None,
) -> CloneReport:
    """Resume a clone: restore its latest checkpoint, regenerate and check the ticks after it, step on.

    With *from_genesis*, no checkpoint is read: every committed tick is regenerated from the bundle
    and checked against its recorded leaf, the way across a trust boundary (ADR 0043 section 4). A
    checkpoint that does not hold is refused (``FLX-3409``); a regenerated leaf that is not the
    recorded one is ``FLX-3407``.
    """
    parsed = parse_pace(pace)
    from flux_engine.clone.control import require_private_directory

    require_private_directory(clone_dir)
    directory = CloneDirectory.open(clone_dir, writer=True)
    with directory:
        channel = _announce(directory, pace)
        manifest = directory.manifest
        source = directory.read_source()
        bundle = bundle_dir if bundle_dir is not None else source.get("bundle")
        state = state_dir if state_dir is not None else source.get("stateDir")
        if bundle is None:
            raise CloneDirectoryError("the clone does not say where its bundle is; give --bundle")
        try:
            directory.check()
        except CloneDirectoryError as error:
            raise CloneDirectoryError(
                f"the clone directory does not hold: {error.detail}"
            ) from error
        if agentic is None:
            _refuse_without_skills(directory)
        world = _genesis(
            bundle,
            run_id=str(source["runId"]),
            state_dir=state,
            simulation_id=source.get("simulationId"),
            zone=source.get("zone"),
            tick_ms=int(manifest["tickMs"]),
        )
        _require_same_clone(world, manifest)
        _load_entries(world, directory.path, trim=True)
        _attach_driver(world, agentic, directory, from_genesis=from_genesis)
        wall = clock or WallClock()
        entries = None if from_genesis else _receipt_entries(directory)
        genesis: Optional[Tuple[Optional[bytes], Dict[str, int]]] = None
        if entries is None:
            # From genesis, nothing the directory holds is trusted; with no receipt (a clone cut
            # off before its first checkpoint, or one whose checkpoints were removed) there is
            # nothing to trust. Either way the checkpoints start again from a genesis checkpoint
            # of the world the bundle gives, written once every committed tick is checked, so a
            # regeneration that is cut off or refused leaves the old checkpoints as they were.
            checkpoints = _Checkpoints(world, directory, wall, [])
            genesis = (checkpoints.body(), world.rows())
            resumed = None
        else:
            resumed = _restore_latest(world, directory, entries)
            checkpoints = _Checkpoints(world, directory, wall, entries)
            # The world stands at the checkpoint it was restored from, which is older than the
            # receipt's last entry when that one is of another format: the stop writes one of
            # this format whatever the receipt's last tick.
            checkpoints.last_tick = -1 if resumed is None else resumed
        recorded = directory.leaves()
        first = 0 if resumed is None else resumed
        for k in range(first + 1, directory.committed_tick() + 1):
            _, leaf = world.step(k)
            if leaf != recorded[k]:
                raise FluxError(
                    FLX_3407,
                    f"tick {k}: the regenerated leaf is {_leaf_digest(leaf)} and the recorded "
                    f"leaf is {_leaf_digest(recorded[k])}; the bundle, the run or the clone "
                    "directory changed",
                )
        if agentic is not None:
            # Only the ticks made from here on may write an entry: no committed tick ever does.
            world.entry_log = entries_mod.log_path(directory.path)
        target = _target(world, directory.committed_tick(), ticks, to)
        _require_a_stop(world, target, parsed)
        if genesis is not None:
            checkpoints.reset()
            plain, rows = genesis
            if plain is None:
                checkpoints.off = "checkpoints are off: the genesis body would be above 1 GiB"
            else:
                checkpoints.write(0, plain=plain, rows=rows)
        options = _Drive(
            target=target,
            pace=parsed,
            pace_text=pace,
            behind_fail=behind == "fail",
            clock=wall,
            stop=stop or threading.Event(),
            channel=channel,
            relay=relay,
        )
        stopped, made = _drive(world, directory, checkpoints, options)
        return _report(
            directory,
            world,
            stopped,
            made,
            resumed_from=resumed,
            notes=checkpoints.notes(),
            regenerated=directory.committed_tick() - made - first,
        )


def _refuse_without_skills(directory: CloneDirectory) -> None:
    """Refuse (``FLX-4122``) to step a clone that asks a model with no skills to ask it."""
    from flux_engine.api.agentic import FLX_4122
    from flux_engine.clone.verify import asks_a_model

    if asks_a_model(directory):
        raise FluxError(
            FLX_4122,
            "this clone asks a model: it holds an outcome store, or its first tick leaf binds model "
            "calls, and it was resumed without its skills; no tick was made",
        )


def _attach_driver(
    world: _World,
    agentic: Optional[CadenceDriver],
    directory: CloneDirectory,
    *,
    from_genesis: bool,
) -> None:
    """Give a resumed clone its skills, and hold its outcomes to what its leaves bind.

    Every call due at or before the committed tick must have a stored outcome (``FLX-4120``
    otherwise), so a regeneration never calls a model and no row rests on an answer the clone
    forgot. From genesis nothing past what the committed leaves bind is trusted: the entries log and
    the index are cut to what those leaves bind (ADR 0044 section 5), once the bindings are checked.
    """
    world.driver = agentic
    if agentic is None:
        return
    agentic.bind(directory.path)
    committed = directory.committed_tick()
    if from_genesis:
        assert world.book is not None
        bound: List[CallBinding] = []
        for leaf in directory.leaves()[1:]:
            called = leaf_mod.tick_calls_of(leaf_mod.read_leaf(leaf))
            bound.extend(() if called is None else called.calls)
        # Every check comes before the first cut. The log is cut before the index, so that a kill
        # between them leaves outcomes with no entries (a resume writes them again), never entries
        # with no outcome (a wedge).
        agentic.require_bound(bound, committed)
        if cut_unbound(directory.path, world.book, committed):
            # What the cut outcomes yielded is no longer in the log: the book is read again.
            _load_entries(world, directory.path)
        agentic.keep_bound(bound)
    agentic.require_held(committed)


def _load_entries(world: _World, clone_dir: Union[str, Path], *, trim: bool = False) -> None:
    """Read the clone's entries log into *world*; a log that does not hold is ``FLX-3408``.

    With *trim*, which a writer that holds the lock passes, a part of a line left by a crash while
    appending is cut first.
    """
    path = entries_mod.log_path(clone_dir)
    try:
        if trim:
            entries_mod.trim_partial_line(path)
        lines = entries_mod.read_lines(path)
    except (entries_mod.EntryError, OSError) as error:
        raise CloneDirectoryError(f"the entries log cannot be read: {error}") from None
    problems = world.load_entries(lines)
    if problems:
        more = f" (and {len(problems) - 1} more)" if len(problems) > 1 else ""
        raise CloneDirectoryError(f"the entries log does not hold: {problems[0]}{more}")


def _require_same_clone(world: _World, manifest: Mapping[str, Any]) -> None:
    preimage = manifest["preimage"]
    wanted = {
        "the continuation block": (world.block_digest, preimage["clone"]),
        "the plan": (world.plan_digest, preimage["planDigest"]),
        "the run digest": (world.run_digest, manifest["genesis"]),
        "the input digest": (world.input_digest, manifest["inputDigest"]),
        "G": (str(world.g_ms), manifest["g"]),
    }
    for what, (held, recorded) in wanted.items():
        if held != recorded:
            raise CloneDirectoryError(
                f"{what} of the bundle is {held}, the clone recorded {recorded}"
            )
    if [s.expose_id for s in world.streams] != list(manifest["streams"]):
        raise CloneDirectoryError("the bundle's streams are not the clone's")


def replay_clone(
    bundle_dir: Union[str, Path],
    *,
    run_id: str,
    state_dir: Union[str, Path, None] = None,
    through: int,
    assert_head: str,
    tick_ms: int = 86_400_000,
    simulation_id: Optional[str] = None,
    zone: Optional[str] = None,
    entries: Union[str, Path, None] = None,
    agentic: Optional[CadenceDriver] = None,
) -> str:
    """The head after *through* ticks, recomputed in memory from the bundle and the recorded run.

    Refused (``FLX-3407``) when it is not *assert_head*. Nothing is written. *entries* is the
    entries log the head was made under (a clone's ``entries.ndjson``); without it the clone is
    taken to have no entry, and a head made under entries is not the one it gives. *agentic* is a
    model-assisted clone's skills, built to replay: it reads the outcomes the clone stored and
    holds no way to reach a model (``FLX-4120`` for a call with no stored outcome).
    """
    if isinstance(through, bool) or through < 0:
        raise CloneUsageError(f"--through is a whole number, 0 or more: {through!r}")
    world = _genesis(
        bundle_dir,
        run_id=run_id,
        state_dir=state_dir,
        simulation_id=simulation_id,
        zone=zone,
        tick_ms=tick_ms,
    )
    _target(world, 0, through, None)
    world.driver = agentic
    if agentic is not None:
        # Replay never asks a model, whatever client the driver was built with: every call due by
        # *through* must have a stored outcome, and the runner is sealed through it.
        agentic.require_held(through)
    if entries is not None:
        if not os.path.lexists(entries):
            raise CloneUsageError(
                f"the entries log {entries} does not exist; give a clone's entries.ndjson"
            )
        try:
            lines = entries_mod.read_lines(entries)
        except (entries_mod.EntryError, OSError) as error:
            raise CloneDirectoryError(f"the entries log cannot be read: {error}") from None
        problems = world.load_entries(lines)
        if problems:
            raise CloneDirectoryError(f"the entries log does not hold: {problems[0]}")
    leaves = [leaf_mod.genesis_leaf(world.run_digest)]
    for k in range(1, through + 1):
        leaves.append(world.step(k)[1])
    found = leaf_mod.head(leaves)
    if found != assert_head:
        raise FluxError(
            FLX_3407,
            f"tick {through}: the recomputed head is {found} and the asserted head is "
            f"{assert_head}; the head depends on the tick size, and this replay took tick size "
            f"{_tick_text(tick_ms)}",
        )
    return found


@dataclass(frozen=True)
class EntryReport:
    """What :func:`add_entry` did: the clone, the tick the entry takes effect from, and the kernel's verdict."""

    clone_id: str
    committed: int
    from_tick: int
    verdict: entries_mod.Verdict

    def as_document(self) -> Dict[str, Any]:
        return {
            "cloneId": self.clone_id,
            "committed": self.committed,
            "from": self.from_tick,
            **self.verdict.as_document(),
        }


def add_entry(
    clone_dir: Union[str, Path],
    parameter: str,
    group: Mapping[str, str],
    value: Any,
    *,
    author: str = "person",
    bundle_dir: Union[str, Path, None] = None,
    state_dir: Union[str, Path, None] = None,
) -> EntryReport:
    """Give a clone an entry (ADR 0043 section 6): the kernel checks it, then writes and syncs its line.

    The entry takes effect from the first tick not yet generated, so the clone must be one no
    process runs (the directory's lock is taken, and a clone that is running or paused holds it).
    The bundle and the recorded run are read as a resume reads them, to know the parameters
    ``spec.clone.open`` opens and the law they change, and the log written so far is held to the same
    rules again before the new entry is judged. A refused proposal writes nothing. The tick the
    entry is for is the report's ``from_tick``; a clone at the end of its reach takes none. A clone that
    asks a model takes a person's entries only: a model's come from its stored outcomes.
    """
    from flux_engine.clone.control import require_private_directory
    from flux_engine.clone.verify import asks_a_model

    require_private_directory(clone_dir)
    try:
        directory = CloneDirectory.open(clone_dir, writer=True)
    except CloneDirectoryError as error:
        raise CloneDirectoryError(
            f"{error.detail}; an entry is added to a clone no process runs: stop it first"
        ) from error
    with directory:
        if author in MODEL_AUTHORS and asks_a_model(directory):
            raise CloneUsageError(
                f"an entry of the {author} of a clone that asks a model comes from a stored outcome; "
                "add it as a person"
            )
        manifest = directory.manifest
        source = directory.read_source()
        bundle = bundle_dir if bundle_dir is not None else source.get("bundle")
        state = state_dir if state_dir is not None else source.get("stateDir")
        if bundle is None:
            raise CloneDirectoryError("the clone does not say where its bundle is; give --bundle")
        world = _genesis(
            bundle,
            run_id=str(source["runId"]),
            state_dir=state,
            simulation_id=source.get("simulationId"),
            zone=source.get("zone"),
            tick_ms=int(manifest["tickMs"]),
        )
        _require_same_clone(world, manifest)
        _load_entries(world, directory.path, trim=True)
        assert world.book is not None
        committed = directory.committed_tick()
        tick = committed + 1
        last = world.last_tick()
        if last is not None and tick > last:
            verdict = entries_mod.Verdict(
                entries_mod.REFUSED,
                f"the clone has reached its last tick, {last}; no later tick can hold an entry",
            )
        else:
            try:
                verdict = world.book.propose(parameter, group, value, author=author, tick=tick)
            except entries_mod.EntryError as error:
                raise CloneUsageError(str(error)) from None
        if verdict.entry is not None:
            try:
                entries_mod.append_line(entries_mod.log_path(directory.path), verdict.entry.line())
            except OSError as error:
                raise CloneDirectoryError(f"the entries log cannot be written: {error}") from None
            world.book.record(verdict.entry)
        return EntryReport(directory.clone_id, committed, tick, verdict)


def clone_status(clone_dir: Union[str, Path]) -> CloneStatus:
    """A clone directory as it stands, read without the lock."""
    directory = CloneDirectory.open(clone_dir)
    manifest = directory.manifest
    source = directory.read_source()
    problem: Optional[str] = None
    try:
        entries = _receipt_entries(directory) or []
        checkpoints = tuple(entry.tick for entry in entries)
    except CheckpointError as error:
        # A diagnostic says what does not hold rather than refuse: resume is what refuses.
        entries, checkpoints, problem = [], (), error.detail
    if entries:
        cited, why = checkpoint_mod.cited_blobs(
            directory.checkpoint_store, entries, streams=list(manifest["streams"])
        )
        if cited is None:
            problem = (
                f"the store is not pruned while {why}; resume --from genesis starts the "
                "checkpoints again"
            )
    return CloneStatus(
        clone_id=directory.clone_id,
        tick=directory.committed_tick(),
        head=directory.head(),
        g_ms=int(manifest["g"]),
        tick_ms=int(manifest["tickMs"]),
        reach=source.get("reach"),
        rows=_rows_of(directory),
        streams=tuple(manifest["streams"]),
        checkpoints=checkpoints,
        checkpoint_problem=problem,
    )
