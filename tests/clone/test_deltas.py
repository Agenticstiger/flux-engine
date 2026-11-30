# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The deltas a step makes to the versions table, and the rates a hazard may have (KERNEL-SPEC-2 section 8.8)."""

from __future__ import annotations

from functools import lru_cache
from itertools import islice
from typing import Any, Dict

import pytest

from flux_engine.clone import (
    CHANGE,
    CLOSE,
    END_CLOSE,
    END_FINAL,
    INSERT,
    UNTRACKED,
    Step,
    continue_entity,
    horizon_states,
    read_continuation_block,
    version_deltas,
)
from flux_engine.core.errors import FluxError
from flux_engine.seam.history import HistoryEnd
from tests.clone._world import CLOSE as CLOSE_LAST
from tests.clone._world import EXPOSE, World, entry_of, world

pytestmark = pytest.mark.unit


@lru_cache(maxsize=None)
def _world(name: str) -> World:
    return {
        "final": lambda: world("DATE"),
        "close": lambda: world("TIMESTAMP", end=CLOSE_LAST),
        "dayBefore": lambda: world("DATE", chain="dayBefore"),
    }[name]()


def _steps(held: World, hazard: str = "2") -> Any:
    block = read_continuation_block(
        {"histories": [{"emit": EXPOSE, "end": {"hazardPerYear": hazard}}]},
        histories=[held.entry],
        where="test",
    )
    cont = held.continuation(block.rule_for(EXPOSE))
    for state in horizon_states(cont, held.plan):
        yield state, list(islice(continue_entity(cont, state), 25))


def test_a_change_into_version_j_closes_j_minus_one_then_inserts_j() -> None:
    held = _world("final")
    seen = set()
    for _state, steps in _steps(held):
        for step in steps:
            if step.kind not in (CHANGE, UNTRACKED):
                continue
            close, insert = version_deltas(held.entry, step)
            assert (close.action, close.entity, close.version, close.at) == (
                CLOSE,
                step.entity,
                step.version - 1,
                step.start,
            )
            assert (insert.action, insert.version, insert.at) == (INSERT, step.version, step.start)
            assert insert.levels == step.levels and close.levels is None
            seen.add(step.kind)
    assert seen == {CHANGE, UNTRACKED}


def test_a_close_last_end_closes_the_last_version_alone() -> None:
    held = _world("close")
    ends = 0
    for _state, steps in _steps(held):
        for step in steps:
            if step.kind == END_CLOSE:
                (close,) = version_deltas(held.entry, step)
                assert (close.action, close.version, close.at) == (CLOSE, step.version, step.start)
                ends += 1
    assert ends


def test_a_final_version_end_closes_the_last_version_and_inserts_the_final_one() -> None:
    held = _world("final")
    ends = 0
    for _state, steps in _steps(held):
        for step in steps:
            if step.kind == END_FINAL:
                close, insert = version_deltas(held.entry, step)
                assert (close.action, close.version, close.at) == (
                    CLOSE,
                    step.version - 1,
                    step.start,
                )
                assert (insert.action, insert.version, insert.at) == (
                    INSERT,
                    step.version,
                    step.start,
                )
                ends += 1
    assert ends


def test_a_final_version_carries_its_end_columns_value_when_that_column_is_not_tracked() -> None:
    held = _world("final")
    assert "status" not in [tracked.column for tracked in held.entry.tracked]
    ends = 0
    for _state, steps in _steps(held):
        for step in steps:
            if step.kind == END_FINAL:
                assert step.set_values == (("status", "cancelled"),)
                _close, insert = version_deltas(held.entry, step)
                # The tracked levels hold no status; the value to write comes with the insert.
                assert insert.set_values == (("status", "cancelled"),)
                assert insert.levels == step.levels and len(insert.levels) == 2
                ends += 1
            else:
                assert step.set_values == ()
                assert all(delta.set_values == () for delta in version_deltas(held.entry, step))
    assert ends


def test_a_final_version_in_a_tracked_column_names_the_value_too() -> None:
    held = world("DATE", end=HistoryEnd("finalVersion", "0.2", "billing", "closed"))
    ends = 0
    for _state, steps in _steps(held):
        for step in steps:
            if step.kind == END_FINAL:
                assert step.set_values == (("billing", "closed"),) and step.levels[1] == "closed"
                ends += 1
    assert ends


def test_a_day_before_chain_closes_each_version_the_day_before_the_instant() -> None:
    held = _world("dayBefore")
    for _state, steps in _steps(held):
        for step in steps:
            deltas = version_deltas(held.entry, step)
            assert deltas[0].action == CLOSE and deltas[0].at == step.start - 1
            if len(deltas) == 2:
                assert deltas[1].at == step.start


def test_the_deltas_of_every_step_of_an_entity_chain_the_versions_without_a_gap() -> None:
    held = _world("final")
    for state, steps in _steps(held):
        version = state.version
        for step in steps:
            for delta in version_deltas(held.entry, step):
                if delta.action == CLOSE:
                    assert delta.version == version
                else:
                    assert delta.version == version + 1
                    version = delta.version


def test_a_step_of_a_kind_the_note_does_not_name_is_not_a_delta() -> None:
    with pytest.raises(ValueError, match="pause"):
        version_deltas(entry_of(), Step(0, 1, 5, (), None, "pause"))


# -- the rates a hazard may have ----------------------------------------------------------------------------


@pytest.mark.parametrize("hazard", ["1" + "0" * 400, "0." + "0" * 300 + "1"])
def test_a_hazard_whose_rate_binary64_cannot_hold_is_flx_5021_when_the_continuation_is_built(
    hazard: str,
) -> None:
    held = _world("final")
    block = read_continuation_block(
        {"histories": [{"emit": EXPOSE, "end": {"hazardPerYear": hazard}}]},
        histories=[held.entry],
        where="test",
    )
    with pytest.raises(FluxError) as caught:
        held.continuation(block.rule_for(EXPOSE))
    assert caught.value.code.code == "FLX-5021"


def test_a_hazard_by_level_is_checked_for_each_level_it_names() -> None:
    held = _world("final")
    raw: Dict[str, Any] = {
        "given": "plan",
        "states": {"basic": "0.1", "pro": "1" + "0" * 400},
        "otherwise": "0.1",
    }
    block = read_continuation_block(
        {"histories": [{"emit": EXPOSE, "end": raw}]}, histories=[held.entry], where="test"
    )
    with pytest.raises(FluxError) as caught:
        held.continuation(block.rule_for(EXPOSE))
    assert caught.value.code.code == "FLX-5021"
