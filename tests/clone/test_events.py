# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The events a continued history makes, their uncut lags and their record times (KERNEL-SPEC-2 section 8.8)."""

from __future__ import annotations

import json
from functools import lru_cache
from itertools import islice
from typing import Any, Dict, List, Optional

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from flux_engine.clone import (
    END_CLOSE,
    ContinuedEvent,
    EntityAtHorizon,
    EntityCursor,
    EventCursor,
    advance_events,
    continue_entity,
    continued_events,
    event_stream,
    horizon_states,
    read_continuation_block,
    record_order,
    record_times,
    start_cursor,
    start_events,
)
from flux_engine.core.errors import FluxError
from flux_engine.seam.contract import LogicalKind
from flux_engine.seam.history import Histogram
from flux_engine.seam.projections import EventsEntry
from tests.clone import _reference as ref
from tests.clone._world import (
    CLOSE,
    EVENTS,
    EXPOSE,
    SEAM,
    SEED,
    SIM,
    World,
    world,
)
from tests.kernel2 import reference as k2

pytestmark = pytest.mark.unit

ROOT = k2.root(SEAM, SEED)
#: A lag whose draws run to a year: a later event often records before an earlier one would.
WIDE = {"bins": ["0", "1", "30", "400"], "binWeights": ["0.4", "0.3", "0.3"]}
HAZARD = {"end": {"hazardPerYear": "0.8"}}
#: An instant, in the chain's unit, far past what these tests read (days, or milliseconds).
_FAR = 10**13


def _lag(raw: Dict[str, Any]) -> Histogram:
    return Histogram(tuple(raw["bins"]), tuple(raw["binWeights"]))


def _entry(lag: Optional[Dict[str, Any]] = WIDE, **changes: Any) -> EventsEntry:
    return EventsEntry(
        emit=EVENTS,
        of=EXPOSE,
        date="recorded_at",
        lag=None if lag is None else _lag(lag),
        **changes,
    )


@lru_cache(maxsize=None)
def _world(kind: str) -> World:
    return world(kind, end=CLOSE) if kind == "TIMESTAMP" else world(kind)


def _continuation(held: World) -> Any:
    block = read_continuation_block(
        {"histories": [{"emit": EXPOSE, **HAZARD}]}, histories=[held.entry], where="test"
    )
    return held.continuation(block.rule_for(EXPOSE))


def _events(
    held: World,
    entry: EventsEntry,
    date_kind: LogicalKind,
    state: EntityAtHorizon,
    limit: int = 20,
    **options: Any,
) -> List[ContinuedEvent]:
    cont = _continuation(held)
    stream = event_stream(cont, entry, date_kind=date_kind)
    steps = islice(continue_entity(cont, state), limit)
    return list(continued_events(stream, state, steps, **options))


def _states(held: World) -> List[EntityAtHorizon]:
    return list(horizon_states(_continuation(held), held.plan))


@pytest.mark.parametrize("kind", ["DATE", "TIMESTAMP"])
def test_a_lag_is_the_references_uncut_draw_at_position_zero_of_the_events_own_path(
    kind: str,
) -> None:
    held = _world(kind)
    entry = _entry()
    logical = held.kind
    for state in _states(held):
        for event in _events(held, entry, logical, state):
            assert event.lag == ref.lag(ROOT, SIM, EVENTS, event.entity, event.version, WIDE, kind)


def test_a_lag_is_not_cut_to_the_room_the_horizon_leaves() -> None:
    held = _world("DATE")
    seen = max(
        event.lag for state in _states(held) for event in _events(held, _entry(), held.kind, state)
    )
    # Lags run over the whole histogram, up to 399 days, long past any change after the horizon.
    assert seen > 100


def test_an_entry_with_no_lag_records_at_the_instant_of_the_change() -> None:
    held = _world("DATE")
    for state in _states(held):
        for event in _events(held, _entry(lag=None), held.kind, state):
            assert event.lag == 0 and event.record == event.instant


