# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The driver of a living clone: start, step, resume, pace, signals and replay (ADR 0043).

Every test starts from a recorded run of the small continuable fleet (``tests/clone/_recorded.py``)
that is planned and applied once for the module.
"""

from __future__ import annotations

import dataclasses
import json
import os
import shutil
import signal
import threading
import time
from datetime import date
from fractions import Fraction
from pathlib import Path
from types import SimpleNamespace
from typing import Any, List, Optional

import pytest

from flux_engine.clone import (
    CloneError,
    CloneUsageError,
    WallClock,
    clone_status,
    replay_clone,
    resume_clone,
    start_clone,
    step_clone,
)
from flux_engine.clone import run as run_module
from flux_engine.clone.directory import CloneDirectoryError, new_manifest
from flux_engine.clone.events import ContinuedEvent, EventCursor
from flux_engine.clone.keys import Reach, continued_key
from flux_engine.core.errors import FluxError
from flux_engine.generator.rows import written_rows
from flux_engine.seam.contract import LogicalKind
from flux_engine.seam.emit import block_lines
from flux_engine.stages.layout import RunLayout
from tests.clone._recorded import (
    EVENTS,
    Recorded,
    build,
    edit,
    events_column,
    events_key_type,
    timestamp_chain,
    tracked_model,
)
from tests.stages._fleet import HISTORY

pytestmark = pytest.mark.integration

DAY_MS = 86_400_000
HOUR_MS = 3_600_000


@pytest.fixture(scope="module")
def recorded(tmp_path_factory: pytest.TempPathFactory) -> Recorded:
    return build(tmp_path_factory.mktemp("recorded"))


def _start(held: Recorded, where: Path, name: str, **options: Any) -> Any:
    return start_clone(
        held.bundle,
        run_id=held.run_id,
        state_dir=held.state,
        clone_dir=where / name,
        **options,
    )


def _joined(clone: Path, upto: int) -> bytes:
    """The stream bytes of ticks 1 to *upto*, one file."""
    folder = clone / "segments" / "streams" / EVENTS
    return b"".join((folder / f"{k:012d}.ndjson").read_bytes() for k in range(1, upto + 1))


class _HalfDriver:
    """Some of a driver's methods, and not the rest."""

    def bind(self, clone_dir: Path) -> None: ...

    def before_tick(self, tick: int, kernel: Any) -> Any: ...


@pytest.mark.parametrize(
    ("given", "lacks"),
    [
        ("scenario", "bind, before_tick"),
        (object(), "bind, before_tick"),
        (_HalfDriver(), "held_through"),
        (_HalfDriver, "an instance"),
    ],
)
def test_a_start_refuses_what_is_no_driver_before_it_writes_anything(
    recorded: Recorded, tmp_path: Path, given: Any, lacks: str
) -> None:
    with pytest.raises(TypeError) as refused:
        _start(recorded, tmp_path, "c", ticks=1, agentic=given)
    assert "agentic" in str(refused.value) and lacks in str(refused.value)
    assert not list(tmp_path.iterdir()), "no clone directory, whole or half made"


class FakeClock:
    """A wall clock that only moves when it is told to, or slept on."""

    def __init__(self, *, world_ms: int = 0, jump: float = 0.0, on_sleep: Any = None) -> None:
        self.now = 0.0
        self.jump = jump
        self.world_ms = world_ms
        self.slept: List[float] = []
        self.on_sleep = on_sleep

    def monotonic(self) -> float:
        self.now += self.jump
        return self.now

    def sleep(self, seconds: float) -> None:
        self.slept.append(seconds)
        self.now += seconds
        if self.on_sleep is not None:
            self.on_sleep()

    def now_ms(self) -> int:
        return self.world_ms

    def clock(self) -> WallClock:
        return WallClock(self.monotonic, self.sleep, self.now_ms)


def test_the_head_is_the_same_for_one_run_single_steps_and_any_split(
    recorded: Recorded, tmp_path: Path
) -> None:
    whole = _start(recorded, tmp_path, "whole", ticks=12)
    assert whole.tick == 12 and whole.stopped == "ticks"
    single = _start(recorded, tmp_path, "single", ticks=1)
    for _ in range(11):
        single = step_clone(tmp_path / "single", ticks=1)
    split = _start(recorded, tmp_path, "split", ticks=2)
    split = step_clone(tmp_path / "split", ticks=3)
    split = step_clone(tmp_path / "split", ticks=7)
    assert whole.head == single.head == split.head
    assert whole.rows == single.rows == split.rows
    assert len({whole.clone_id, single.clone_id, split.clone_id}) == 3
    assert clone_status(tmp_path / "split").head == whole.head


@pytest.mark.slow
def test_the_head_after_a_thousand_ticks_is_the_same_for_one_run_and_for_parts(
    recorded: Recorded, tmp_path: Path
) -> None:
    whole = _start(recorded, tmp_path, "whole", tick_ms=HOUR_MS, ticks=1000)
    assert whole.tick == 1000 and sum(whole.rows.values()) > 0
    _start(recorded, tmp_path, "parts", tick_ms=HOUR_MS, ticks=1)
    for ticks in (6, 93, 400):
        step_clone(tmp_path / "parts", ticks=ticks)
    parts = resume_clone(tmp_path / "parts", ticks=500)
    assert (parts.tick, parts.head, parts.rows) == (1000, whole.head, whole.rows)


