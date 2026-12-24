# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""No entry that is taken can bring an entity past the cap on its steps in a tick.

One call can read more than its tick. A lag holds an entity's steps back until the event that waits is
recorded, and no record falls before ``G+``, so with records that are dates and a tick of an hour the
24th tick reads every step since ``G``. Each case asks for far too much, takes the largest value the
refusal names, and steps a few entities under it. Nothing is written: the streams step in memory.

Two entries change no dwell and still add steps: a row that sends an entity to a short dwell more often,
and a hazard below the bundle's, under which an entity goes on that would have ended.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional, Tuple, Union

import pytest

from flux_engine.clone import Continuation, ContinuedHistory, Hazard
from flux_engine.clone import run as run_mod
from flux_engine.clone.continuation import (
    EXPECTED_STEPS_UNDER_ENTRY,
    MAX_STEPS_PER_TICK,
    horizon_states,
    start_cursor,
)
from flux_engine.clone.entries import ACCEPTED, PULLED_BACK, REFUSED, Entry, EntryBook
from flux_engine.clone.events import event_stream, start_events
from flux_engine.core.errors import FluxError
from flux_engine.seam.contract import LogicalKind
from flux_engine.seam.counts import ChildShape
from flux_engine.seam.dates import DwellFamilyDeclaration, ExponentialDeclaration
from flux_engine.seam.history import Histogram, HistoryTracked
from flux_engine.seam.projections import EventsEntry
from tests.clone._world import EVENTS, EXPOSE, World, world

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


def _in_memory(
    held: World,
    cont: Continuation,
    opened: Dict[str, Dict[str, Any]],
    dates: LogicalKind,
    tick_ms: int,
    lag: Optional[Histogram],
    few: int,
) -> Any:
    """A world of one stream over *cont*, for its first *few* entities, with the parameters *opened*."""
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
    return _in_memory(held, cont, opened, dates, tick_ms, lag, few)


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


# -- a row, and a hazard below the bundle's ----------------------------------------------------------

ROW = f"{EXPOSE}.transitions.plan"
BILLED = f"{EXPOSE}.transitions.billing"
HAZARD = f"{EXPOSE}.end.hazardPerYear"
WIDE = {"klPerDecision": "20", "klPerWindow": "60"}
ANY = {"times": ["0", "1000000"]}
#: Two plans an entity leaves within minutes, for one it stays in for a day.
QUICK = HistoryTracked(
    "plan",
    (
        ("basic", (("pro", "0.01"), ("team", "0.99"))),
        ("pro", (("basic", "0.01"), ("team", "0.99"))),
        ("team", (("basic", "0.5"), ("pro", "0.5"))),
    ),
)
QUICKLY = DwellFamilyDeclaration(
    "plan", (("team", ExponentialDeclaration("1", None)),), ExponentialDeclaration("0.0005", None)
)
#: The rows that keep an entity in the two quick plans, and the bundle's own, in millionths.
KEEP = {"basic": {"pro": 999_999, "team": 1}, "pro": {"basic": 999_999, "team": 1}}
OWN = {"basic": {"pro": 10_000, "team": 990_000}, "pro": {"basic": 10_000, "team": 990_000}}


def _quick(lag: Optional[Histogram] = LATE, **opened: Dict[str, Any]) -> Any:
    """Ticks of a day over the two quick plans: 2,000 steps a day while an entity stays in them."""
    held = world("TIMESTAMP", rows=200, entities=60, tracked=(QUICK,), reasons=None, untracked=None)
    cont = held.continuation(ContinuedHistory(emit=EXPOSE, dwell=QUICKLY))
    opens = {ROW: {**WIDE, "by": ["plan"]}, **opened}
    return _in_memory(held, cont, opens, LogicalKind.DATE, DAY, lag, 60)


def _brief(lag: Optional[Histogram] = LATE) -> Any:
    """Ticks of a day over one dwell of 43 seconds, where an entity ends within minutes."""
    held = world("TIMESTAMP", rows=120, entities=40)
    cont = held.continuation(
        ContinuedHistory(
            emit=EXPOSE,
            dwell=ExponentialDeclaration("0.0005", None),
            end=Hazard(per_year="200000"),
        )
    )
    return _in_memory(held, cont, {HAZARD: ANY}, LogicalKind.TIMESTAMP, DAY, lag, 40)