@pytest.mark.parametrize("kind", ["DATE", "TIMESTAMP"])
def test_record_times_are_the_references_and_never_go_back(kind: str) -> None:
    held = _world(kind)
    for state in _states(held):
        events = _events(held, _entry(), held.kind, state)
        records = [event.record for event in events]
        assert records == sorted(records)
        moments = [event.instant for event in events]
        lags = [event.lag for event in events]
        first = ref.first_record(_continuation(held).horizon, kind, kind)
        assert records == ref.record_times(moments, lags, first)
        assert records == record_times(moments, lags, first)


@pytest.mark.parametrize("kind", ["DATE", "TIMESTAMP"])
def test_the_previous_record_binds_where_a_later_event_would_record_earlier(kind: str) -> None:
    held = _world(kind)
    bound = 0
    for state in _states(held):
        previous: Optional[ContinuedEvent] = None
        for event in _events(held, _entry(), held.kind, state):
            if previous is not None and event.instant + event.lag < previous.record:
                assert event.record == previous.record
                bound += 1
            previous = event
    assert bound > 0


@pytest.mark.parametrize(("kind", "date"), [("DATE", "DATE"), ("TIMESTAMP", "TIMESTAMP")])
def test_every_record_falls_after_the_horizon_and_the_first_is_held_to_the_first_unit_after_it(
    kind: str, date: str
) -> None:
    held = _world(kind)
    first = ref.first_record(_continuation(held).horizon, kind, date)
    assert first == _continuation(held).horizon + 1
    for state in _states(held):
        for event in _events(held, _entry(lag=None), held.kind, state):
            assert event.record >= first > _continuation(held).horizon


def test_a_day_before_d_with_no_lag_is_held_to_the_day_after_the_horizon() -> None:
    # A closeLast d under dayBefore sits on the day before the end. An end one day after G is on G
    # itself, and its record cannot be on G: it is G + 1, the first day of the next tick.
    held = world("DATE", end=CLOSE, chain="dayBefore")
    block = read_continuation_block(
        {"histories": [{"emit": EXPOSE, "end": {"hazardPerYear": "400"}}]},
        histories=[held.entry],
        where="test",
    )
    cont = held.continuation(block.rule_for(EXPOSE))
    stream = event_stream(cont, _entry(lag=None), date_kind=LogicalKind.DATE)
    seen = 0
    for state in horizon_states(cont, held.plan):
        steps = list(islice(continue_entity(cont, state), 1))
        events = list(continued_events(stream, state, steps))
        if steps and steps[0].kind == END_CLOSE and steps[0].start == cont.horizon + 1:
            (event,) = events
            assert event.instant == cont.horizon and event.lag == 0
            assert event.record == cont.horizon + 1
            seen += 1
    assert seen > 0


