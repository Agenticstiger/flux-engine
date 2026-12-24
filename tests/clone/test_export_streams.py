# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""An export of a clone whose history is read by two events emits, each with a lag of its own (ADR 0043).

A stream takes a change in when its own event of it is recorded, so by one tick two streams can know a
different number of an entity's changes. The export holds the changes both know. An event about any
other is left out of its emit and counted in the report, and an export of a later tick holds it.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any, Callable, Dict, List, NamedTuple, Optional

import pytest

from flux_engine.cli import main
from flux_engine.clone import (
    CloneExportError,
    EventsLeftOut,
    ExportReport,
    export_clone,
    start_clone,
    step_clone,
)
from flux_engine.clone import export as export_module
from flux_engine.clone.directory import CloneDirectory
from flux_engine.stages.layout import RunLayout
from flux_engine.stages.verify import verify
from tests.clone._recorded import (
    EVENTS,
    NAMESPACE,
    Recorded,
    build,
    second_events_emit,
    tracked_model,
)
from tests.stages._fleet import HISTORY, rows

pytestmark = pytest.mark.integration

TOO = "vehicle_change_too"
TICKS = 16
UP_TO_TEN = {"bins": ["0", "3", "10"], "binWeights": ["0.5", "0.5"]}
#: Longer than any clone here runs.
FAR_OFF = {"bins": ["400", "401"], "binWeights": ["1"]}
_Row = Dict[str, Any]


class Clone(NamedTuple):
    held: Recorded
    where: Path


def _started(base: Path, *lags: Optional[Dict[str, Any]], ops: Optional[List[str]] = None) -> Clone:
    """A clone at tick 16 of the tracked history, with one events emit for each of *lags* (``None`` for no lag).

    *ops* is the ``on`` list of the last of them.
    """
    second = second_events_emit(TOO)
    two = len(lags) > 1

    def simulation(document: Dict[str, Any]) -> None:
        if two:
            second["simulation"](document)
        entries = document["extensions"][NAMESPACE]["events"]
        for entry, lag in zip(entries, lags, strict=True):
            if lag is not None:
                entry["lag"] = lag
        if ops is not None:
            entries[-1]["on"] = ops

    contract: Optional[Callable[[Dict[str, Any]], None]] = second["contract"] if two else None
    held = build(base, simulation=simulation, contract=contract, **tracked_model())
    where = base / "clone"
    start_clone(held.bundle, run_id=held.run_id, state_dir=held.state, clone_dir=where, ticks=TICKS)
    return Clone(held, where)


@pytest.fixture(scope="module")
def lagged(tmp_path_factory: pytest.TempPathFactory) -> Clone:
    """Two streams with a lag of up to ten days, stepped on to tick 30: an export says its tick."""
    clone = _started(tmp_path_factory.mktemp("lagged"), UP_TO_TEN, UP_TO_TEN)
    step_clone(clone.where, ticks=14)
    return clone


def _verified(clone: Clone, report: ExportReport, to: Path) -> RunLayout:
    result = verify(clone.held.bundle, run_id=report.run_id, state_dir=to)
    assert result.exit_code == 0, result.stderr
    return RunLayout.for_state_dir(to, report.run_id)


def _lines(layout: RunLayout, emit: str) -> List[bytes]:
    return layout.emit_path(emit).read_bytes().splitlines(keepends=True)


def _written(clone: Clone, emit: str, through: int = TICKS) -> List[bytes]:
    """The lines of the recorded run's emit, then of the clone's stored ticks through *through*."""
    recorded = RunLayout.for_state_dir(clone.held.state, clone.held.run_id)
    found = _lines(recorded, emit)
    with CloneDirectory.open(clone.where) as directory:
        for tick in range(1, through + 1):
            stored = directory.read_stream_tick(emit, tick, limit=1 << 24)
            found += (stored or b"").splitlines(keepends=True)
    return found


def _keys(layout: RunLayout) -> Dict[Any, Any]:
    return {
        (row["vehicle_id"], row["valid_from"]): row["vehicle_sk"] for row in rows(layout, HISTORY)
    }


def test_two_streams_with_a_lag_export_the_changes_both_have_recorded(
    lagged: Clone, tmp_path: Path
) -> None:
    report = export_clone(lagged.where, to=tmp_path, through=TICKS)
    layout = _verified(lagged, report, tmp_path)
    left = {held.stream: held for held in report.events_left_out}
    assert set(left) == {EVENTS, TOO}, "each stream is ahead of the other on some vehicle"
    for name, other in ((EVENTS, TOO), (TOO, EVENTS)):
        written, exported = _written(lagged, name), _lines(layout, name)
        recorded = report.rows[name] - left[name].written + left[name].events
        assert left[name].events > 0 and left[name].waits_on == (other,)
        # What is left out is counted, and every other line is there as the clone wrote it, in its order.
        assert len(written) - len(exported) == left[name].events
        gone = set(written) - set(exported)
        assert exported == [line for line in written if line not in gone]
        assert exported[:recorded] == written[:recorded]
    document = report.as_document()["eventsLeftOut"]
    assert [entry["stream"] for entry in document] == [EVENTS, TOO]
    assert "has not recorded those changes yet" in document[0]["reason"]
    json.dumps(document)