def _stored(tick: int, *given: Tuple[str, Dict[str, str], Any]) -> List[bytes]:
    """The lines of a log an earlier version wrote, which judged none of these on the cap."""
    return [
        Entry(
            seq,
            tick,
            "person",
            key,
            tuple(sorted(group.items())),
            value if isinstance(value, int) else tuple(sorted(value.items())),
        ).line()
        for seq, (key, group, value) in enumerate(given, start=1)
    ]


def _rows(rows: Dict[str, Dict[str, int]]) -> List[Tuple[str, Dict[str, str], Any]]:
    return [(ROW, {"plan": plan}, row) for plan, row in rows.items()]


@pytest.mark.parametrize(
    ("build", "tick", "added", "own"),
    [
        (_quick, 2, _rows(KEEP), _rows(OWN)),
        # Of tick 1: by the second, every entity has ended.
        (_brief, 1, [(HAZARD, {}, 0)], [(HAZARD, {}, 1000)]),
    ],
    ids=["row", "hazard"],
)
def test_an_entry_that_adds_steps_is_refused_and_a_stored_one_is_undone_by_the_bundles_own(
    build: Any, tick: int, added: List[Any], own: List[Any]
) -> None:
    assert max(_peaks(build(), 6)) < 200
    made = build()
    for key, group, value in added:
        verdict = made.book.propose(key, group, value, tick=tick)
        assert verdict.status == REFUSED and verdict.entry is None
        assert "4096 steps in one tick" in verdict.reason
        assert made.book.propose(key, group, value, tick=tick, author="archetype").entry is None
    # The clone an earlier version took them in stops, and the refusal of the tick says what to do.
    assert made.book.load(_stored(tick, *added)) == []
    with pytest.raises(FluxError) as stopped:
        _peaks(made, 9)
    assert stopped.value.code.code == "FLX-3406" and "clone entry add" in str(stopped.value)
    freed = build()
    assert freed.book.load(_stored(tick, *added)) == []
    for key, group, value in own:
        verdict = freed.book.propose(key, group, value, tick=tick)
        assert verdict.status == ACCEPTED, verdict.reason
        freed.book.record(verdict.entry)
    assert max(_peaks(freed, 6)) < 200


def test_the_same_entries_are_taken_where_every_tick_has_room_for_them() -> None:
    # With no lag a later tick reads one day, 2,000 steps at most.
    made = _quick(lag=None)
    for key, group, value in _rows(KEEP):
        verdict = made.book.propose(key, group, value, tick=2)
        assert verdict.status == ACCEPTED, verdict.reason
        made.book.record(verdict.entry)
    assert 1000 < max(_peaks(made, 5)) <= MAX_STEPS_PER_TICK
    made = _brief(lag=None)
    verdict = made.book.propose(HAZARD, {}, 0, tick=2)
    assert verdict.status == ACCEPTED, verdict.reason


def test_a_hazard_of_the_bundles_or_above_is_taken_whatever_the_dwell() -> None:
    made = _brief()
    for value, status in ((999, REFUSED), (1000, ACCEPTED), (5000, ACCEPTED)):
        assert made.book.propose(HAZARD, {}, value, tick=2).status == status


def test_the_bundles_own_row_is_taken_as_whole_millionths_hold_it() -> None:
    made = _quick()
    for moved, status in ((0, ACCEPTED), (1, REFUSED), (-1, REFUSED)):
        row = {"pro": 10_000 + moved, "team": 990_000 - moved}
        assert made.book.propose(ROW, {"plan": "basic"}, row, tick=2).status == status


def test_the_bundles_own_row_is_taken_when_it_holds_shares_below_a_millionth() -> None:
    # Each state takes a millionth at least, so the largest gives up three.
    rare = tuple((name, "0.0000001") for name in ("pro", "two", "three"))
    plans = HistoryTracked(
        "plan",
        (
            ("basic", (("team", "0.9999997"), *rare)),
            ("team", (("basic", "1"),)),
            *((name, (("team", "1"),)) for name, _ in rare),
        ),
    )
    held = world("TIMESTAMP", tracked=(plans,), reasons=None, untracked=None)
    cont = held.continuation(ContinuedHistory(emit=EXPOSE, dwell=QUICKLY))
    opens = {ROW: {**WIDE, "by": ["plan"]}}
    made = _in_memory(held, cont, opens, LogicalKind.DATE, DAY, LATE, 1)
    for team, pro, status in ((999_997, 1, ACCEPTED), (999_996, 2, REFUSED)):
        row = {"team": team, "pro": pro, "two": 1, "three": 1}
        verdict = made.book.propose(ROW, {"plan": "basic"}, row, tick=2)
        assert verdict.status == status, verdict.reason


