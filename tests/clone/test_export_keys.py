# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The surrogate keys of an exported history: each version a clone added has its own (KERNEL-SPEC-2 section 8.8).

The rows a continued history gains are its inserts. They go by start, entity, then version, and the one
at place ``p`` takes the key of row ``N + p``, ``N`` the recorded rows. The place counts every insert
the clone makes, so a version keeps its key in every later export and in the export of a fork.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, List, Tuple

import pytest

from flux_engine.clone import continued_key, export_clone, fork_clone, start_clone, step_clone
from flux_engine.clone import export as export_mod
from flux_engine.clone.plan_lines import key_rule_of
from flux_engine.stages.layout import RunLayout
from flux_engine.stages.verify import verify
from tests.clone._recorded import Recorded, build, key_type, tracked_model
from tests.clone.test_run import _world_of
from tests.clone.test_verify import VARIANTS
from tests.stages._fleet import HISTORY, rows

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
        column, keys = made(pair)
        return column, dict.fromkeys(keys, next(iter(keys.values())))

    monkeypatch.setattr(export_mod, "inserted_keys", repeated)
    report = export_clone(clone, to=tmp_path / "out")
    table = rows(RunLayout.for_state_dir(tmp_path / "out", report.run_id), HISTORY)
    distinct = len({row[KEY] for row in table})
    assert distinct < len(table)
    result = verify(held.bundle, run_id=report.run_id, state_dir=tmp_path / "out")
    assert result.exit_code == 1
    assert f"{HISTORY} key ({KEY}): unique {distinct} of {len(table)}" in result.stderr