def test_the_rows_are_the_same_at_any_tick_size(recorded: Recorded, tmp_path: Path) -> None:
    days = _start(recorded, tmp_path, "days", tick_ms=DAY_MS, ticks=40)
    hours = _start(recorded, tmp_path, "hours", tick_ms=HOUR_MS, ticks=40 * 24)
    joined = _joined(tmp_path / "days", 40)
    assert joined and joined == _joined(tmp_path / "hours", 40 * 24)
    assert days.rows == hours.rows
    assert days.head != hours.head  # the leaves are per tick, so the tick size is in the head
    # The first row is genesis's row N + 1: the key goes on from the genesis rows.
    first = json.loads(joined.splitlines()[0])
    assert first[0] == recorded_rows(recorded) + 1


def recorded_rows(held: Recorded) -> int:
    layout = RunLayout.for_state_dir(held.state, held.run_id)
    return len(layout.emit_path(EVENTS).read_bytes().splitlines())


def test_the_head_is_the_same_at_every_pace(recorded: Recorded, tmp_path: Path) -> None:
    heads = set()
    for name, pace, world_ms in (
        ("max", "max", 0),
        ("real", "realtime", 0),
        ("fast", "x3600", 0),
        ("live", "live", 10**15),
    ):
        fake = FakeClock(world_ms=world_ms)
        report = _start(
            recorded, tmp_path, name, tick_ms=2000, pace=pace, ticks=5, clock=fake.clock()
        )
        heads.add(report.head)
        if pace == "realtime":
            assert sum(fake.slept) == pytest.approx(10.0)
        if pace == "live":
            assert not fake.slept  # a live run far behind the wall clock catches up at once
    assert len(heads) == 1


def test_behind_fail_refuses_a_tick_a_whole_tick_late(recorded: Recorded, tmp_path: Path) -> None:
    late = FakeClock(jump=10.0)  # each look at the clock is ten seconds on; a tick is one second
    with pytest.raises(CloneError, match="late"):
        _start(
            recorded,
            tmp_path,
            "refused",
            tick_ms=1000,
            pace="x1",
            ticks=3,
            behind="fail",
            clock=late.clock(),
        )
    waits = FakeClock(jump=10.0)
    report = _start(
        recorded, tmp_path, "waits", tick_ms=1000, pace="x1", ticks=3, clock=waits.clock()
    )
    assert report.tick == 3  # without --behind fail it catches up and never skips a tick


@pytest.mark.parametrize("step_ms", [HOUR_MS, -HOUR_MS], ids=["forward", "back"])
def test_a_step_of_the_wall_clock_does_not_move_a_live_tick(
    recorded: Recorded, tmp_path: Path, step_ms: int
) -> None:
    g_ms = _world_of(recorded, tick_ms=2000).g_ms
    fake = FakeClock(world_ms=g_ms)  # the time of day is G at the start: tick k is due k * 2 s on

    def step() -> None:
        fake.world_ms += step_ms  # the wall clock is set an hour on, or back, at every sleep

    fake.on_sleep = step
    report = _start(
        recorded,
        tmp_path,
        "stepped",
        tick_ms=2000,
        pace="live",
        ticks=5,
        behind="fail",
        clock=fake.clock(),
    )
    assert report.tick == 5
    assert sum(fake.slept) == pytest.approx(10.0)


def test_a_live_clone_catches_up_after_the_machine_sleeps(
    recorded: Recorded, tmp_path: Path
) -> None:
    g_ms = _world_of(recorded, tick_ms=2000).g_ms
    fake = FakeClock(world_ms=g_ms)
    asleep = [
        0.0
    ]  # seconds the machine slept: the time of day and the boot clock moved, not monotonic

    def nap() -> None:
        if not asleep[0]:
            asleep[0] = 60.0
            fake.world_ms += 60_000

    fake.on_sleep = nap
    clock = WallClock(
        fake.monotonic, fake.sleep, fake.now_ms, since_boot=lambda: fake.now + asleep[0]
    )
    with pytest.raises(CloneError, match="late"):
        _start(
            recorded,
            tmp_path,
            "napped",
            tick_ms=2000,
            pace="live",
            ticks=5,
            behind="fail",
            clock=clock,
        )


def test_the_live_clock_counts_a_sleep_of_the_machine_and_a_fake_clock_stands_for_it() -> None:
    assert WallClock().elapsed() >= 0
    assert WallClock(lambda: 7.0).elapsed() == 7.0
    assert WallClock(lambda: 7.0, since_boot=lambda: 9.0).elapsed() == 9.0


