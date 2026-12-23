# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""An entry that speeds up a dwell, held to the cap on an entity's steps in a tick (``FLX-3406``).

A TIMESTAMP chain with a mean of 0.006 days makes about 167 steps an entity a day. A multiplier of
40 is in the range the Simulation opens, and it would take every entity past 4096 steps in a day. A
tick past the cap is refused whole, so such an entry would stop the clone for good.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, Tuple

import pytest

from flux_engine.clone import clone_status, fork_clone, resume_clone, start_clone, verify_clone
from flux_engine.clone import run as run_module
from flux_engine.clone.entries import ENTRIES_FILE, Entry, append_line
from flux_engine.clone.run import add_entry
from flux_engine.core.errors import FluxError
from tests.clone._recorded import (
    EVENTS,
    HISTORY,
    Recorded,
    build,
    chained,
    timestamp_chain,
)
from tests.clone.test_run import _world_of
from tests.stages._fleet import NAMESPACE

pytestmark = pytest.mark.integration

RATE = f"{HISTORY}.dwell.rate"
DAY_MS = 86_400_000


def _open(document: Dict[str, Any]) -> None:
    document["fluxVersion"] = "0.6.1"
    document["spec"]["clone"] = {"streams": [EVENTS], "open": {RATE: {"times": ["0.1", "40"]}}}


@pytest.fixture(scope="module")
def recorded(tmp_path_factory: pytest.TempPathFactory) -> Recorded:
    chain = timestamp_chain()
    return build(
        tmp_path_factory.mktemp("recorded"),
        block={"histories": [{"emit": HISTORY, "dwell": {"mean": "0.006"}}]},
        contract=chain["contract"],
        simulation=chained(chain["simulation"], _open),
    )


def _start(held: Recorded, where: Path, ticks: int) -> None:
    start_clone(held.bundle, run_id=held.run_id, state_dir=held.state, clone_dir=where, ticks=ticks)


def _largest(where: Path) -> Tuple[int, str]:
    """The largest multiplier the refusal of 40 times names, and the refusal."""
    refused = add_entry(where, RATE, {}, 40_000)
    assert refused.verdict.status == "refused" and refused.verdict.entry is None
    reason = refused.verdict.reason
    return int(reason.rsplit("is ", 1)[1].split()[0]), reason


def test_an_entry_past_the_cap_is_refused_and_the_refusal_names_the_largest(
    recorded: Recorded, tmp_path: Path
) -> None:
    where = tmp_path / "clone"
    _start(recorded, where, 1)
    largest, reason = _largest(where)
    assert "4096 steps in one tick" in reason
    assert not (where / ENTRIES_FILE).exists()
    # 3615 expected steps of a mean of 0.006 days in a window of one day.
    assert largest == 21_690
    assert add_entry(where, RATE, {}, largest + 1).verdict.status == "refused"
    assert add_entry(where, RATE, {}, largest).verdict.status == "accepted"


@pytest.mark.slow
def test_the_largest_entry_the_refusal_names_runs(recorded: Recorded, tmp_path: Path) -> None:
    where = tmp_path / "clone"
    _start(recorded, where, 1)
    add_entry(where, RATE, {}, _largest(where)[0])
    assert resume_clone(where, ticks=2).tick == 3


def test_a_call_is_judged_on_all_it_can_read(recorded: Recorded) -> None:
    # Records are dates: the first call reaches from G to the end of the day the tick ends in, and an
    # entry of tick 1 holds from the second of those two days.
    world = _world_of(recorded)
    cont = world.streams[0].cont
    assert world.spans(cont, 1) == [(0, DAY_MS), (DAY_MS - 1, DAY_MS)]
    assert world.spans(cont, 2) == world.spans(cont, 3) == [(0, DAY_MS)]


def test_a_clone_an_earlier_log_stopped_goes_on_under_a_slower_entry(
    recorded: Recorded, tmp_path: Path
) -> None:
    where = tmp_path / "clone"
    _start(recorded, where, 1)
    # A log written before the step rate of an entry was judged.
    append_line(where / ENTRIES_FILE, Entry(1, 2, "person", RATE, (), 40_000).line())
    for options in ({}, {"from_genesis": True}):
        with pytest.raises(FluxError) as stopped:
            resume_clone(where, ticks=1, **options)
        assert stopped.value.code.code == "FLX-3406"
        assert "clone entry add" in str(stopped.value)
    assert clone_status(where).tick == 1
    freed = add_entry(where, RATE, {}, 1000)
    assert freed.verdict.status == "accepted" and freed.from_tick == 2
    assert resume_clone(where, ticks=1).tick == 2
    assert verify_clone(where).ok


def test_a_fork_from_before_the_entry_frees_a_clone_whose_lag_held_steps_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Steps drawn at the fast rate wait behind a late event, so no later entry can slow them.

    The cap is lowered for the test, to stop the clone after few steps: a day at the fast rate is about
    120, and an event that is late waits four days or five.
    """
    chain = timestamp_chain()

    def late(document: Dict[str, Any]) -> None:
        document["extensions"][NAMESPACE]["events"][0]["lag"] = {
            "bins": ["0", "1", "4", "5"],
            "binWeights": ["0.99", "0", "0.01"],
        }

    held = build(
        tmp_path,
        block={"histories": [{"emit": HISTORY, "dwell": {"mean": "0.1"}}]},
        contract=chain["contract"],
        simulation=chained(chain["simulation"], _open, late),
    )
    where, fork = tmp_path / "clone", tmp_path / "fork"
    _start(held, where, 1)
    monkeypatch.setattr(run_module, "MAX_STEPS_PER_TICK", 200)
    assert add_entry(where, RATE, {}, 12_000).verdict.status == "accepted"
    with pytest.raises(FluxError) as stopped:
        resume_clone(where, ticks=20)
    assert stopped.value.code.code == "FLX-3406" and "clone fork --at" in str(stopped.value)
    reached = clone_status(where).tick
    assert reached >= 2
    assert add_entry(where, RATE, {}, 1000).verdict.status == "accepted"
    with pytest.raises(FluxError) as again:
        resume_clone(where, ticks=1)
    assert again.value.code.code == "FLX-3406" and "clone fork --at" in str(again.value)
    fork_clone(where, clone_dir_new=fork, at=1)
    assert resume_clone(fork, ticks=reached + 2).tick == reached + 3
    assert verify_clone(fork).ok
