# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The largest dwell rate an entry may give keeps every tick under the cap on an entity's steps.

One call can read more than its tick. A lag holds an entity's steps back until the event that waits is
recorded, and no record falls before ``G+``, so with records that are dates and a tick of an hour the
24th tick reads every step since ``G``. Each case asks for far too much, takes the largest value the
refusal names, and steps a few entities under it. Nothing is written: the streams step in memory.
"""

from __future__ import annotations

from typing import Any, List, Optional, Tuple, Union

import pytest

from flux_engine.clone import ContinuedHistory
from flux_engine.clone import run as run_mod
from flux_engine.clone.continuation import (
    EXPECTED_STEPS_UNDER_ENTRY,
    MAX_STEPS_PER_TICK,
    horizon_states,
    start_cursor,
)
from flux_engine.clone.entries import ACCEPTED, REFUSED, EntryBook
from flux_engine.clone.events import event_stream, start_events
from flux_engine.seam.contract import LogicalKind
from flux_engine.seam.counts import ChildShape
from flux_engine.seam.dates import DwellFamilyDeclaration, ExponentialDeclaration
from flux_engine.seam.history import Histogram
from flux_engine.seam.projections import EventsEntry
from tests.clone._world import EVENTS, EXPOSE, world

pytestmark = pytest.mark.unit

HOUR = 3_600_000
DAY = 24 * HOUR
G_MS = 1_735_603_200_000  # 2024-12-31T00:00:00Z, the horizon of the memberships history
RATE = f"{EXPOSE}.dwell.rate"
#: One event in a thousand is recorded up to three days late, and the others by the day after their own.
LATE = Histogram(("0", "1", "2", "3"), ("0.999", "0.0005", "0.0005"))
#: A dwell for each plan, and plans that change rarely: most changes move the billing column.
BY_PLAN = DwellFamilyDeclaration(
    "plan",
    (
        ("basic", ExponentialDeclaration("0.0006", None)),
        ("pro", ExponentialDeclaration("0.01", None)),
        ("team", ExponentialDeclaration("1", None)),
    ),
    None,
)
RARELY = ChildShape("levels", ("plan", "billing"), ("0.0003", "0.9997"))


def _stepped(
    chain: str,
    dates: LogicalKind,
    tick_ms: int,
    dwell: Union[str, DwellFamilyDeclaration],
    lag: Optional[Histogram],
) -> Any:
    """A world of one stream, as a clone's, with the rate of its dwell open: one mean and three
    entities, or a dwell by plan and every entity."""
    if isinstance(dwell, str):
        held, few = world(chain, rows=120, entities=40), 3
        cont = held.continuation(
            ContinuedHistory(emit=EXPOSE, dwell=ExponentialDeclaration(dwell, None))
        )
        opened = {RATE: {"times": ["0", "1000000"]}}
    else:
        held, few = world(chain, rows=200, entities=60, untracked=None, reasons=RARELY), 60
        cont = held.continuation(ContinuedHistory(emit=EXPOSE, dwell=dwell))
        opened = {RATE: {"times": ["0", "1000000"], "by": ["plan"]}}
    entry = EventsEntry(emit=EVENTS, of=EXPOSE, date="recorded_at", lag=lag)
    stream = run_mod._Stream.__new__(run_mod._Stream)
    stream.cont, stream.date_kind = cont, dates
    stream.reach = stream.arrivals = stream.observe = None
    stream.stream = event_stream(cont, entry, date_kind=dates)
    stream.cursors = {
        state.entity: start_events(stream.stream, start_cursor(cont, state))
        for state in list(horizon_states(cont, held.plan))[:few]
    }
    stream.pending, stream.waiting_from = {}, {}
    made = run_mod._World()
    made.streams, made.g_ms, made.tick_ms = [stream], G_MS, tick_ms
    made.book = EntryBook.build(
        {"spec": {"clone": {"streams": [EVENTS], "open": opened}}},
        [cont],
        boundary=made.boundary,
        spans=made.spans,
    )
    return made


def _peaks(made: Any, ticks: int) -> List[int]:
    """The most steps one entity takes in each tick."""
    (stream,) = made.streams
    found = []
    for tick in range(1, ticks + 1):
        if made.book.at_tick(tick):
            made.book.compile(tick)
            stream.retime()
        before = {entity: cursor.steps for entity, cursor in stream.cursors.items()}
        stream.events_through(G_MS + tick * made.tick_ms)
        found.append(
            max(
                run_mod.steps_between(before[entity], cursor.steps)
                for entity, cursor in stream.cursors.items()
            )
        )
    return found


@pytest.mark.parametrize(
    ("chain", "dates", "tick_ms", "mean", "lag", "given", "ticks"),
    [
        ("TIMESTAMP", LogicalKind.DATE, DAY, "0.006", None, 1, 3),
        ("TIMESTAMP", LogicalKind.DATE, DAY, "0.006", None, 2, 4),
        ("TIMESTAMP", LogicalKind.DATE, HOUR, "0.001", None, 2, 49),
        ("TIMESTAMP", LogicalKind.DATE, HOUR, "0.001", None, 24, 49),
        ("TIMESTAMP", LogicalKind.DATE, 12 * HOUR, "0.001", None, 2, 5),
        ("TIMESTAMP", LogicalKind.TIMESTAMP, 6 * HOUR, "0.006", None, 1, 4),
        ("TIMESTAMP", LogicalKind.DATE, DAY, "0.006", LATE, 2, 9),
        ("TIMESTAMP", LogicalKind.TIMESTAMP, 6 * HOUR, "0.006", LATE, 3, 16),
        ("DATE", LogicalKind.DATE, 20_000 * DAY, "40", None, 1, 2),
    ],
)
def test_the_largest_rate_an_entry_may_give_never_passes_the_cap(
    chain: str,
    dates: LogicalKind,
    tick_ms: int,
    mean: str,
    lag: Optional[Histogram],
    given: int,
    ticks: int,
) -> None:
    made = _stepped(chain, dates, tick_ms, mean, lag)
    refused = made.book.propose(RATE, {}, 1_000_000_000, tick=given)
    assert refused.entry is None and "for this group is" in refused.reason
    largest = int(refused.reason.rsplit(" is ", 1)[1].split()[0])
    assert largest > 1000
    verdict = made.book.propose(RATE, {}, largest, tick=given)
    assert verdict.entry is not None
    made.book.record(verdict.entry)
    peaks = _peaks(made, ticks)
    assert max(peaks) <= MAX_STEPS_PER_TICK
    if lag is None:
        # The limit is not far too low either: some tick comes near the steps it allows.
        assert max(peaks) > 0.85 * EXPECTED_STEPS_UNDER_ENTRY, peaks


def test_the_steps_an_entity_takes_in_another_level_before_the_entry_are_counted() -> None:
    # An entity runs in basic up to the entry, moves to pro and goes on at the entry's rate, in one tick.
    made = _stepped("TIMESTAMP", LogicalKind.DATE, DAY, BY_PLAN, None)
    refused = made.book.propose(RATE, {"plan": "pro"}, 35_000, tick=1)
    assert refused.entry is None
    largest = int(refused.reason.rsplit(" is ", 1)[1].split()[0])
    assert largest > 1000
    verdict = made.book.propose(RATE, {"plan": "pro"}, largest, tick=1)
    made.book.record(verdict.entry)
    assert max(_peaks(made, 2)) <= MAX_STEPS_PER_TICK


def test_a_lag_counts_the_steps_an_entity_can_take_in_any_level() -> None:
    # A day in basic is 1,667 steps, and four days, the tick and the lag, are 6,667. An entity
    # that is sped up in pro can come back to basic more often, so with the lag no speed-up is safe.
    for lag, status in ((None, ACCEPTED), (LATE, REFUSED)):
        made = _stepped("TIMESTAMP", LogicalKind.DATE, DAY, BY_PLAN, lag)
        verdict = made.book.propose(RATE, {"plan": "pro"}, 1001, tick=2)
        assert verdict.status == status, verdict.reason
        assert made.book.propose(RATE, {"plan": "pro"}, 1000, tick=2).status == ACCEPTED


def test_a_lag_is_part_of_what_one_call_can_read() -> None:
    def widest(lag: Optional[Histogram], dates: LogicalKind) -> Tuple[int, int]:
        made = _stepped("TIMESTAMP", dates, DAY, "0.006", lag)
        return made.spans(made.streams[0].cont, 2)[0]

    assert widest(None, LogicalKind.DATE) == (0, DAY)
    assert widest(LATE, LogicalKind.DATE) == (0, DAY + 3 * DAY)
    assert widest(LATE, LogicalKind.TIMESTAMP) == (0, DAY + 3 * DAY)