def test_a_sigterm_mid_run_commits_the_tick_in_hand_and_stops(
    recorded: Recorded, tmp_path: Path
) -> None:
    before = signal.getsignal(signal.SIGTERM), signal.getsignal(signal.SIGINT)
    fake = FakeClock(on_sleep=lambda: os.kill(os.getpid(), signal.SIGTERM))
    report = _start(
        recorded, tmp_path, "term", tick_ms=2000, pace="realtime", ticks=9, clock=fake.clock()
    )
    assert report.stopped == "signal" and report.tick == 1
    assert (signal.getsignal(signal.SIGTERM), signal.getsignal(signal.SIGINT)) == before
    # The pause is a stop at a tick boundary: stepping on reaches the head of an unbroken run.
    resumed = step_clone(tmp_path / "term", ticks=8)
    whole = _start(recorded, tmp_path, "whole", tick_ms=2000, ticks=9)
    assert resumed.head == whole.head


def test_a_stop_flag_set_by_the_clock_stops_after_the_tick(
    recorded: Recorded, tmp_path: Path
) -> None:
    stop = threading.Event()
    fake = FakeClock(on_sleep=stop.set)
    report = _start(
        recorded,
        tmp_path,
        "flag",
        tick_ms=2000,
        pace="x1",
        ticks=9,
        clock=fake.clock(),
        stop=stop,
    )
    assert report.stopped == "signal" and report.tick == 1


def test_replay_passes_with_the_true_head_and_refuses_another(
    recorded: Recorded, tmp_path: Path
) -> None:
    report = _start(recorded, tmp_path, "c", ticks=10)
    options = dict(run_id=recorded.run_id, state_dir=recorded.state, through=10)
    assert replay_clone(recorded.bundle, assert_head=report.head, **options) == report.head
    wrong = "sha256:" + "0" * 64
    with pytest.raises(FluxError, match="asserted head") as refused:
        replay_clone(recorded.bundle, assert_head=wrong, **options)
    # The refusal names the tick and the two heads, and nothing the records hold beyond them.
    assert refused.value.code.code == "FLX-3407"
    assert f"tick 10: the recomputed head is {report.head}" in str(refused.value)
    assert "tick size P1D" in str(refused.value)  # the head depends on it, so the refusal says it
    assert wrong in str(refused.value)
    assert clone_status(tmp_path / "c").tick == 10  # a replay never touches the clone directory


def test_a_changed_segment_byte_or_leaf_line_is_refused_on_step(
    recorded: Recorded, tmp_path: Path
) -> None:
    first = _start(recorded, tmp_path, "seg", ticks=40)
    assert first.rows[EVENTS] > 0
    folder = tmp_path / "seg" / "segments" / "streams" / EVENTS
    busy = next(p for p in sorted(folder.glob("*.ndjson")) if p.stat().st_size)
    data = bytearray(busy.read_bytes())
    data[2] = ord("9") if data[2] != ord("9") else ord("8")
    busy.write_bytes(bytes(data))
    with pytest.raises(FluxError, match="does not hold") as held:
        step_clone(tmp_path / "seg", ticks=1)
    assert held.value.code.code == "FLX-3408"

    _start(recorded, tmp_path, "leaf", ticks=3)
    leaves = tmp_path / "leaf" / "leaves.ndjson"
    lines = leaves.read_bytes().split(b"\n")
    # One hex digit of tick 2's stream digest, so the line is still valid JSON of the same shape.
    mark = lines[2].index(b"sha256:") + len(b"sha256:")
    lines[2] = (
        lines[2][:mark]
        + (b"1" if lines[2][mark : mark + 1] != b"1" else b"2")
        + lines[2][mark + 1 :]
    )
    json.loads(lines[2])
    leaves.write_bytes(b"\n".join(lines))
    with pytest.raises(FluxError, match="does not hold") as again:
        step_clone(tmp_path / "leaf", ticks=1)
    assert again.value.code.code == "FLX-3408"


