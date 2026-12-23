# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The keys of an exported history: each version a clone added has its own (KERNEL-SPEC-2 section 8.8).

The rows a continued history gains are its inserts. They go by start, entity, then version, and the one
at place ``p`` takes the key of row ``N + p``, ``N`` the recorded rows. The place counts every insert
the clone makes, so a version keeps its key in every later export and in the export of a fork. Every
other column the contract keeps unique goes on in the same way, and one that cannot is refused.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, List, Tuple

import pytest

from flux_engine.clone import continued_key, export_clone, fork_clone, start_clone, step_clone
from flux_engine.clone import export as export_mod
from flux_engine.clone.keys import key_rule
from flux_engine.clone.plan_lines import _key_column, _repeated_by_history, key_rule_of
from flux_engine.core.errors import FluxError
from flux_engine.stages.layout import RunLayout
from flux_engine.stages.verify import verify
from tests.clone._recorded import EVENTS, Recorded, build, key_type, prepare, tracked_model
from tests.clone.test_run import _world_of
from tests.clone.test_verify import VARIANTS
from tests.stages._fleet import HISTORY, NAMESPACE, rows

pytestmark = pytest.mark.integration

KEY = "vehicle_sk"
TICKS = 16
_Row = Dict[str, Any]


def _started(base: Path, ticks: int = TICKS, **options: Any) -> Tuple[Recorded, Path]:
    held = build(base, **options)
    start_clone(
        held.bundle, run_id=held.run_id, state_dir=held.state, clone_dir=base / "clone", ticks=ticks
    )
    return held, base / "clone"


def _exported(clone: Path, to: Path, **options: Any) -> List[_Row]:
    report = export_clone(clone, to=to, **options)
    return rows(RunLayout.for_state_dir(to, report.run_id), HISTORY)


def _split(held: Recorded, table: List[_Row]) -> Tuple[List[_Row], List[_Row]]:
    """The exported rows of the recorded run's versions, and those of the versions the clone added.

    A recorded version is named by its entity and its start, which an entity never has twice.
    """
    named = {(row["vehicle_id"], row["valid_from"]) for row in _recorded(held)}
    old = [row for row in table if (row["vehicle_id"], row["valid_from"]) in named]
    return old, [row for row in table if row not in old]


def _recorded(held: Recorded) -> List[_Row]:
    return rows(RunLayout.for_state_dir(held.state, held.run_id), HISTORY)


@pytest.mark.parametrize("kind", ["INT", "STRING", "UUID"])
def test_each_added_version_takes_the_key_of_its_place_among_the_inserts(
    kind: str, tmp_path: Path
) -> None:
    held, clone = _started(tmp_path, **tracked_model(), **key_type(HISTORY, KEY, kind))
    table = _exported(clone, tmp_path / "out")
    keys = [row[KEY] for row in table]
    assert len(set(keys)) == len(keys), f"{len(keys) - len(set(keys))} versions repeat a key"
    old, added = _split(held, table)
    assert len(added) > 10
    assert sorted(row[KEY] for row in old) == sorted(row[KEY] for row in _recorded(held))
    rule = key_rule_of(HISTORY, _world_of(held).streams[0].history_outcome)
    assert rule.genesis_rows == len(old)
    # Vehicle ids follow the entities, so they order them.
    added.sort(key=lambda row: (row["valid_from"], row["vehicle_id"]))
    assert [(row[KEY],) for row in added] == [continued_key(rule, p) for p in range(len(added))]


@pytest.mark.parametrize("name", sorted(VARIANTS))
def test_a_version_keeps_its_key_in_every_later_export(name: str, tmp_path: Path) -> None:
    """A lag can hold back a version that starts before one already exported: it must not push it on."""
    held, clone = _started(tmp_path, **VARIANTS[name])
    known: Dict[Tuple[Any, Any], Any] = {}
    for through in range(1, TICKS + 1, 3):
        table = _exported(clone, tmp_path / f"out-{through}", through=through)
        assert len({row[KEY] for row in table}) == len(table)
        found = {(row["vehicle_id"], row["valid_from"]): row[KEY] for row in table}
        assert {version: found[version] for version in known} == known, through
        known = found
    assert len(known) > len(_recorded(held))


