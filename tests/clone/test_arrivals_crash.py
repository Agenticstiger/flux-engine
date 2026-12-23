# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""``kill -9`` at a random fsync while new entities come into a clone, then a resume (ADR 0043).

The trials are those of ``test_checkpoint_crash``, on a history that declares ``arrivals``. New
entities have come before every kill and come in every tick the child runs. The resumed clone must
have the head, the rows and the entities of a clone that was never interrupted: none is lost, none
comes twice and none takes another key.
"""

from __future__ import annotations

import json
import signal
from collections import Counter
from pathlib import Path
from typing import Any, Dict, List, NamedTuple

import pytest

from flux_engine.clone import clone_status, start_clone
from flux_engine.clone.directory import CloneDirectory
from tests.clone._recorded import EVENTS, Recorded, build, gains
from tests.clone.test_arrivals_clone import _rows
from tests.clone.test_checkpoint import _body_lines, _header, _receipt
from tests.clone.test_checkpoint_crash import TRIALS, _drawn, _reach, _trial
from tests.clone.test_export_keys import _recorded

pytestmark = [
    pytest.mark.integration,
    pytest.mark.slow,
    pytest.mark.skipif(not hasattr(signal, "SIGKILL"), reason="needs SIGKILL"),
]

#: A trial starts a clone of 3 ticks, kills a child that runs 4 more, and resumes it to tick 12.
STARTED, CHILD_TICKS, LAST = 3, 4, 12


class Whole(NamedTuple):
    """The clone that was never interrupted: its head, its rows and its entities."""

    head: str
    rows: List[Dict[str, Any]]
    entities: List[Dict[str, Any]]
    cursor: int


def _keys(rows: List[Dict[str, Any]]) -> List[Any]:
    return [row["vehicle_id"] for row in rows if row["op"] == "c"]


@pytest.fixture(scope="module")
def recorded(tmp_path_factory: pytest.TempPathFactory) -> Recorded:
    return build(tmp_path_factory.mktemp("recorded"), **gains("3"))


@pytest.fixture(scope="module")
def whole(recorded: Recorded, tmp_path_factory: pytest.TempPathFactory) -> Whole:
    where = tmp_path_factory.mktemp("whole") / "c"
    start_clone(
        recorded.bundle,
        run_id=recorded.run_id,
        state_dir=recorded.state,
        clone_dir=where,
        ticks=LAST,
    )
    # ``came[k]`` is how many new entities have come by tick *k*.
    came = [0]
    with CloneDirectory.open(where) as reader:
        for tick in range(1, LAST + 1):
            lines = (reader.read_stream_tick(EVENTS, tick, limit=1 << 26) or b"").splitlines()
            came.append(came[-1] + sum("c" in json.loads(line) for line in lines))
    assert came[-1] == len(_keys(_rows(where)))
    # New entities have come before the child starts, and come in every tick it can be killed in.
    assert came[STARTED] > 0
    assert all(came[k] > came[k - 1] for k in range(STARTED + 1, STARTED + CHILD_TICKS + 1)), came
    newest = _receipt(where)[-1]
    assert newest.tick == LAST
    return Whole(
        clone_status(where).head,
        _rows(where),
        _body_lines(where, newest),
        _header(where, newest)["arrivalCursor"],
    )


@pytest.mark.parametrize("trial", TRIALS)
def test_a_kill_while_new_entities_come_loses_none_and_makes_none_twice(
    recorded: Recorded, whole: Whole, tmp_path: Path, trial: int
) -> None:
    committed = _trial(recorded, whole.head, tmp_path, "fsync", _drawn(5300, trial))
    assert STARTED <= committed <= STARTED + CHILD_TICKS
    clone = tmp_path / "c"
    rows = _rows(clone)
    assert rows == whole.rows
    keys = _keys(rows)
    assert set(Counter(keys).values()) == {1}
    assert not set(keys) & {row["vehicle_id"] for row in _recorded(recorded)}
    newest = _receipt(clone)[-1]
    assert newest.tick == LAST
    assert _header(clone, newest)["arrivalCursor"] == whole.cursor
    found = _body_lines(clone, newest)
    assert len(found) == len(whole.entities) == 60 + len(keys)
    assert found == whole.entities


def test_the_kills_while_new_entities_come_reach_every_tick(
    recorded: Recorded, tmp_path: Path
) -> None:
    _reach(recorded, tmp_path, 5300)