def test_regeneration_names_the_first_tick_that_differs(
    recorded: Recorded, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _start(recorded, tmp_path, "regen", ticks=3)
    original = run_module._Stream.tick_bytes

    def changed(self: Any, end_ms: int) -> bytes:
        made = original(self, end_ms)
        return made + b"[0]\n" if end_ms == self.cont.horizon * DAY_MS + 3 * DAY_MS else made

    monkeypatch.setattr(run_module._Stream, "tick_bytes", changed)
    # From genesis every tick is regenerated; a step from the tick-3 checkpoint regenerates none.
    with pytest.raises(FluxError, match="tick 3") as moved:
        resume_clone(tmp_path / "regen", ticks=1, from_genesis=True)
    assert moved.value.code.code == "FLX-3407"
    assert str(moved.value).count("sha256:") == 2  # the regenerated leaf and the recorded one


def test_a_bundle_that_is_not_the_runs_is_refused(recorded: Recorded, tmp_path: Path) -> None:
    moved = tmp_path / "moved"
    shutil.copytree(recorded.bundle, moved)
    edit(moved, lambda document: document["spec"].update(seed=43))
    with pytest.raises(FluxError) as caught:
        start_clone(
            moved,
            run_id=recorded.run_id,
            state_dir=recorded.state,
            clone_dir=tmp_path / "x",
            ticks=1,
        )
    assert caught.value.code.code == "FLX-2101"
    assert not (tmp_path / "x").exists()
    # Stepping an existing clone checks the bundle again.
    _start(recorded, tmp_path, "ok", ticks=1)
    with pytest.raises(FluxError) as again:
        step_clone(tmp_path / "ok", ticks=1, bundle_dir=moved)
    assert again.value.code.code == "FLX-2101"


def test_a_step_past_the_reach_is_refused(tmp_path: Path) -> None:
    held = build(tmp_path, name="reach", last_day="2026-01-10")
    refused = None
    try:
        start_clone(
            held.bundle,
            run_id=held.run_id,
            state_dir=held.state,
            clone_dir=tmp_path / "past",
            ticks=20,
        )
    except FluxError as error:
        refused = error
    assert refused is not None and refused.code.code == "FLX-3403"
    assert "reach" in str(refused) and not (tmp_path / "past").exists()
    stopped = start_clone(
        held.bundle, run_id=held.run_id, state_dir=held.state, clone_dir=tmp_path / "ok"
    )
    assert stopped.stopped == "reach" and stopped.tick == 10
    assert clone_status(tmp_path / "ok").reach is not None


def test_a_bundle_with_no_block_is_refused_naming_what_is_missing(tmp_path: Path) -> None:
    held = build(tmp_path, name="plain", block=None)
    with pytest.raises(FluxError) as caught:
        start_clone(
            held.bundle,
            run_id=held.run_id,
            state_dir=held.state,
            clone_dir=tmp_path / "x",
            ticks=1,
        )
    assert caught.value.code.code == "FLX-3403"
    assert "continuation" in str(caught.value)


def test_a_clone_with_no_reach_needs_a_stop_at_pace_max(recorded: Recorded, tmp_path: Path) -> None:
    with pytest.raises(CloneUsageError, match="--ticks or --until"):
        _start(recorded, tmp_path, "endless")
    # A bad pace, a stop given twice and a bad count are usage errors, never a record that fails.
    with pytest.raises(CloneUsageError):
        run_module.parse_pace("sideways")
    with pytest.raises(CloneUsageError, match="two ways"):
        _start(recorded, tmp_path, "twice", ticks=1, to=0)
    with pytest.raises(CloneUsageError, match="--through"):
        replay_clone(
            recorded.bundle,
            run_id=recorded.run_id,
            state_dir=recorded.state,
            through=-1,
            assert_head="sha256:" + "0" * 64,
        )
    assert issubclass(CloneUsageError, CloneError)


def test_to_stops_at_the_last_tick_that_ends_by_it(recorded: Recorded, tmp_path: Path) -> None:
    with pytest.raises(CloneUsageError, match="at or before G"):
        _start(recorded, tmp_path, "to", to=run_module.parse_instant("2025-12-31"))
    assert not (tmp_path / "to").exists()
    report = _start(recorded, tmp_path, "to", to=run_module.parse_instant("2025-12-31T12:00:00Z"))
    assert report.tick == 0
    later = step_clone(tmp_path / "to", to=run_module.parse_instant("2026-01-05"))
    assert later.tick == 5 and later.stopped == "ticks"


# -- the adapter: an event put through the driver's row builder is genesis's row ------------------


def _adapter_equals_genesis(recorded: Recorded) -> "set[Any]":
    world = run_module._genesis(
        recorded.bundle,
        run_id=recorded.run_id,
        state_dir=recorded.state,
        simulation_id=None,
        zone=None,
        tick_ms=DAY_MS,
    )
    stream = world.streams[0]
    layout = RunLayout.for_state_dir(recorded.state, recorded.run_id)
    lines = block_lines(layout.emit_path(EVENTS).read_bytes())
    assert len(lines) > 100
    from flux_engine.clone.events import ContinuedEvent

    def days(text: Optional[str]) -> int:
        assert text is not None
        return (date.fromisoformat(text) - date(1970, 1, 1)).days

    # A genesis event names the version row it is about by that row's id (vehicle_id is a key of
    # the history's rows, not of its entities, so an entity's index is not id - 1). A continued event
    # is about the entity's open (last) version, so only an event of a last version is a fair
    # comparison: the entity is the one whose last version carries that id.
    id_column = stream.position["vehicle_id"]
    before_map, after_map = dict(stream.entry.before), dict(stream.entry.after)
    before_of = [next(c for c, t in before_map.items() if t == name) for name in stream.tracked]
    after_of = [next(c for c, t in after_map.items() if t == name) for name in stream.tracked]
    entity_of = {stream._carry(entity)[id_column]: entity for entity in stream.cursors}
    assert len(entity_of) == len(stream.cursors), "a last version's id names one entity"
    compared = 0
    seen: set = set()
    for index in range(len(lines)):
        row = json.loads(lines[index])
        if row[1] not in entity_of:
            continue
        compared += 1
        # The levels a tracked column held, as the events emit's mapped columns say them: the row's
        # own cells are what genesis wrote, and the adapter must write them back.
        before = tuple(row[stream.names.index(column)] for column in before_of)
        after = tuple(row[stream.names.index(column)] for column in after_of)
        seen.update(after)
        event = ContinuedEvent(
            entity=entity_of[row[1]],
            version=0,
            about=0,
            op=row[2],
            word="u",
            instant=days(row[3]),
            lag=0,
            record=days(row[4]),
            before=None if row[2] == "c" else before,
            after=after,
        )
        stream.genesis_rows, stream.placed = index, 0
        framed, _ = run_module.frame_block(
            written_rows(stream.plan, stream.rows_of([event])),
            stream.outcome.expose,
            first_row=index,
        )
        assert framed == lines[index], index
    assert compared > 20, "enough events of a last version were compared"
    return seen


def test_an_event_of_genesis_through_the_adapter_is_the_genesis_line(recorded: Recorded) -> None:
    _adapter_equals_genesis(recorded)


def test_an_event_of_genesis_through_the_adapter_is_the_genesis_line_with_a_tracked_column(
    tmp_path: Path,
) -> None:
    held = build(tmp_path, name="tracked", **tracked_model())
    stream = _world_of(held).streams[0]
    assert list(stream.tracked) == ["model"]
    assert len(_adapter_equals_genesis(held)) > 1, "the compared events carry real levels"


# -- the world a clone steps: its keys, its end rows, its caps and its reach ----------------------


def _world_of(held: Recorded, *, tick_ms: int = DAY_MS) -> Any:
    return run_module._genesis(
        held.bundle,
        run_id=held.run_id,
        state_dir=held.state,
        simulation_id=None,
        zone=None,
        tick_ms=tick_ms,
    )


def test_the_key_of_each_continued_row_is_the_one_the_rule_gives(
    recorded: Recorded, tmp_path: Path
) -> None:
    """``continued_key`` is the room check, so it must name the key ``rows_of`` really wrote."""
    _start(recorded, tmp_path, "keys", ticks=40)
    stream = _world_of(recorded).streams[0]
    lines = _joined(tmp_path / "keys", 40).splitlines()
    assert len(lines) > 5
    for place, line in enumerate(lines):
        assert (json.loads(line)[0],) == continued_key(stream.rule, place), place


def test_a_tick_past_the_key_room_is_refused_before_a_row_is_placed(recorded: Recorded) -> None:
    stream = _world_of(recorded).streams[0]
    room = stream.rule.room
    assert room is not None and room > 10**9
    stream.placed = room - 1  # one row of room is left, and the first tick holds more
    with pytest.raises(FluxError) as refused:
        stream.tick_bytes(stream.cont.horizon * DAY_MS + 40 * DAY_MS)
    assert refused.value.code.code == "FLX-3403"
    assert stream.placed == room - 1


FINAL_MODEL = {"mode": "finalVersion", "share": "0.25", "column": "model", "value": "scrapped"}
MODELS = {"model": {"levels": {"sedan": "0.5", "van": "0.3", "truck": "0.2", "scrapped": "0"}}}


def test_a_final_version_d_holds_the_version_it_leaves_as_its_before_image(tmp_path: Path) -> None:
    """Genesis reads ``before`` at the row before the final version, which holds the end value."""
    held = build(tmp_path, name="final", end=FINAL_MODEL, columns=MODELS)
    stream = _world_of(held).streams[0]
    end = stream.cont.entry.end
    assert end is not None and end.mode == "finalVersion" and end.column == "model"
    carried = {entity: stream._carry(entity)[stream.position["model"]] for entity in stream.cursors}
    entity = next(iter(carried))
    assert carried[entity] != "scrapped"
    final = ContinuedEvent(
        entity=entity,
        version=1,
        about=1,
        op="d",
        word="d",
        instant=20_454,
        lag=0,
        record=20_454,
        before=(),
        after=None,
    )
    row = stream.rows_of([final])[0]
    assert row[stream.names.index("before_model")] == carried[entity]
    assert row[stream.names.index("after_model")] is None


def test_a_tick_of_more_steps_than_the_cap_for_one_entity_is_refused_at_runtime(
    recorded: Recorded, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Each call of ``advance_events`` counts its own steps, so the tick adds them up."""
    monkeypatch.setattr(run_module, "check_step_rate", lambda *_a, **_k: None)
    stream = _world_of(recorded).streams[0]
    entity = next(iter(stream.cursors))
    stream.cursors = {entity: stream.cursors[entity]}
    calls: List[int] = []

    def tiny(_stream: Any, cursor: EventCursor, **_options: Any) -> Any:
        calls.append(1)
        if len(calls) > 5000:
            return None, cursor
        steps = dataclasses.replace(cursor.steps, version=cursor.steps.version + 1)
        event = ContinuedEvent(
            entity=entity,
            version=steps.version,
            about=steps.version,
            op="u",
            word="u",
            instant=1,
            lag=0,
            record=1,
            before=(),
            after=(),
        )
        return event, EventCursor(steps, 1)

    monkeypatch.setattr(run_module, "advance_events", tiny)
    with pytest.raises(FluxError) as refused:
        stream.events_through(10**15)
    assert refused.value.code.code == "FLX-3406"
    assert f"entity {entity}" in str(refused.value) and "4096" in str(refused.value)
    assert len(calls) == 4097  # the first call past the cap, and no further


def test_a_tick_longer_than_the_reach_holds_when_no_change_is_past_it(tmp_path: Path) -> None:
    quiet = {"histories": [{"emit": HISTORY, "dwell": {"mean": "1000000", "open": "0.1"}}]}
    held = build(tmp_path, name="quiet", last_day="2026-01-10", block=quiet)
    world = _world_of(held, tick_ms=30 * DAY_MS)
    assert world.reach is not None
    assert world.g_ms + 30 * DAY_MS > world.reach.until
    data, _leaf = world.step(1)  # the tick ends past the reach; no change or record does
    assert data[EVENTS] == b""


def test_a_change_past_the_reach_is_refused_as_it_is_taken_and_a_record_as_it_is_written() -> None:
    noon = 20_454 * DAY_MS + 12 * HOUR_MS
    reach = Reach(noon, "vehicle_change", "changed_at")
    check = run_module.check_change_reach
    check(reach, noon, chain_kind=LogicalKind.TIMESTAMP, emit="h")
    with pytest.raises(FluxError) as same_day:  # the reach's own day, an hour past it
        check(reach, noon + HOUR_MS, chain_kind=LogicalKind.TIMESTAMP, emit="h")
    assert same_day.value.code.code == "FLX-3403" and "a change" in str(same_day.value)
    # A DATE record is its day's midnight: the reach's day holds it, the next day does not.
    run_module.check_record_reach(reach, 20_454, date_kind=LogicalKind.DATE, emit="h")
    with pytest.raises(FluxError, match="a record"):
        run_module.check_record_reach(reach, 20_455, date_kind=LogicalKind.DATE, emit="h")
    check(None, noon * 9, chain_kind=LogicalKind.TIMESTAMP, emit="h")  # no reach refuses nothing


def test_the_rows_with_a_reach_are_the_same_at_any_tick_size(tmp_path: Path) -> None:
    held = build(tmp_path, name="rows", last_day="2026-01-10")
    days = _start(held, tmp_path, "days", tick_ms=DAY_MS)
    hours = _start(held, tmp_path, "hours", tick_ms=HOUR_MS)
    assert days.stopped == hours.stopped == "reach"
    # With no stop given a run ends at the last tick that ends by the reach, so a finer tick ends
    # later: the reach falls part way through the last day, which the day tick cannot reach and
    # the hour tick can. The two cover the same world time only up to the day run's last tick end,
    # so the rows are compared over that span (the hour run's later ticks hold the rest).
    span = days.tick * 24
    assert days.tick == 10 and span < hours.tick < span + 24
    assert days.rows[EVENTS] > 0
    same = _joined(tmp_path / "hours", span)
    assert _joined(tmp_path / "days", days.tick) == same
    assert days.rows[EVENTS] == len(same.splitlines())


def test_a_clone_that_is_not_the_one_recorded_is_a_directory_refusal() -> None:
    manifest = new_manifest(
        clone="sha256:" + "11" * 32,
        plan_digest="sha256:" + "22" * 32,
        g_ms=0,
        tick_ms=DAY_MS,
        input_digest="sha256:" + "33" * 32,
        genesis="sha256:" + "44" * 32,
        kernel="0.2.0",
        streams=["a"],
    )
    world = SimpleNamespace(
        block_digest="sha256:" + "11" * 32,
        plan_digest="sha256:" + "22" * 32,
        run_digest="sha256:" + "44" * 32,
        input_digest="sha256:" + "33" * 32,
        g_ms=0,
        streams=[SimpleNamespace(expose_id="a")],
    )
    run_module._require_same_clone(world, manifest)
    for member, other in (("plan_digest", "sha256:" + "55" * 32), ("g_ms", 1)):
        with pytest.raises(CloneDirectoryError) as moved:
            run_module._require_same_clone(
                SimpleNamespace(**{**vars(world), member: other}), manifest
            )
        assert moved.value.code.code == "FLX-3408"
    with pytest.raises(CloneDirectoryError, match="streams"):
        run_module._require_same_clone(SimpleNamespace(**{**vars(world), "streams": []}), manifest)


# -- one row, at any tick size, whatever its key ---------------------------------------------------

SPAN = (DAY_MS, 6 * HOUR_MS, HOUR_MS)


def _same_rows_at_every_tick(held: Recorded, tmp_path: Path) -> int:
    """Run at P1D, PT6H and PT1H with no stop: each ends at its reach with no refusal.

    The streams are one file over the span all three cover; that file's line count is returned.
    """
    reports = {tick: _start(held, tmp_path, f"t{tick}", tick_ms=tick) for tick in SPAN}
    assert {report.stopped for report in reports.values()} == {"reach"}
    shared = min(report.tick * tick for tick, report in reports.items())
    joined = [_joined(tmp_path / f"t{tick}", shared // tick) for tick, report in reports.items()]
    assert joined[0] == joined[1] == joined[2]
    return len(joined[0].splitlines())


def test_a_date_chain_with_day_before_stops_at_its_reach_with_no_refusal(tmp_path: Path) -> None:
    held = build(tmp_path, name="daybefore", last_day="2026-01-10", history={"chain": "dayBefore"})
    assert _same_rows_at_every_tick(held, tmp_path) > 0


def test_a_timestamp_chain_under_a_date_column_stops_at_a_reach_mid_day(tmp_path: Path) -> None:
    held = build(
        tmp_path,
        name="midday",
        ranges=[(HISTORY, "valid_to", "between '2023-01-01T00:00:00Z' and '2026-01-10T12:00:00Z'")],
        **timestamp_chain(),
    )
    assert _same_rows_at_every_tick(held, tmp_path) > 0
    # A tick's lookahead is the rest of the day it ends in, so no tick is run that could write a
    # change after the reach: the last tick ends before the day of the reach.
    assert _start(held, tmp_path, "last", tick_ms=HOUR_MS).tick == 10 * 24 - 1


def test_a_lag_that_moves_records_past_the_tick_changes_no_row(tmp_path: Path) -> None:
    held = build(
        tmp_path,
        name="lag",
        last_day="2026-01-10",
        simulation=lambda d: d["extensions"]["com.agentics.flux/1"]["events"][0].update(
            {"lag": {"bins": ["0", "3", "9"], "binWeights": ["0.5", "0.5"]}}
        ),
    )
    assert _same_rows_at_every_tick(held, tmp_path) > 0


@pytest.mark.parametrize("kind", ["STRING", "UUID"])
def test_an_events_emit_with_an_identifier_key_starts_and_each_key_is_the_rules(
    tmp_path: Path, kind: str
) -> None:
    held = build(tmp_path, name=kind.lower(), **events_key_type(kind))
    report = _start(held, tmp_path, "keys", ticks=60)
    assert report.rows[EVENTS] > 5
    stream = _world_of(held).streams[0]
    for place, line in enumerate(_joined(tmp_path / "keys", 60).splitlines()):
        assert (json.loads(line)[0],) == continued_key(stream.rule, place), place


HIDDEN = events_column(
    "seen_hidden", "DATE", {"range": {"min": "2023-01-01", "max": "2025-12-31"}}, hidden=True
)


def test_a_hidden_column_of_the_events_emit_is_not_written(tmp_path: Path) -> None:
    held = build(tmp_path, name="hidden", **HIDDEN)
    report = _start(held, tmp_path, "h", ticks=60)
    assert report.rows[EVENTS] > 5
    genesis = RunLayout.for_state_dir(held.state, held.run_id).emit_path(EVENTS)
    width = len(json.loads(genesis.read_bytes().splitlines()[0]))
    for line in _joined(tmp_path / "h", 60).splitlines():
        assert len(json.loads(line)) == width


def test_an_event_of_genesis_through_the_adapter_is_the_genesis_line_with_a_hidden_column(
    tmp_path: Path,
) -> None:
    held = build(tmp_path, name="hidden-adapter", **HIDDEN)
    _adapter_equals_genesis(held)


# -- what a start checks before it makes anything -----------------------------------------------


def test_a_refused_start_leaves_no_directory_and_a_retry_works(
    recorded: Recorded, tmp_path: Path
) -> None:
    where = tmp_path / "refused"
    for options in ({}, {"pace": "sideways"}, {"ticks": -1}, {"ticks": 1, "to": 0}):
        with pytest.raises(CloneUsageError):
            start_clone(
                recorded.bundle,
                run_id=recorded.run_id,
                state_dir=recorded.state,
                clone_dir=where,
                **options,
            )
        assert not where.exists() or not any(where.iterdir())
    retry = start_clone(
        recorded.bundle,
        run_id=recorded.run_id,
        state_dir=recorded.state,
        clone_dir=where,
        ticks=2,
    )
    assert retry.tick == 2


def test_a_start_with_to_past_the_reach_leaves_no_directory(tmp_path: Path) -> None:
    held = build(tmp_path, name="toreach", last_day="2026-01-10")
    with pytest.raises(FluxError) as refused:
        _start(held, tmp_path, "past", to=run_module.parse_instant("2026-03-01"))
    assert refused.value.code.code == "FLX-3403"
    assert not (tmp_path / "past").exists()


@pytest.mark.parametrize("text", ["x1e999999999", "x1e3", "x" + "9" * 40, "x0", "x-1", "x1/0", "x"])
def test_a_pace_that_is_not_a_plain_number_is_refused_fast(text: str) -> None:
    started = time.monotonic()
    with pytest.raises(CloneUsageError):
        run_module.parse_pace(text)
    assert time.monotonic() - started < 1


def test_the_paces_a_person_writes_are_read() -> None:
    assert run_module.parse_pace("x3600").factor == 3600
    assert run_module.parse_pace("x0.5").factor == Fraction(1, 2)
    assert run_module.parse_pace("x1/4").factor == Fraction(1, 4)


# -- the pre-check reads the window one advance can cover --------------------------------------


def test_a_timestamp_chain_under_a_date_column_is_refused_at_start_by_the_pre_check(
    tmp_path: Path,
) -> None:
    dense = {"histories": [{"emit": HISTORY, "dwell": {"mean": "0.000174"}}]}  # about 15 seconds
    held = build(tmp_path, name="dense", block=dense, **timestamp_chain())
    with pytest.raises(FluxError) as refused:
        _world_of(held, tick_ms=HOUR_MS)  # the tick is an hour; the lookahead is the whole day
    assert refused.value.code.code == "FLX-3406"
    # The message names the window it checked, which is the tick widened to whole days, and no
    # shorter tick helps: a day is already more than 4096 of these dwells.
    assert "widened to whole days" in str(refused.value)
    assert "tick of at most" not in str(refused.value) and "raise the mean to at least" in str(
        refused.value
    )
    with pytest.raises(FluxError) as at_start:
        _start(held, tmp_path, "dense-clone", tick_ms=HOUR_MS, ticks=1)
    assert at_start.value.code.code == "FLX-3406"
    assert not (tmp_path / "dense-clone").exists()


def _lookahead(
    kind: LogicalKind, date_kind: LogicalKind, tick_ms: int, g_ms: int, **cont: Any
) -> int:
    held = SimpleNamespace(kind=kind, day_before=cont.get("day_before", False))
    return run_module.lookahead_units(held, date_kind, tick_ms, g_ms)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("kind", "date_kind", "tick", "g", "extra", "units"),
    [
        # TIMESTAMP chain under a DATE column: the first call runs from G to the end of the day
        # holding G + tick, a later one is a whole number of days.
        (LogicalKind.TIMESTAMP, LogicalKind.DATE, 6 * HOUR_MS, 18 * HOUR_MS, {}, 30 * HOUR_MS - 1),
        (LogicalKind.TIMESTAMP, LogicalKind.DATE, 6 * HOUR_MS, 0, {}, DAY_MS),
        (LogicalKind.TIMESTAMP, LogicalKind.DATE, DAY_MS, 0, {}, 2 * DAY_MS - 1),
        (LogicalKind.TIMESTAMP, LogicalKind.DATE, 30 * HOUR_MS, 6 * HOUR_MS, {}, 2 * DAY_MS),
        (LogicalKind.TIMESTAMP, LogicalKind.TIMESTAMP, 6 * HOUR_MS, 18 * HOUR_MS, {}, 6 * HOUR_MS),
        # A DATE chain counts days; dayBefore reaches one more on the first call only.
        (LogicalKind.DATE, LogicalKind.DATE, DAY_MS, 0, {}, 1),
        (LogicalKind.DATE, LogicalKind.DATE, DAY_MS, 0, {"day_before": True}, 2),
        (LogicalKind.DATE, LogicalKind.DATE, 6 * HOUR_MS, 0, {"day_before": True}, 1),
        (LogicalKind.DATE, LogicalKind.DATE, 3 * DAY_MS, 0, {}, 3),
    ],
)
def test_the_lookahead_is_the_longest_window_one_call_can_cover(
    kind: LogicalKind, date_kind: LogicalKind, tick: int, g: int, extra: Any, units: int
) -> None:
    assert _lookahead(kind, date_kind, tick, g, **extra) == units


def test_a_first_tick_from_an_unaligned_g_is_refused_by_the_pre_check_not_at_runtime(
    tmp_path: Path,
) -> None:
    chain = timestamp_chain()

    def at_18(document: Any) -> None:
        chain["simulation"](document)
        flux = document["extensions"]["com.agentics.flux/1"]
        flux["history"][0]["until"] = "2025-12-31T18:00:00Z"
        for name in ("valid_from", "valid_to"):
            flux["emits"][HISTORY]["fidelity"]["columns"][name]["range"][
                "max"
            ] = "2025-12-31T18:00:00Z"

    # A mean of 24192 ms-equivalents: 4096 of them cover a day (86400000 ms) but not the 30 hours
    # from 18:00 to the end of the next day, which the first tick of PT6H reaches.
    dense = {"histories": [{"emit": HISTORY, "dwell": {"mean": "0.00028"}}]}
    held = build(
        tmp_path, name="unaligned", block=dense, contract=chain["contract"], simulation=at_18
    )
    assert _world_of(held, tick_ms=HOUR_MS).g_ms % DAY_MS == 18 * HOUR_MS
    with pytest.raises(FluxError) as refused:
        _world_of(held, tick_ms=6 * HOUR_MS)
    assert refused.value.code.code == "FLX-3406" and "widened to whole days" in str(refused.value)
    with pytest.raises(FluxError) as at_start:
        _start(held, tmp_path, "unaligned-clone", tick_ms=6 * HOUR_MS, ticks=1)
    assert at_start.value.code.code == "FLX-3406"
    assert not (tmp_path / "unaligned-clone").exists()


# -- a stop between the last tick that can be written and the reach -------------------------------


@pytest.mark.parametrize("stop", ["ticks", "to"])
def test_a_stop_past_the_last_writable_tick_is_refused_up_front(tmp_path: Path, stop: str) -> None:
    held = build(
        tmp_path,
        name="between",
        ranges=[(HISTORY, "valid_to", "between '2023-01-01T00:00:00Z' and '2026-01-10T12:00:00Z'")],
        **timestamp_chain(),
    )
    # The last tick whose whole-day window ends by the reach is 239; tick 240 ends at midnight of
    # the day of the reach, by the reach itself, and a tick in between is refused mid-run today.
    options = (
        {"ticks": 240}
        if stop == "ticks"
        else {"to": run_module.parse_instant("2026-01-10T06:00:00Z")}
    )
    with pytest.raises(FluxError) as refused:
        _start(held, tmp_path, "between-clone", tick_ms=HOUR_MS, **options)
    assert refused.value.code.code == "FLX-3403"
    assert "tick 239" in str(refused.value) and "whole day" in str(refused.value)
    assert not (tmp_path / "between-clone").exists()