def test_a_version_that_waits_on_a_lag_holds_its_place(tmp_path: Path) -> None:
    """The places an export leaves free are those of the versions it does not hold yet: they fill in.

    The dwell is shorter than the lag, so an entity takes several steps behind one that waits.
    """
    block = {"histories": [{"emit": HISTORY, "dwell": {"mean": "2"}}]}
    held, clone = _started(tmp_path, block=block, **VARIANTS["tracked levels and a lag"])
    rule = key_rule_of(HISTORY, _world_of(held).streams[0].history_outcome)
    _, early = _split(held, _exported(clone, tmp_path / "early"))
    until = max(row["valid_from"] for row in early)
    step_clone(clone, ticks=2 * TICKS)
    _, late = _split(held, _exported(clone, tmp_path / "late"))
    started = [row for row in late if row["valid_from"] <= until]
    started.sort(key=lambda row: (row["valid_from"], row["vehicle_id"]))
    assert len(started) > len(early)
    assert [(row[KEY],) for row in started] == [continued_key(rule, p) for p in range(len(started))]
    held_then = {(row["vehicle_id"], row["valid_from"]): row[KEY] for row in early}
    held_now = {(row["vehicle_id"], row["valid_from"]): row[KEY] for row in started}
    assert {version: held_now[version] for version in held_then} == held_then


def test_the_export_of_a_fork_has_the_keys_of_the_clone_it_was_made_from(tmp_path: Path) -> None:
    held, clone = _started(tmp_path, **VARIANTS["tracked levels and a lag"])
    fork = tmp_path / "fork"
    fork_clone(clone, clone_dir_new=fork, at=7)
    assert _exported(fork, tmp_path / "at") == _exported(clone, tmp_path / "to", through=7)
    step_clone(fork, ticks=TICKS - 7)
    table = _exported(fork, tmp_path / "on")
    assert table == _exported(clone, tmp_path / "whole")
    assert len({row[KEY] for row in table}) == len(table) > len(_recorded(held))


def test_the_exported_run_verifies(tmp_path: Path) -> None:
    held, clone = _started(tmp_path, **tracked_model())
    report = export_clone(clone, to=tmp_path / "out")
    result = verify(held.bundle, run_id=report.run_id, state_dir=tmp_path / "out")
    assert result.exit_code == 0, result.stderr


