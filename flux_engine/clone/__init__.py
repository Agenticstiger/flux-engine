# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The kernel of continuing one history past its horizon (KERNEL-SPEC-2 section 8.8, ADR 0043).

Pure functions and immutable dataclasses: the ``continuation`` block (:mod:`~flux_engine.clone.block`),
the state of each entity at ``G`` and the steps it takes after it
(:mod:`~flux_engine.clone.continuation`), the entities that come after it
(:mod:`~flux_engine.clone.arrivals`), the events those steps make, with their lags and record
times (:mod:`~flux_engine.clone.events`), the deltas to the versions table
(:mod:`~flux_engine.clone.deltas`), the key policy and the reach (:mod:`~flux_engine.clone.keys`) and
what a continued history refuses (:mod:`~flux_engine.clone.refusals`).

Nothing in the modules above reads a clock, a tick, a window or ``spec.timeBounds.end``. The
driver (:mod:`~flux_engine.clone.run`) is the one that does: it runs a recorded world forward on
a clock, one tick at a time, and ``fluxsim clone`` is its command. :mod:`~flux_engine.clone.verify`
reads a clone back and checks it. ``plan`` reads the block's
reach and rates (:mod:`~flux_engine.clone.plan_lines`) and loads this package only for a bundle
that declares one; ``fluxsim --help`` never does.
"""

from __future__ import annotations

from flux_engine.clone.arrivals import Arrival, Arrivals
from flux_engine.clone.block import (
    CONTINUATION_KEY,
    NAMESPACE,
    YEAR_DAYS,
    ArrivalRate,
    ContinuationBlock,
    ContinuedHistory,
    Hazard,
    continuation_member,
    read_continuation_block,
    without_continuation,
)
from flux_engine.clone.continuation import (
    ARRIVE,
    CHANGE,
    END_CLOSE,
    END_FINAL,
    MAX_STEPS_PER_TICK,
    POSITION_END,
    POSITION_LENGTH,
    POSITION_LIFE,
    POSITION_REASON,
    POSITION_VALUE,
    UNTRACKED,
    Continuation,
    ContinuationStats,
    EntityAtHorizon,
    EntityCursor,
    Step,
    StepCursor,
    advance,
    check_step_rate,
    continuation_for,
    continue_entity,
    horizon_state,
    horizon_states,
    start_cursor,
)
from flux_engine.clone.deltas import CLOSE, INSERT, VersionDelta, version_deltas
from flux_engine.clone.events import (
    OPS,
    ContinuedEvent,
    EventCursor,
    EventStream,
    advance_events,
    continued_events,
    event_stream,
    record_order,
    record_times,
    start_events,
)
from flux_engine.clone.export import CloneExportError, EventsLeftOut, ExportReport, export_clone
from flux_engine.clone.fork import ForkReport, fork_clone
from flux_engine.clone.gc import GcEntry, GcReport, collect
from flux_engine.clone.keys import (
    COUNTER,
    IDENTIFIER,
    VERSION,
    KeyColumn,
    KeyRule,
    Reach,
    ReachColumn,
    check_reach,
    continued_key,
    key_rule,
    reach_column,
    reach_of,
)
from flux_engine.clone.refusals import check_continuable, refuse, refuse_rate, refuse_steps
from flux_engine.clone.run import (
    CloneError,
    CloneReport,
    CloneStatus,
    CloneUsageError,
    WallClock,
    clone_status,
    parse_instant,
    parse_pace,
    replay_clone,
    resume_clone,
    start_clone,
    step_clone,
)
from flux_engine.clone.verify import VerifyReport, verify_clone

__all__ = [
    "ARRIVE",
    "Arrival",
    "ArrivalRate",
    "Arrivals",
    "CHANGE",
    "CLOSE",
    "CONTINUATION_KEY",
    "COUNTER",
    "END_CLOSE",
    "END_FINAL",
    "IDENTIFIER",
    "INSERT",
    "MAX_STEPS_PER_TICK",
    "NAMESPACE",
    "OPS",
    "POSITION_END",
    "POSITION_LENGTH",
    "POSITION_LIFE",
    "POSITION_REASON",
    "POSITION_VALUE",
    "UNTRACKED",
    "VERSION",
    "YEAR_DAYS",
    "Continuation",
    "ContinuationBlock",
    "ContinuationStats",
    "ContinuedEvent",
    "ContinuedHistory",
    "EntityAtHorizon",
    "EntityCursor",
    "EventCursor",
    "EventStream",
    "Hazard",
    "KeyColumn",
    "KeyRule",
    "Reach",
    "ReachColumn",
    "Step",
    "StepCursor",
    "VersionDelta",
    "advance",
    "advance_events",
    "check_continuable",
    "check_reach",
    "check_step_rate",
    "continuation_for",
    "continuation_member",
    "continue_entity",
    "continued_events",
    "continued_key",
    "event_stream",
    "horizon_state",
    "horizon_states",
    "key_rule",
    "reach_column",
    "reach_of",
    "read_continuation_block",
    "record_order",
    "record_times",
    "refuse",
    "refuse_rate",
    "refuse_steps",
    "start_cursor",
    "start_events",
    "version_deltas",
    "without_continuation",
    "CloneError",
    "CloneReport",
    "CloneStatus",
    "CloneUsageError",
    "WallClock",
    "parse_instant",
    "parse_pace",
    "replay_clone",
    "resume_clone",
    "start_clone",
    "clone_status",
    "step_clone",
    "VerifyReport",
    "verify_clone",
    "CloneExportError",
    "EventsLeftOut",
    "ExportReport",
    "export_clone",
    "ForkReport",
    "fork_clone",
    "GcEntry",
    "GcReport",
    "collect",
]