def test_a_later_export_holds_the_events_left_out_before(lagged: Clone, tmp_path: Path) -> None:
    """Ten days on, each stream has recorded every change the other knew."""
    first = export_clone(lagged.where, to=tmp_path / "first", through=TICKS)
    later = export_clone(lagged.where, to=tmp_path / "later", through=TICKS + 11)
    layouts = [_verified(lagged, first, tmp_path / "first")]
    layouts.append(_verified(lagged, later, tmp_path / "later"))
    for name in (EVENTS, TOO):
        gone = set(_written(lagged, name)) - set(_lines(layouts[0], name))
        assert gone and gone <= set(_lines(layouts[1], name))


def test_what_a_stream_holds_back_moves_no_key(lagged: Clone, tmp_path: Path) -> None:
    """A version's key is its place by start among all the changes, as if none had a lag.

    By tick 27 every change that starts by tick 16 is recorded in both streams, so the later export
    gives the whole list, and the keys of its added versions count up from the recorded rows.
    """
    found: List[Dict[Any, Any]] = []
    for through in (TICKS, TICKS + 11):
        to = tmp_path / str(through)
        report = export_clone(lagged.where, to=to, through=through)
        found.append(_keys(RunLayout.for_state_dir(to, report.run_id)))
    now, later = found
    assert len(now) < len(later) and now.items() <= later.items()
    recorded = _keys(RunLayout.for_state_dir(lagged.held.state, lagged.held.run_id))
    until = max(start for _, start in now)
    # Vehicle ids follow the entities, so they order the changes of one day.
    places = sorted((start, vehicle) for vehicle, start in later.keys() - recorded.keys())
    whole = [(vehicle, start) for start, vehicle in places if start <= until]
    assert [later[version] for version in whole] == [
        len(recorded) + 1 + place for place in range(len(whole))
    ]
    assert len(whole) > len(now) - len(recorded), "some of them were held back at tick 16"


@pytest.mark.parametrize("lags", [(UP_TO_TEN,), (None, None)], ids=["one stream", "no lag"])
def test_streams_that_agree_export_every_stored_tick_whole(lags: Any, tmp_path: Path) -> None:
    clone = _started(tmp_path, *lags)
    report = export_clone(clone.where, to=tmp_path / "out")
    layout = _verified(clone, report, tmp_path / "out")
    assert report.events_left_out == () and report.as_document()["eventsLeftOut"] == []
    for name in (EVENTS, TOO)[: len(lags)]:
        assert _lines(layout, name) == _written(clone, name)


def test_a_stream_that_never_catches_up_is_named_and_the_history_stays_as_recorded(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """One stream has no lag and the other records nothing for more than a year."""
    clone = _started(tmp_path, None, FAR_OFF)
    out = tmp_path / "out"
    argv = ["clone", "export", str(clone.where), "--to", str(out)]
    assert main(argv) == 0
    text = capsys.readouterr().out
    recorded = RunLayout.for_state_dir(clone.held.state, clone.held.run_id)
    ahead = len(_written(clone, EVENTS)) - len(_lines(recorded, EVENTS))
    assert ahead > 0 and _written(clone, TOO) == _lines(recorded, TOO)
    (line,) = [line for line in text.splitlines() if line.startswith("events left out of ")]
    assert line.startswith(f"events left out of {EVENTS}: {ahead} of the {ahead} the clone wrote")
    assert f"because {TOO} reads the same history and has not recorded those changes yet" in line
    shutil.rmtree(out)
    layout = _verified(clone, export_clone(clone.where, to=out), out)
    for name in (EVENTS, TOO, HISTORY):
        assert _lines(layout, name) == _lines(recorded, name)


def test_a_change_a_stream_makes_no_event_of_does_not_wait_on_it(tmp_path: Path) -> None:
    """The second stream lists no ``u``, so it takes a change in at once, whatever its lag."""
    clone = _started(tmp_path, None, FAR_OFF, ops=["c", "d"])
    report = export_clone(clone.where, to=tmp_path / "out")
    layout = _verified(clone, report, tmp_path / "out")
    assert report.events_left_out == ()
    recorded = RunLayout.for_state_dir(clone.held.state, clone.held.run_id)
    assert report.rows[HISTORY] > len(_lines(recorded, HISTORY))
    assert _lines(layout, EVENTS) == _written(clone, EVENTS)


def test_the_report_says_of_several_streams_behind_that_one_or_more_wait() -> None:
    held = EventsLeftOut("a", 3, 9, ("b", "c"))
    assert held.text().startswith(
        "events left out of a: 3 of the 9 the clone wrote, because b, c read"
    )
    assert "each change is still to be recorded by one or more of them" in held.text()
    assert held.as_document()["waitsOn"] == ["b", "c"] and held.as_document()["written"] == 9


def test_stored_rows_that_are_not_the_events_the_clone_wrote_are_not_trimmed() -> None:
    rows = b"[1]\n[2]\n[3]\n"
    assert export_module._without(rows, frozenset({1}), 3) == b"[1]\n[3]\n"
    assert export_module._without(rows, frozenset(), 4) == rows
    with pytest.raises(CloneExportError, match="changed while it was exported"):
        export_module._without(rows, frozenset({1}), 4)