def test_an_export_whose_added_versions_repeat_a_key_fails_verify(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The history has versions, so no relationship counts its surrogate key: the key is checked on its own."""
    held, clone = _started(tmp_path, **tracked_model())
    made = export_mod.inserted_keys

    def repeated(pair: Any) -> Any:
        return {
            column: dict.fromkeys(keys, next(iter(keys.values())))
            for column, keys in made(pair).items()
        }

    monkeypatch.setattr(export_mod, "inserted_keys", repeated)
    report = export_clone(clone, to=tmp_path / "out")
    table = rows(RunLayout.for_state_dir(tmp_path / "out", report.run_id), HISTORY)
    distinct = len({row[KEY] for row in table})
    assert distinct < len(table)
    result = verify(held.bundle, run_id=report.run_id, state_dir=tmp_path / "out")
    assert result.exit_code == 1
    assert f"{HISTORY} key ({KEY}): unique {distinct} of {len(table)}" in result.stderr


# -- the other unique keys ---------------------------------------------------------------------------

SECOND = "row_ref"


def _unique(column: str, kind: str = "", *, read_by_events: bool = False) -> Dict[str, Any]:
    """The tracked history with *column* a unique key too, added as *kind* when it is not there."""

    def contract(document: Dict[str, Any]) -> None:
        for item in document["exposes"]:
            here = item["exposeId"] == HISTORY
            if kind and (here or (read_by_events and item["exposeId"] == EVENTS)):
                added = {"name": column, "type": kind, "required": here}
                item["contract"]["schema"].append(added)
            if here:
                entity = {"name": "second", "type": "unique", "expr": column}
                item["semantics"]["entities"].append(entity)

    return {**tracked_model(), "contract": contract}


@pytest.mark.parametrize("kind", ["INT", "STRING", "UUID"])
def test_each_added_version_takes_its_own_value_of_every_unique_key(
    kind: str, tmp_path: Path
) -> None:
    held, clone = _started(tmp_path, **_unique(SECOND, kind))
    report = export_clone(clone, to=tmp_path / "out")
    table = rows(RunLayout.for_state_dir(tmp_path / "out", report.run_id), HISTORY)
    old, added = _split(held, table)
    assert len(added) > 10
    for column in (KEY, SECOND):
        values = [row[column] for row in table]
        assert len(set(values)) == len(values), column
        assert sorted(row[column] for row in old) == sorted(r[column] for r in _recorded(held))
    early = _exported(clone, tmp_path / "early", through=TICKS // 2)
    late = {(row["vehicle_id"], row["valid_from"]): row[SECOND] for row in table}
    assert len(old) < len(early) < len(table)
    assert all(late[row["vehicle_id"], row["valid_from"]] == row[SECOND] for row in early)
    plan = _world_of(held).streams[0].history_plan
    assert plan.relations is not None
    rule = key_rule(
        HISTORY,
        (SECOND,),
        {SECOND: _key_column(plan.column_plan(SECOND))},
        genesis_rows=len(old),
        identifier=None if kind == "INT" else plan.relations.driver(SECOND),  # type: ignore[arg-type]
    )
    added.sort(key=lambda row: (row["valid_from"], row["vehicle_id"]))
    assert [(row[SECOND],) for row in added] == [continued_key(rule, p) for p in range(len(added))]
    result = verify(held.bundle, run_id=report.run_id, state_dir=tmp_path / "out")
    assert result.exit_code == 0, result.stderr


def test_a_unique_key_with_no_room_is_refused_by_plan_at_the_start_and_at_an_export(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``commissioned_on`` is spread over a declared range. A clone from before the check still steps on."""
    from flux_engine.clone import plan_lines
    from flux_engine.clone import run as run_mod
    from flux_engine.stages.plan import plan

    options = _unique("commissioned_on")
    target = prepare(tmp_path, name="planned", **options)
    refused = plan(target, state_dir=tmp_path / "planned-state")
    assert refused.exit_code == 1 and "FLX-3403" in refused.stderr
    assert f"continuation ({HISTORY}).commissioned_on" in refused.stderr
    assert "take the unique entity off the column" in refused.stderr
    with monkeypatch.context() as earlier:
        earlier.setattr(plan_lines, "check_new_clone", lambda _checked: None)
        held = build(tmp_path, **options)
    where: Dict[str, Any] = {"run_id": held.run_id, "state_dir": held.state}
    with pytest.raises(FluxError, match="commissioned_on") as at_start:
        start_clone(held.bundle, **where, clone_dir=tmp_path / "refused", ticks=1)
    assert at_start.value.code.code == "FLX-3403" and not (tmp_path / "refused").exists()
    with monkeypatch.context() as earlier:
        earlier.setattr(run_mod, "check_version_keys", lambda *_: ())
        start_clone(held.bundle, **where, clone_dir=tmp_path / "clone", ticks=4)
    assert step_clone(tmp_path / "clone", ticks=2).tick == 6
    with pytest.raises(FluxError, match="commissioned_on") as at_export:
        export_clone(tmp_path / "clone", to=tmp_path / "out")
    assert at_export.value.code.code == "FLX-3403" and not (tmp_path / "out" / "runs").exists()


def test_an_events_emit_that_reads_a_unique_key_of_the_history_is_refused(tmp_path: Path) -> None:
    from flux_engine.stages.plan import plan

    def simulation(document: Dict[str, Any]) -> None:
        columns = document["extensions"][NAMESPACE]["emits"][EVENTS]["fidelity"]["columns"]
        columns[SECOND] = {"range": {"min": "1", "max": "1000000"}}

    options = _unique(SECOND, "INT", read_by_events=True)
    target = prepare(tmp_path, simulation=simulation, **options)
    refused = plan(target, state_dir=tmp_path / "state")
    assert refused.exit_code == 1 and "FLX-3403" in refused.stderr
    assert f"continuation ({EVENTS}).{SECOND}" in refused.stderr


@pytest.mark.parametrize("column", ["valid_from", "vehicle_id"])
def test_a_unique_column_the_history_sets_is_no_key_to_go_on_with(
    column: str, tmp_path: Path
) -> None:
    """Two vehicles may change on one day, and every version of a vehicle has its id, before ``G`` or after it.

    The events emit carries the id, as it has to.
    """
    held, clone = _started(tmp_path, **_unique(column))
    stream = _world_of(held).streams[0]
    shared = _repeated_by_history(stream.cont.entry, stream.history_outcome)
    # So is the reference to a depot, which every version of a vehicle has too.
    assert shared == {"valid_from", "valid_to", "vehicle_id", "depot_id"}
    table = _exported(clone, tmp_path / "out")
    assert len(table) > len(_recorded(held))
    assert len({row[KEY] for row in table}) == len(table)