def test_a_change_on_the_horizons_day_of_a_timestamp_chain_records_on_the_next_day_in_a_date_column() -> (
    None
):
    held = _world("TIMESTAMP")
    cont = _continuation(held)
    stream = event_stream(cont, _entry(lag=None), date_kind=LogicalKind.DATE)
    day = 86_400_000
    assert stream.first_record == cont.horizon // day + 1
    seen = 0
    for state in _states(held):
        for event in continued_events(stream, state, islice(continue_entity(cont, state), 10)):
            assert event.record == max(event.instant // day, stream.first_record)
            seen += event.instant // day == cont.horizon // day
    assert seen > 0


def test_the_rule_runs_over_the_events_a_stream_keeps() -> None:
    held = _world("DATE")
    for state in _states(held):
        everything = _events(held, _entry(), held.kind, state)
        only_updates = _events(held, _entry(on=("u",)), held.kind, state)
        kept = [event for event in everything if event.op == "u"]
        assert [(e.entity, e.version, e.op, e.lag) for e in only_updates] == [
            (e.entity, e.version, e.op, e.lag) for e in kept
        ]
        first = ref.first_record(_continuation(held).horizon, "DATE", "DATE")
        assert [e.record for e in only_updates] == ref.record_times(
            [e.instant for e in kept], [e.lag for e in kept], first
        )
        dropped = _events(
            held, _entry(), held.kind, state, keep=lambda event: event.version % 2 == 0
        )
        chosen = [event for event in everything if event.version % 2 == 0]
        assert [e.record for e in dropped] == ref.record_times(
            [e.instant for e in chosen], [e.lag for e in chosen], first
        )


def test_a_final_version_d_is_about_the_final_version_and_has_no_after() -> None:
    held = _world("DATE")
    ends = [
        event
        for state in _states(held)
        for event in _events(held, _entry(), held.kind, state)
        if event.op == "d"
    ]
    assert ends
    for event in ends:
        assert event.about == event.version and event.word == "d" and event.after is None
        assert event.before is not None and len(event.before) == len(held.entry.tracked)
        assert event.instant > _continuation(held).horizon


def test_a_close_last_d_is_about_the_last_version_and_takes_the_ordinal_one_past_it() -> None:
    held = _world("TIMESTAMP")
    ends = [
        event
        for state in _states(held)
        for event in _events(held, _entry(), held.kind, state)
        if event.op == "d"
    ]
    assert ends
    for event in ends:
        assert event.version == event.about + 1 and event.after is None
        assert event.lag == ref.lag(
            ROOT, SIM, EVENTS, event.entity, event.version, WIDE, "TIMESTAMP"
        )


def test_a_change_event_is_a_u_about_the_new_version_with_the_levels_on_each_side() -> None:
    held = _world("DATE")
    names = [tracked.column for tracked in held.entry.tracked]
    seen = set()
    for state in _states(held):
        steps = list(islice(continue_entity(_continuation(held), state), 20))
        events = _events(held, _entry(), held.kind, state)
        updates = [event for event in events if event.op == "u"]
        changes = [step for step in steps if step.kind in ("change", "untracked")]
        assert [e.about for e in updates] == [s.version for s in changes]
        previous = state.levels
        for event, step in zip(updates, changes, strict=True):
            assert event.before == previous and event.after == step.levels
            assert event.version == event.about and event.instant == step.start
            assert event.word == (names[step.reason] if step.reason is not None else "u")
            seen.add(event.word)
            previous = step.levels
    assert "u" in seen and seen & set(names)


def test_the_events_of_a_stream_go_by_record_time_entity_version_then_op() -> None:
    held = _world("DATE")
    everything: List[ContinuedEvent] = []
    for state in _states(held):
        everything += _events(held, _entry(), held.kind, state)
    ordered = sorted(everything, key=record_order)
    keys = [(e.record, e.entity, e.version, "cud".index(e.op)) for e in ordered]
    assert keys == sorted(keys)
    # Entities interleave: the order is the content's, whichever entity is read first.
    assert sorted(everything[::-1], key=record_order) == ordered
    assert len({e.entity for e in ordered[:10]}) > 1


def test_an_events_entry_of_another_history_a_bad_date_or_an_empty_lag_is_refused() -> None:
    held = _world("DATE")
    cont = _continuation(held)
    with pytest.raises(FluxError) as caught:
        event_stream(
            cont, EventsEntry(emit=EVENTS, of="other", date="d"), date_kind=LogicalKind.DATE
        )
    assert caught.value.code.code == "FLX-3403" and EVENTS in str(caught.value)
    with pytest.raises(FluxError, match="DATE or TIMESTAMP"):
        event_stream(cont, _entry(), date_kind=LogicalKind.STRING)
    empty = EventsEntry(emit=EVENTS, of=EXPOSE, date="d", lag=Histogram(("0", "5"), ("0",)))
    with pytest.raises(FluxError, match="no bin of weight above zero"):
        event_stream(cont, empty, date_kind=LogicalKind.DATE)


def test_a_timestamp_history_with_a_date_column_records_in_days() -> None:
    held = _world("TIMESTAMP")
    cont = _continuation(held)
    stream = event_stream(cont, _entry(), date_kind=LogicalKind.DATE)
    state = _states(held)[0]
    events = list(continued_events(stream, state, islice(continue_entity(cont, state), 10)))
    for event in events:
        assert event.record >= event.instant // 86_400_000
        assert event.lag == ref.lag(ROOT, SIM, EVENTS, event.entity, event.version, WIDE, "DATE")


@pytest.mark.parametrize("kind", ["DATE", "TIMESTAMP"])
def test_resuming_the_events_from_any_cursor_gives_the_events_of_one_uninterrupted_run(
    kind: str,
) -> None:
    held = _world(kind)
    cont = _continuation(held)
    stream = event_stream(cont, _entry(on=("u", "d")), date_kind=held.kind)
    checked = 0
    for state in _states(held):
        whole = list(islice(continued_events(stream, state, through=_FAR), 12))
        cursor = start_events(stream, start_cursor(cont, state))
        for taken in range(len(whole)):
            text = json.dumps(
                cursor.as_document(stream=stream), sort_keys=True, separators=(",", ":")
            )
            resumed = EventCursor.from_document(json.loads(text), stream=stream)
            assert resumed == cursor
            rest: List[ContinuedEvent] = []
            while len(rest) + taken < len(whole):
                found, resumed = advance_events(stream, resumed, through=_FAR)
                assert found is not None
                rest.append(found)
            assert rest == whole[taken:]
            _found, cursor = advance_events(stream, cursor, through=_FAR)
            checked += 1
    assert checked > 50


@pytest.mark.property
@settings(max_examples=80, deadline=None)
@given(
    moments=st.lists(st.integers(min_value=0, max_value=10_000), max_size=20),
    lags=st.lists(st.integers(min_value=0, max_value=10_000), max_size=20),
    previous=st.one_of(st.none(), st.integers(min_value=0, max_value=10_000)),
)
def test_record_times_never_go_back_and_equal_the_reference(
    moments: List[int], lags: List[int], previous: Optional[int]
) -> None:
    size = min(len(moments), len(lags))
    moments, lags = sorted(moments[:size]), lags[:size]
    found = record_times(moments, lags, previous)
    assert found == ref.record_times(moments, lags, previous)
    assert found == sorted(found)
    assert all(r >= m + d for r, m, d in zip(found, moments, lags, strict=True))
    if previous is not None and found:
        assert found[0] >= previous


def test_record_times_need_one_lag_for_each_instant() -> None:
    with pytest.raises(ValueError):
        record_times([1, 2], [1])


def _through(
    stream: Any, cursor: EventCursor, through: int, **options: Any
) -> "tuple[List[ContinuedEvent], EventCursor]":
    """Every event the stream keeps from *cursor* up to *through*, and the cursor where it stops."""
    found: List[ContinuedEvent] = []
    while True:
        event, cursor = advance_events(stream, cursor, through=through, **options)
        if event is None:
            return found, cursor
        found.append(event)


def test_a_feed_that_drops_every_event_returns_with_no_event_and_a_cursor() -> None:
    held = _world("DATE")
    cont = held.continuation(None)
    stream = event_stream(cont, _entry(lag=None, on=("d",)), date_kind=LogicalKind.DATE)
    state = _states(held)[0]
    start = start_events(stream, start_cursor(cont, state))
    reach = cont.horizon + 2000
    found, cursor = advance_events(stream, start, through=reach)
    assert found is None
    # Every change at or before the reach was taken and dropped; the next one lies past it.
    assert cursor.steps.change_at is not None and cursor.steps.change_at > reach
    assert cursor.steps.version > start.steps.version
    assert cursor.record == start.record
    # A feed *keep* drops entirely does the same, and so does an entry for no op the entity makes.
    kept, _ = advance_events(stream, start, through=reach, keep=lambda _event: False)
    assert kept is None
    every = event_stream(cont, _entry(lag=None), date_kind=LogicalKind.DATE)
    nothing, again = advance_events(
        every, start_events(every, start_cursor(cont, state)), through=reach, keep=lambda _e: False
    )
    assert nothing is None and again.steps.change_at is not None and again.steps.change_at > reach


def test_continued_events_without_steps_needs_through_and_returns_with_it() -> None:
    held = _world("DATE")
    cont = held.continuation(None)
    stream = event_stream(cont, _entry(lag=None, on=("d",)), date_kind=LogicalKind.DATE)
    state = _states(held)[0]
    with pytest.raises(TypeError, match="through"):
        next(continued_events(stream, state))
    assert list(continued_events(stream, state, through=cont.horizon + 2000)) == []
    every = event_stream(cont, _entry(lag=None), date_kind=LogicalKind.DATE)
    got = list(continued_events(every, state, through=cont.horizon + 2000))
    assert got and all(event.instant <= cont.horizon + 2000 for event in got)
    assert (
        list(continued_events(every, state, through=cont.horizon + 2000, keep=lambda _event: False))
        == []
    )


@pytest.mark.parametrize("kind", ["DATE", "TIMESTAMP"])
def test_resuming_from_the_cursor_a_stop_returns_gives_the_events_of_a_later_through(
    kind: str,
) -> None:
    held = _world(kind)
    cont = _continuation(held)
    unit = 1 if kind == "DATE" else 86_400_000
    checked = 0
    for entry in (_entry(on=("u", "d")), _entry(lag=None, on=("d",)), _entry(on=("u",))):
        stream = event_stream(cont, entry, date_kind=held.kind)
        for state in _states(held):
            start = start_events(stream, start_cursor(cont, state))
            early, late = cont.horizon + 300 * unit, cont.horizon + 1500 * unit
            first, stopped = _through(stream, start, early)
            resumed, _ = _through(
                stream,
                EventCursor.from_document(stopped.as_document(stream=stream), stream=stream),
                late,
            )
            whole, _ = _through(stream, start, late)
            assert first + resumed == whole
            assert all(event.instant <= late for event in whole)
            checked += len(whole)
    assert checked > 50


def test_an_entity_that_ended_stops_whatever_through_is() -> None:
    held = _world("DATE")
    cont = _continuation(held)
    stream = event_stream(cont, _entry(lag=None, on=("d",)), date_kind=LogicalKind.DATE)
    ended = 0
    for state in _states(held):
        start = start_events(stream, start_cursor(cont, state))
        found, cursor = _through(stream, start, _FAR)
        if any(event.op == "d" for event in found):
            ended += 1
            assert cursor.steps.ended
            assert advance_events(stream, cursor, through=_FAR) == (None, cursor)
    assert ended > 0


def _steps_document(stream: Any, **changes: Any) -> Dict[str, Any]:
    cont = stream.history
    document: Dict[str, Any] = {
        "entity": "0",
        "version": 1,
        "levels": ["basic", "annual"],
        "origin": str(cont.horizon),
        "changeAt": str(cont.horizon + 9),
        "ended": False,
        "block": cont.block,
    }
    return {**document, **changes}


def _stream() -> Any:
    held = _world("DATE")
    return event_stream(_continuation(held), _entry(), date_kind=held.kind)


@pytest.mark.parametrize("bad", [12, 12.0, True, None])
def test_an_events_cursor_document_of_the_wrong_type_is_refused_naming_the_field(bad: Any) -> None:
    stream = _stream()
    steps = _steps_document(stream)
    good = {"steps": steps, "record": str(stream.first_record), "block": stream.history.block}
    assert EventCursor.from_document(good, stream=stream).record == stream.first_record
    with pytest.raises(ValueError, match="record"):
        EventCursor.from_document({**good, "record": bad}, stream=stream)
    with pytest.raises(ValueError, match="steps"):
        EventCursor.from_document({**good, "steps": [steps]}, stream=stream)
    with pytest.raises(ValueError, match="ended"):
        EventCursor.from_document({**good, "steps": {**steps, "ended": "false"}}, stream=stream)


def test_an_events_cursor_document_that_is_out_of_range_or_of_another_block_is_refused() -> None:
    stream = _stream()
    steps = _steps_document(stream)
    good = {"steps": steps, "record": str(stream.first_record), "block": stream.history.block}
    for text in ("-1", "01", " 7", str(2**64)):
        with pytest.raises(ValueError, match="record"):
            EventCursor.from_document({**good, "record": text}, stream=stream)
    # A record before G+ is one the stream never gives: records are held to it.
    with pytest.raises(ValueError, match="record"):
        EventCursor.from_document({**good, "record": str(stream.first_record - 1)}, stream=stream)
    with pytest.raises(ValueError, match="block"):
        EventCursor.from_document({**good, "block": "sha256:" + "0" * 64}, stream=stream)
    missing = {key: value for key, value in good.items() if key != "block"}
    with pytest.raises(ValueError, match="block"):
        EventCursor.from_document(missing, stream=stream)
    # The steps are read as an entity cursor reads them: the block they carry is the one in use,
    # and a changeAt not after the origin is refused.
    with pytest.raises(ValueError, match="block"):
        EventCursor.from_document(
            {**good, "steps": _steps_document(stream, block="sha256:" + "1" * 64)}, stream=stream
        )
    with pytest.raises(ValueError, match="changeAt"):
        EventCursor.from_document(
            {**good, "steps": _steps_document(stream, changeAt=str(stream.history.horizon))},
            stream=stream,
        )


def test_an_events_cursor_writes_its_record_as_a_string_and_its_block() -> None:
    stream = _stream()
    cursor = EventCursor(
        EntityCursor(2**63 + 1, 1, ("basic", "annual"), stream.history.horizon, None),
        stream.first_record + 2**60,
    )
    document = cursor.as_document(stream=stream)
    assert document["record"] == str(cursor.record) and document["block"] == stream.history.block
    assert document["steps"]["entity"] == str(2**63 + 1)
    assert EventCursor.from_document(json.loads(json.dumps(document)), stream=stream) == cursor


# -- the step cap ---------------------------------------------------------------------------------------


def _dense() -> "tuple[Any, Any, EntityAtHorizon]":
    """A stream over a history whose versions last a day or so after ``G``."""
    held = _world("DATE")
    block = read_continuation_block(
        {"histories": [{"emit": EXPOSE, "dwell": {"mean": "1"}}]},
        histories=[held.entry],
        where="test",
    )
    cont = held.continuation(block.rule_for(EXPOSE))
    stream = event_stream(cont, _entry(lag=None, on=("u", "d")), date_kind=held.kind)
    return stream, cont, next(horizon_states(cont, held.plan))


def test_a_feed_that_drops_every_event_is_refused_past_the_cap_of_steps_in_a_call() -> None:
    stream, cont, state = _dense()
    start = start_events(stream, start_cursor(cont, state))
    through = cont.horizon + 10_000
    with pytest.raises(FluxError) as caught:
        advance_events(stream, start, through=through, keep=lambda _e: False)
    error = caught.value
    assert error.code.code == "FLX-3406"
    assert EXPOSE in str(error) and str(state.entity) in str(error) and str(through) in str(error)
    # A call whose cap is above the count passes, and a smaller one is refused at exactly the count.
    found, cursor = advance_events(
        stream, start, through=through, keep=lambda _e: False, max_steps=10**6
    )
    assert found is None and cursor.steps.change_at is not None and cursor.steps.change_at > through
    taken = cursor.steps.version - start.steps.version
    assert taken > 4096
    assert advance_events(
        stream, start, through=through, keep=lambda _e: False, max_steps=taken
    ) == (None, cursor)
    with pytest.raises(FluxError, match="FLX-3406"):
        advance_events(stream, start, through=through, keep=lambda _e: False, max_steps=taken - 1)


def test_a_feed_that_keeps_events_takes_one_step_a_call_and_is_not_capped() -> None:
    stream, cont, state = _dense()
    cursor = start_events(stream, start_cursor(cont, state))
    for _ in range(5000):
        found, cursor = advance_events(stream, cursor, through=_FAR)
        assert found is not None
    assert cursor.steps.version > 4096