def test_a_row_of_a_column_that_no_rate_reads_is_taken() -> None:
    # The dwell and the end read the plan alone, so how an entity is billed changes none of its steps.
    held = world("TIMESTAMP", rows=200, entities=60, untracked=None, reasons=RARELY)
    cont = held.continuation(ContinuedHistory(emit=EXPOSE, dwell=BY_PLAN))
    billed = {**WIDE, "by": ["billing"]}
    row = {"monthly": 999_999, "quarterly": 1}
    by_billing = {**ANY, "by": ["billing"]}
    for opened, status in (({}, ACCEPTED), ({RATE: by_billing}, REFUSED)):
        opens = {BILLED: billed, ROW: {**WIDE, "by": ["plan"]}, **opened}
        made = _in_memory(held, cont, opens, LogicalKind.DATE, DAY, LATE, 1)
        verdict = made.book.propose(BILLED, {"billing": "annual"}, row, tick=2)
        assert verdict.status == status, verdict.reason
        plan = {"pro": 999_999, "team": 1}
        assert made.book.propose(ROW, {"plan": "basic"}, plan, tick=2).status == REFUSED


def test_a_row_in_force_already_is_taken_again() -> None:
    # It changes no step, and a model that gives the same answer each cadence is answered as before.
    made = _quick()
    assert made.book.load(_stored(2, (ROW, {"plan": "basic"}, KEEP["basic"]))) == []
    again = made.book.propose(ROW, {"plan": "basic"}, KEEP["basic"], tick=3)
    assert again.status == ACCEPTED
    other = {"pro": 500_000, "team": 500_000}
    assert made.book.propose(ROW, {"plan": "basic"}, other, tick=3).status == REFUSED
    assert made.book.propose(ROW, {"plan": "pro"}, KEEP["pro"], tick=3).status == REFUSED


def test_a_stored_rate_past_the_cap_leaves_no_room_for_a_row() -> None:
    # The bundle's dwells leave room and a rate an earlier version took does not, until it is slowed.
    made = _quick(None, **{RATE: {**ANY, "by": ["plan"]}})
    assert made.book.load(_stored(2, (RATE, {"plan": "pro"}, 3000))) == []
    kept = (ROW, {"plan": "basic"}, KEEP["basic"])
    assert made.book.propose(*kept, tick=3).status == REFUSED
    slower = made.book.propose(RATE, {"plan": "pro"}, 1500, tick=3)
    assert slower.entry is not None, slower.reason
    made.book.record(slower.entry)
    assert made.book.propose(*kept, tick=3).status == ACCEPTED


def test_a_rate_that_slows_a_dwell_makes_no_room_for_a_row() -> None:
    # A rate of 1000 is always taken again, and the row would then meet the bundle's dwell.
    made = _quick(**{RATE: {**ANY, "by": ["plan"]}})
    for plan in ("basic", "pro"):
        slower = made.book.propose(RATE, {"plan": plan}, 100, tick=2)
        made.book.record(slower.entry)
    verdict = made.book.propose(ROW, {"plan": "basic"}, KEEP["basic"], tick=3)
    assert verdict.status == REFUSED and "at the bundle's rate or a faster one" in verdict.reason


def test_a_row_is_judged_as_it_is_held_after_its_caps() -> None:
    made = _quick(**{ROW: {"klPerDecision": "0.1", "by": ["plan"]}})
    assert made.book.propose(ROW, {"plan": "basic"}, KEEP["basic"], tick=2).status == REFUSED
    roomy = _quick(None, **{ROW: {"klPerDecision": "0.1", "by": ["plan"]}})
    held = roomy.book.propose(ROW, {"plan": "basic"}, KEEP["basic"], tick=2)
    assert held.status == PULLED_BACK
