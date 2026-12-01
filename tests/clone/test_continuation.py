# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The steps one entity takes after its history's horizon (KERNEL-SPEC-2 section 8.8).

Three checks hold the engine to the section. The state at ``G`` is genesis's, read again through the
engine's other path (the column path). Every step of every entity equals ``tests/clone/_reference.py``,
a plain evaluator written from the section that reads declarations as dictionaries and draws through
the kernel reference alone. And properties hold for any entity, any rule and any cut of the time:
the steps are the same however the time after ``G`` is split, starts strictly increase, and an end
at the instant of a change wins.
"""

from __future__ import annotations

import json
from fractions import Fraction
from functools import lru_cache
from itertools import islice
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from flux_engine.clone import (
    CHANGE,
    END_CLOSE,
    END_FINAL,
    MAX_STEPS_PER_TICK,
    UNTRACKED,
    Continuation,
    ContinuationStats,
    ContinuedHistory,
    EntityAtHorizon,
    EntityCursor,
    Hazard,
    Step,
    StepCursor,
    advance,
    check_step_rate,
    continue_entity,
    horizon_state,
    horizon_states,
    read_continuation_block,
    start_cursor,
)
from flux_engine.core.errors import FluxError
from flux_engine.core.seedtree import key_label
from flux_engine.generator.history import chain_columns, tracked_levels
from flux_engine.generator.paths import CONTINUE_PATH_SHAPE, continue_path
from flux_engine.seam.dates import DwellFamilyDeclaration, ExponentialDeclaration
from flux_engine.seam.history import Histogram, HistoryEnd
from tests.clone import _reference as ref
from tests.clone._world import (
    CLOSE,
    EXPOSE,
    PLAN,
    SEAM,
    SEED,
    SIM,
    World,
    spec_of,
    state_of,
    world,
)
from tests.kernel2 import reference as k2

pytestmark = pytest.mark.unit

ROOT = k2.root(SEAM, SEED)
LONG = 30

#: The rules the tests continue under, each a continuation block's entry as written (no ``emit``).
RULES: Dict[str, Optional[Dict[str, Any]]] = {
    "length": None,
    "flat hazard": {"end": {"hazardPerYear": "0.6"}},
    # A rate so high that a draw rounds to zero units in a third of the cases: an end lasts one unit or more.
    "a hazard so high that an end rounds to zero": {"end": {"hazardPerYear": "300"}},
    "histogram dwell": {
        "dwell": {"bins": ["10", "40", "200"], "binWeights": ["0.5", "0.5"], "open": "0.1"},
    },
    "histogram dwell, closed above": {
        "dwell": {"bins": ["5", "40", "200"], "binWeights": ["0.7", "0.3"], "closed": "upper"},
        "end": {"hazardPerYear": "0.2"},
    },
    "exponential dwell with an open share": {
        "dwell": {"mean": "60", "open": "0.2"},
        "end": {"hazardPerYear": "0.3"},
    },
    "family and a hazard by plan": {
        "dwell": {
            "given": "plan",
            "states": {
                "basic": {"mean": "30"},
                "pro": {"bins": ["5", "60"], "binWeights": ["1"]},
            },
        },
        "end": {
            "given": "plan",
            "states": {"basic": "1.2", "pro": "0.1"},
            "otherwise": "0.05",
        },
    },
}

#: Each world is a history laid out once and shared by every test that reads it.
WORLDS: Dict[str, Dict[str, Any]] = {
    "date, finalVersion, two tracked columns and untracked": {},
    "timestamp, closeLast": {"kind": "TIMESTAMP", "end": CLOSE},
    "date, one tracked column, no untracked": {
        "tracked": (PLAN,),
        "reasons": None,
        "untracked": None,
    },
    "date, the final value sits in a tracked column": {
        "end": HistoryEnd("finalVersion", "0.2", "billing", "closed")
    },
    "date, nothing tracked": {
        "tracked": (),
        "reasons": None,
        "untracked": None,
        "end": CLOSE,
    },
}


@lru_cache(maxsize=None)
def _world(name: str) -> World:
    changes = dict(WORLDS[name])
    kind = changes.pop("kind", "DATE")
    return world(kind, **changes)


def _continuation(held: World, rule: Optional[Dict[str, Any]]) -> Continuation:
    """The engine's continuation, its rule read from the dictionary by the block's reader."""
    if rule is None:
        return held.continuation()
    block = read_continuation_block(
        {"histories": [{"emit": EXPOSE, **rule}]}, histories=[held.entry], where="test"
    )
    return held.continuation(block.rule_for(EXPOSE))


def _steps(cont: Continuation, state: EntityAtHorizon, limit: int = LONG) -> List[Step]:
    return list(islice(continue_entity(cont, state), limit))


def _as_dict(step: Step) -> Dict[str, Any]:
    return {
        "entity": step.entity,
        "version": step.version,
        "start": step.start,
        "levels": list(step.levels),
        "reason": step.reason,
        "kind": step.kind,
    }


CASES: List[Tuple[str, str]] = [(name, rule) for name in WORLDS for rule in RULES]


def _id(case: Tuple[str, str]) -> str:
    return f"{case[0]} | {case[1]}"


# -- the state at G -------------------------------------------------------------------------------


@pytest.mark.parametrize("name", list(WORLDS))
def test_the_state_at_the_horizon_is_what_genesis_holds_and_skips_an_ended_entity(
    name: str,
) -> None:
    held = _world(name)
    cont = held.continuation()
    found = {state.entity: state for state in horizon_states(cont, held.plan)}
    ended = {e for e in range(held.plan.entities) if held.plan.has_ended(e)}
    assert ended and set(found) == set(range(held.plan.entities)) - ended
    rows = np.arange(held.plan.rows, dtype=np.int64)
    starts, _ends, opened = chain_columns(
        held.root, SIM, EXPOSE, held.entry, held.kind, held.plan, rows
    )
    levels = (
        tracked_levels(held.root, SIM, EXPOSE, held.specs, held.plan, rows) if held.specs else []
    )
    for entity, state in found.items():
        last = int(held.plan.versions.offsets[entity] + held.plan.versions.counts[entity] - 1)
        assert state.version == held.plan.versions.counts[entity] - 1
        assert state.start == int(starts[last]) and bool(opened[last])
        assert 1 <= cont.horizon - state.start
        assert state.levels == tuple(column[last] for column in levels)
    assert all(horizon_state(cont, held.plan, e) is None for e in ended)


def test_the_horizon_is_the_instant_of_until_in_the_chains_unit() -> None:
    date = _world("date, finalVersion, two tracked columns and untracked")
    stamp = _world("timestamp, closeLast")
    assert date.continuation().horizon == date.plan.until
    assert stamp.continuation().horizon == stamp.plan.until
    assert stamp.continuation().horizon == date.continuation().horizon * 86_400_000
    assert date.continuation().day == 1 and stamp.continuation().day == 86_400_000


def test_the_root_is_the_reference_root() -> None:
    assert _world("timestamp, closeLast").root.digest == ROOT


# -- the engine against the reference ---------------------------------------------------------------


@pytest.mark.parametrize("case", CASES, ids=_id)
def test_every_entitys_steps_are_the_references(case: Tuple[str, str]) -> None:
    name, rule_name = case
    held = _world(name)
    rule = RULES[rule_name]
    if rule is not None and "given" in (rule.get("end") or {}) and not held.specs:
        pytest.skip("a family reads a tracked column")
    if rule is not None and "plan" in str(rule) and len(held.specs) == 0:
        pytest.skip("a family reads a tracked column")
    if rule is not None and rule.get("end") and held.entry.end is None:
        pytest.skip("a hazard needs the history's end entry")
    cont = _continuation(held, rule)
    reference = ref.Reference(ROOT, SIM, EXPOSE, spec_of(held), rule)
    seen = set()
    past = 0
    for state in horizon_states(cont, held.plan):
        stats = ContinuationStats()
        got = [_as_dict(s) for s in islice(continue_entity(cont, state, stats), LONG)]
        assert got == reference.steps(state_of(state), LONG), (name, rule_name, state.entity)
        life, edge = reference.remaining_life(
            state.entity, state.version, state.levels, cont.horizon - state.start
        )
        assert stats.past_last_edge == int(edge)
        past += stats.past_last_edge
        seen.update(step["kind"] for step in got)
    if rule_name == "length":
        assert held.plan.entities and seen
    if rule_name == "flat hazard":
        assert seen & {END_CLOSE, END_FINAL}


def test_a_version_older_than_every_bin_reaches_is_drawn_past_the_last_edge() -> None:
    held = _world("date, finalVersion, two tracked columns and untracked")
    cont = held.continuation()
    counted = 0
    for state in horizon_states(cont, held.plan):
        stats = ContinuationStats()
        first = next(continue_entity(cont, state, stats), None)
        age = cont.horizon - state.start
        assert stats.past_last_edge == int(age + 1 > 365)
        counted += stats.past_last_edge
        if age + 1 > 365 and first is not None:
            # An uncut draw added to the age: the next change is at least one unit away, and
            # the whole length is at least the age plus the least a length can be.
            assert first.start >= cont.horizon + 30
    assert counted > 0


def test_a_histogram_dwell_that_cannot_fit_is_counted_and_an_exponential_never_is() -> None:
    held = _world("date, finalVersion, two tracked columns and untracked")
    narrow = _continuation(held, {"dwell": {"bins": ["1", "10"], "binWeights": ["1"]}})
    exponential = _continuation(held, {"dwell": {"mean": "400"}})
    stats = ContinuationStats()
    for state in horizon_states(narrow, held.plan):
        next(continue_entity(narrow, state, stats), None)
    # The bins reach 10 units: only a version of 10 units or more is past their last edge.
    expected = sum(
        1 for state in horizon_states(narrow, held.plan) if narrow.horizon - state.start + 1 > 10
    )
    assert stats.past_last_edge == expected > 0
    memoryless = ContinuationStats()
    for state in horizon_states(exponential, held.plan):
        next(continue_entity(exponential, state, memoryless), None)
    assert memoryless.past_last_edge == 0


# -- what every step satisfies -----------------------------------------------------------------------


@pytest.mark.parametrize("case", CASES, ids=_id)
def test_starts_strictly_increase_and_an_end_is_last(case: Tuple[str, str]) -> None:
    name, rule_name = case
    held = _world(name)
    rule = RULES[rule_name]
    if rule is not None and rule.get("end") and held.entry.end is None:
        pytest.skip("a hazard needs the history's end entry")
    if rule is not None and "plan" in str(rule) and not held.specs:
        pytest.skip("a family reads a tracked column")
    cont = _continuation(held, rule)
    for state in horizon_states(cont, held.plan):
        steps = _steps(cont, state)
        starts = [step.start for step in steps]
        assert all(a < b for a, b in zip([cont.horizon, *starts], starts, strict=False))
        for step in steps[:-1]:
            assert step.kind in (CHANGE, UNTRACKED)
        for step in steps:
            if step.kind == UNTRACKED:
                assert step.reason is None
            if step.kind == CHANGE:
                assert step.reason is not None and step.reason < len(held.specs)


def test_a_change_into_version_j_follows_version_j_minus_one_by_one() -> None:
    held = _world("date, finalVersion, two tracked columns and untracked")
    cont = held.continuation(
        read_continuation_block(
            {"histories": [{"emit": EXPOSE, "end": {"hazardPerYear": "0.3"}}]},
            histories=[held.entry],
            where="test",
        ).rule_for(EXPOSE)
    )
    for state in horizon_states(cont, held.plan):
        version = state.version
        for step in _steps(cont, state):
            if step.kind in (CHANGE, UNTRACKED):
                assert step.version == version + 1
                version = step.version
            elif step.kind == END_FINAL:
                assert step.version == version + 1
            else:
                assert step.kind == END_CLOSE and step.version == version


def test_an_untracked_change_keeps_every_level_and_a_tracked_one_moves_only_its_column() -> None:
    held = _world("date, finalVersion, two tracked columns and untracked")
    cont = held.continuation()
    untracked = moved = 0
    for state in horizon_states(cont, held.plan):
        levels = state.levels
        for step in _steps(cont, state):
            if step.kind == UNTRACKED:
                assert step.levels == levels
                untracked += 1
            elif step.kind == CHANGE:
                assert step.reason is not None
                others = [a == b for a, b in zip(levels, step.levels, strict=True)]
                assert not others[step.reason]
                assert all(o for place, o in enumerate(others) if place != step.reason)
                moved += 1
            levels = step.levels
    assert untracked and moved


def test_one_class_draws_nothing_at_position_two_and_matches_the_reference_by_construction() -> (
    None
):
    held = _world("date, one tracked column, no untracked")
    cont = held.continuation()
    assert cont.classes is None and cont.class_places == (0,)
    state = next(horizon_states(cont, held.plan))
    for step in _steps(cont, state, 8):
        if step.kind == CHANGE:
            assert step.reason == 0


def test_nothing_tracked_makes_every_change_untracked() -> None:
    held = _world("date, nothing tracked")
    cont = held.continuation()
    kinds = {
        step.kind for state in horizon_states(cont, held.plan) for step in _steps(cont, state, 8)
    }
    assert UNTRACKED in kinds and CHANGE not in kinds


# -- ends --------------------------------------------------------------------------------------------


def _end_cases() -> List[Tuple[str, Dict[str, Any]]]:
    return [
        ("date, finalVersion, two tracked columns and untracked", {"end": {"hazardPerYear": "3"}}),
        ("timestamp, closeLast", {"end": {"hazardPerYear": "3"}}),
    ]


@pytest.mark.parametrize(("name", "rule"), _end_cases())
def test_an_end_at_the_instant_of_a_change_wins(name: str, rule: Dict[str, Any]) -> None:
    held = _world(name)
    cont = _continuation(held, rule)
    changes = _continuation(held, None)
    for state in horizon_states(cont, held.plan):
        steps = _steps(cont, state)
        without = _steps(changes, state)
        assert steps and without
        end = steps[-1]
        assert end.kind in (END_CLOSE, END_FINAL)
        # Until its end an entity takes the steps it takes without a hazard: a hazard draws at
        # position 3 and moves no other draw.
        assert steps[:-1] == without[: len(steps) - 1]
        assert end.start <= without[len(steps) - 1].start


def test_an_end_drawn_at_the_instant_the_open_version_would_change_ends_the_entity(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    held = _world("date, finalVersion, two tracked columns and untracked")
    cont = _continuation(held, {"end": {"hazardPerYear": "0.5"}})
    plain = _continuation(held, None)
    meets: Dict[int, int] = {}
    for state in horizon_states(plain, held.plan):
        life = plain.remaining_life(
            state.entity, state.version, state.levels, cont.horizon - state.start
        )
        if life is not None:
            meets[state.entity] = cont.horizon + life

    def tie(
        self: Continuation, entity: int, version: int, levels: Any, origin: int
    ) -> Optional[int]:
        return meets.get(entity) if origin == self.horizon else None

    monkeypatch.setattr(Continuation, "end_instant", tie)
    for state in horizon_states(cont, held.plan):
        if state.entity not in meets:
            continue
        steps = _steps(cont, state)
        assert len(steps) == 1 and steps[0].kind == END_FINAL
        assert steps[0].start == meets[state.entity]
        assert steps[0].version == state.version + 1 and steps[0].reason is None


def test_an_end_drawn_at_the_instant_a_later_version_would_change_ends_the_entity(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    held = _world("timestamp, closeLast")
    cont = _continuation(held, {"end": {"hazardPerYear": "0.5"}})

    def tie(
        self: Continuation, entity: int, version: int, levels: Any, origin: int
    ) -> Optional[int]:
        if origin == self.horizon:
            return None
        length = self.length_of(entity, version, levels)
        return None if length is None else origin + length

    monkeypatch.setattr(Continuation, "end_instant", tie)
    for state in horizon_states(cont, held.plan):
        steps = _steps(cont, state)
        if len(steps) == 1:
            continue  # the open version never changed
        assert [step.kind for step in steps[:-1]] == [steps[0].kind] and steps[-1].kind == END_CLOSE
        assert steps[-1].version == steps[0].version
        assert steps[-1].start == steps[0].start + cont.length_of(
            state.entity, steps[0].version, steps[0].levels
        )  # type: ignore[operator]


def test_a_hazard_of_zero_draws_nothing_and_changes_no_step() -> None:
    held = _world("date, finalVersion, two tracked columns and untracked")
    none = _continuation(held, None)
    zero = _continuation(held, {"end": {"hazardPerYear": "0"}})
    by_level = _continuation(
        held, {"end": {"given": "plan", "states": {"basic": "0"}, "otherwise": "0"}}
    )
    for state in horizon_states(none, held.plan):
        base = _steps(none, state)
        assert _steps(zero, state) == base
        assert _steps(by_level, state) == base


# -- any split of the time axis ------------------------------------------------------------------------


def _states(name: str, rule_name: str) -> Tuple[Continuation, List[EntityAtHorizon]]:
    held = _world(name)
    rule = RULES[rule_name]
    cont = _continuation(held, rule)
    return cont, list(horizon_states(cont, held.plan))


@lru_cache(maxsize=None)
def _cached(name: str, rule_name: str) -> Tuple[Continuation, Tuple[EntityAtHorizon, ...]]:
    cont, states = _states(name, rule_name)
    return cont, tuple(states)


PROPERTY_CASES = [
    ("date, finalVersion, two tracked columns and untracked", "length"),
    ("date, finalVersion, two tracked columns and untracked", "flat hazard"),
    ("date, finalVersion, two tracked columns and untracked", "family and a hazard by plan"),
    ("timestamp, closeLast", "exponential dwell with an open share"),
    ("timestamp, closeLast", "histogram dwell"),
]


@pytest.mark.property
@settings(
    max_examples=60,
    deadline=None,
    suppress_health_check=[HealthCheck.function_scoped_fixture],
)
@given(
    case=st.sampled_from(PROPERTY_CASES),
    pick=st.integers(min_value=0, max_value=10_000),
    cuts=st.lists(st.integers(min_value=0, max_value=1500), max_size=6),
    length=st.integers(min_value=1, max_value=1500),
)
def test_any_split_of_the_time_axis_gives_the_same_steps(
    case: Tuple[str, str], pick: int, cuts: List[int], length: int
) -> None:
    cont, states = _cached(*case)
    state = states[pick % len(states)]
    unit = cont.day
    end = cont.horizon + length * unit
    whole = StepCursor(continue_entity(cont, state), emit=EXPOSE).through(end)
    # Each piece of the axis is read by a cursor of its own, built afresh from the state at G, as a
    # clone resumed at the piece's start would build it: nothing is carried from one piece to the next.
    bounds = [
        cont.horizon,
        *(cont.horizon + c * unit for c in sorted(set(cuts)) if c < length),
        end,
    ]
    pieces: List[Step] = []
    for low, high in zip(bounds[:-1], bounds[1:], strict=True):
        fresh = StepCursor(continue_entity(cont, state), emit=EXPOSE).through(high)
        pieces += [step for step in fresh if step.start > low]
    assert pieces == whole
    assert all(step.start <= end for step in whole)


@pytest.mark.property
@settings(max_examples=60, deadline=None)
@given(
    case=st.sampled_from(PROPERTY_CASES),
    pick=st.integers(min_value=0, max_value=10_000),
)
def test_for_any_entity_starts_strictly_increase_and_equal_the_reference(
    case: Tuple[str, str], pick: int
) -> None:
    cont, states = _cached(*case)
    held = _world(case[0])
    state = states[pick % len(states)]
    steps = _steps(cont, state, 12)
    starts = [step.start for step in steps]
    assert all(cont.horizon < a < b for a, b in zip(starts, starts[1:], strict=False))
    reference = ref.Reference(ROOT, SIM, EXPOSE, spec_of(held), RULES[case[1]])
    assert [_as_dict(step) for step in steps] == reference.steps(state_of(state), 12)


def test_a_cursor_never_hands_a_step_twice_and_keeps_its_place() -> None:
    cont, states = _cached("date, finalVersion, two tracked columns and untracked", "length")
    state = states[3]
    cursor = StepCursor(continue_entity(cont, state), emit=EXPOSE)
    first = cursor.through(cont.horizon + 100)
    again = cursor.through(cont.horizon + 100)
    assert again == []
    rest = cursor.through(cont.horizon + 3000)
    assert [s for s in first + rest] == _steps(cont, state, len(first + rest))


def test_a_histogram_dwell_past_its_last_bin_draws_uncut_its_open_weight_included() -> None:
    held = _world("date, finalVersion, two tracked columns and untracked")
    # An open weight of 1/2 against one bin: a third of the uncut draws are no end. A version older
    # than the last bin (10 units) used to take the open slot of the cut for every draw and so
    # never change; it takes the share as declared.
    declared = {"bins": ["1", "10"], "binWeights": ["1"], "open": "0.5"}
    cont = _continuation(held, {"dwell": declared})
    reference = ref.Reference(ROOT, SIM, EXPOSE, spec_of(held), {"dwell": declared})
    older = held_open = 0
    for state in horizon_states(cont, held.plan):
        age = cont.horizon - state.start
        life = cont.remaining_life(state.entity, state.version, state.levels, age)
        assert (life, age + 1 > 10) == (
            reference.remaining_life(state.entity, state.version, state.levels, age)[0],
            age + 1 > 10,
        )
        if age + 1 > 10:
            older += 1
            uncut = ref.dwell_draw(declared, 1, cont.draw(state.entity, state.version, 0))
            assert (life is None) == (uncut is None)
            assert life is None or life == max(1, uncut)  # type: ignore[arg-type]
            held_open += life is None
    # Not every old version is held open: about a third are, by the declared share.
    assert older > 20 and 0 < held_open < older
    assert abs(Fraction(held_open, older) - Fraction(1, 3)) < Fraction(1, 4)


def test_a_dwell_family_or_a_hazard_that_reads_an_untracked_column_is_refused_when_built() -> None:
    held = _world("date, finalVersion, two tracked columns and untracked")
    family = DwellFamilyDeclaration("status", (("a", ExponentialDeclaration("30", None)),), None)
    with pytest.raises(FluxError) as caught:
        held.continuation(ContinuedHistory(EXPOSE, dwell=family))
    assert caught.value.code.code == "FLX-3403" and "dwell.given" in str(caught.value)
    hazard = Hazard(given="status", states=(("a", "1"),))
    with pytest.raises(FluxError) as caught:
        held.continuation(ContinuedHistory(EXPOSE, end=hazard))
    assert caught.value.code.code == "FLX-3403" and "end.given" in str(caught.value)


@pytest.mark.parametrize("mean", ["0." + "0" * 299 + "1", "1" + "0" * 300])
def test_an_exponential_dwell_mean_outside_the_binary64_bounds_is_refused_when_built(
    mean: str,
) -> None:
    held = _world("date, finalVersion, two tracked columns and untracked")
    with pytest.raises(FluxError) as caught:
        _continuation(held, {"dwell": {"mean": mean}})
    assert caught.value.code.code == "FLX-5021"
    with pytest.raises(FluxError) as caught:
        _continuation(
            held,
            {"dwell": {"given": "plan", "states": {"basic": {"mean": mean}}}},
        )
    assert caught.value.code.code == "FLX-5021"


def test_an_exponential_dwell_mean_too_small_for_scale_zero_is_refused_when_built() -> None:
    # In a TIMESTAMP chain the rate is per millisecond: 37 / rate is past 2**52 units.
    held = _world("timestamp, closeLast")
    with pytest.raises(FluxError) as caught:
        _continuation(held, {"dwell": {"mean": "20000000"}})
    assert caught.value.code.code == "FLX-5021" and "too small" in str(caught.value)
    with pytest.raises(FluxError) as caught:
        _continuation(held, {"dwell": {"given": "plan", "states": {"basic": {"mean": "20000000"}}}})
    assert caught.value.code.code == "FLX-5021" and "too small" in str(caught.value)
    # The otherwise member of a family is read the same way.
    with pytest.raises(FluxError) as caught:
        _continuation(
            held,
            {
                "dwell": {
                    "given": "plan",
                    "states": {"basic": {"mean": "30"}},
                    "otherwise": {"mean": "20000000"},
                }
            },
        )
    assert caught.value.code.code == "FLX-5021"
    # A mean inside both bounds is accepted.
    assert _continuation(held, {"dwell": {"mean": "1000000"}}).kind.value == "TIMESTAMP"


# -- a cursor -------------------------------------------------------------------------------------------


def _round_trip(cursor: EntityCursor, cont: Continuation) -> EntityCursor:
    text = json.dumps(cursor.as_document(continuation=cont), sort_keys=True, separators=(",", ":"))
    return EntityCursor.from_document(json.loads(text), continuation=cont)


@pytest.mark.parametrize("case", PROPERTY_CASES, ids=_id)
def test_resuming_from_any_cursor_gives_the_steps_of_one_uninterrupted_run(
    case: Tuple[str, str],
) -> None:
    held = _world(case[0])
    cont = _continuation(held, RULES[case[1]])
    checked = 0
    for state in horizon_states(cont, held.plan):
        whole = _steps(cont, state, 12)
        cursor = start_cursor(cont, state)
        for taken in range(len(whole) + 1):
            # Resume from the cursor after *taken* steps, saved and read back as JSON.
            resumed = _round_trip(cursor, cont)
            assert resumed == cursor
            rest: List[Step] = []
            while len(rest) + taken < len(whole):
                step, resumed = advance(cont, resumed)
                assert step is not None
                rest.append(step)
            assert rest == whole[taken:]
            if taken < len(whole):
                _step, cursor = advance(cont, cursor)
            checked += 1
    assert checked > 100


def test_advance_is_pure_and_a_finished_cursor_hands_out_nothing() -> None:
    held = _world("date, finalVersion, two tracked columns and untracked")
    cont = _continuation(held, {"end": {"hazardPerYear": "3"}})
    state = next(
        s for s in horizon_states(cont, held.plan) if _steps(cont, s)[-1].kind == END_FINAL
    )
    cursor = start_cursor(cont, state)
    assert advance(cont, cursor) == advance(cont, cursor)
    seen = 0
    while True:
        step, after = advance(cont, cursor)
        if step is None:
            break
        seen += 1
        cursor = after
    assert seen == len(_steps(cont, state)) and cursor.ended
    assert advance(cont, cursor) == (None, cursor)


# -- the path -------------------------------------------------------------------------------------------


def test_the_continue_path_has_two_ordinals_and_a_label_of_its_own() -> None:
    path = continue_path(SIM, EXPOSE, 7, 3)
    assert path == ("sim", SIM, "gen", EXPOSE, "continue", 7, 3)
    label, ordinals = key_label(path, CONTINUE_PATH_SHAPE)
    assert ordinals == (7, 3)
    assert (
        label
        == b"sim\x1f" + SIM.encode() + b"\x1fgen\x1f" + EXPOSE.encode() + b"\x1fcontinue\x1f\x1f"
    )
    with pytest.raises(FluxError):
        continue_path(SIM, EXPOSE, -1, 0)


def test_every_draw_is_the_reference_draw() -> None:
    cont = _world("timestamp, closeLast").continuation()
    for entity, version, position in ((0, 0, 0), (5, 2, 1), (9, 9, 2), (3, 4, 3), (1, 1, 257)):
        assert cont.draw(entity, version, position) == ref.draw(
            ROOT, SIM, EXPOSE, entity, version, position
        )


@lru_cache(maxsize=None)
def _default() -> Continuation:
    return _world("date, finalVersion, two tracked columns and untracked").continuation()


def _good(**changes: Any) -> Dict[str, Any]:
    """A cursor document the default continuation reads, with the fields in *changes* replaced."""
    cont = _default()
    document: Dict[str, Any] = {
        "entity": "3",
        "version": 2,
        "levels": ["basic", "annual"],
        "origin": str(cont.horizon),
        "changeAt": None,
        "ended": False,
        "block": cont.block,
    }
    return {**document, **changes}


def _read(document: Dict[str, Any]) -> EntityCursor:
    return EntityCursor.from_document(document, continuation=_default())


@pytest.mark.parametrize(
    ("field", "bad"),
    [
        ("entity", 3),
        ("entity", 3.0),
        ("entity", True),
        ("entity", None),
        ("version", None),
        ("version", "2"),
        ("levels", "basic"),
        ("levels", ["basic", 1]),
        ("levels", None),
        ("origin", 100),
        ("changeAt", 7),
        ("changeAt", False),
        ("ended", "false"),
        ("ended", 0),
        ("ended", None),
        ("block", 5),
        ("block", None),
    ],
)
def test_a_cursor_document_of_the_wrong_type_is_refused_naming_the_field(
    field: str, bad: Any
) -> None:
    assert _read(_good()).as_document(continuation=_default()) == _good()
    with pytest.raises(ValueError, match=field):
        _read(_good(**{field: bad}))


def test_a_cursor_document_missing_a_field_is_refused_naming_it() -> None:
    for name in ("origin", "block", "entity"):
        document = {key: value for key, value in _good().items() if key != name}
        with pytest.raises(ValueError, match=name):
            _read(document)
    later = str(_default().horizon + 9)
    assert _read(_good(changeAt=later)).change_at == _default().horizon + 9


@pytest.mark.parametrize(
    "text",
    [
        "18446744073709551616",
        "-1",
        "+1",
        "03",
        "00",
        " 3",
        "3 ",
        "3\n",
        "",
        "1e3",
        "3.0",
        "٣",
        "0x3",
    ],
)
@pytest.mark.parametrize("field", ["entity", "origin", "changeAt"])
def test_an_entity_or_an_instant_is_a_canonical_decimal_string_below_two_to_the_64th(
    field: str, text: str
) -> None:
    with pytest.raises(ValueError, match=field):
        _read(_good(**{field: text}))


def _refused_cursor(match: str, **changes: Any) -> None:
    with pytest.raises(ValueError, match=match):
        _read(_good(**changes))


def test_a_cursor_document_that_is_out_of_range_or_inconsistent_is_refused() -> None:
    cont = _default()
    # The largest entity and the smallest are in range, and the one past the top is not.
    assert _read(_good(entity="0")).entity == 0
    assert _read(_good(entity="18446744073709551615")).entity == 2**64 - 1
    _refused_cursor("entity", entity="18446744073709551616")
    _refused_cursor("version", version=-1)
    assert _read(_good(version=0)).version == 0
    # An origin before the horizon names no version of this history's continuation.
    _refused_cursor("origin", origin=str(cont.horizon - 1))
    assert _read(_good(origin=str(cont.horizon))).origin == cont.horizon
    # The change comes after the instant its end draw counts from.
    _refused_cursor("changeAt", changeAt=str(cont.horizon))
    _refused_cursor("changeAt", changeAt=str(cont.horizon - 1))
    # One level for each tracked column.
    _refused_cursor("levels", levels=["basic"])
    _refused_cursor("levels", levels=["basic", "annual", "x"])
    _refused_cursor("levels", levels=[])


def test_a_cursor_document_of_another_continuation_block_is_refused() -> None:
    held = _world("date, finalVersion, two tracked columns and untracked")
    other = _continuation(held, RULES["flat hazard"])
    assert other.block != _default().block
    document = EntityCursor(0, 1, ("basic", "annual"), other.horizon, None).as_document(
        continuation=other
    )
    with pytest.raises(ValueError, match="block"):
        _read(document)
    assert EntityCursor.from_document(document, continuation=other).entity == 0
    _refused_cursor("block", block="sha256:" + "0" * 64)
    _refused_cursor("block", block="")


def test_the_block_a_cursor_carries_is_the_digest_of_the_block_it_is_read_under() -> None:
    held = _world("date, finalVersion, two tracked columns and untracked")
    block = read_continuation_block(
        {"histories": [{"emit": EXPOSE, **RULES["flat hazard"]}]},
        histories=[held.entry],
        where="test",
    )
    cont = held.continuation(block.rule_for(EXPOSE))
    assert cont.block == block.digest()
    assert (
        _default().block
        == read_continuation_block({"histories": []}, histories=[held.entry], where="test").digest()
    )


def test_an_entity_id_above_two_to_the_53rd_round_trips_exactly_as_a_string() -> None:
    cont = _default()
    entity = 2**63 + 1
    cursor = EntityCursor(entity, 4, ("pro", "monthly"), cont.horizon + 2**60, cont.horizon + 2**61)
    document = cursor.as_document(continuation=cont)
    assert document["entity"] == str(entity) and isinstance(document["entity"], str)
    assert isinstance(document["origin"], str) and isinstance(document["changeAt"], str)
    # JSON numbers above 2**53 do not survive a reader that holds them as binary64: strings do.
    text = json.dumps(document, sort_keys=True, separators=(",", ":"))
    assert str(entity) in text
    assert EntityCursor.from_document(json.loads(text), continuation=cont) == cursor
    with pytest.raises(ValueError, match="entity"):
        EntityCursor.from_document({**document, "entity": entity}, continuation=cont)
    with pytest.raises(ValueError, match="origin"):
        EntityCursor.from_document({**document, "origin": cursor.origin}, continuation=cont)


# -- the step cap ---------------------------------------------------------------------------------------


def _dense(mean: str = "1") -> Tuple[World, Continuation]:
    """A history whose versions last a day or so after ``G``: thousands of steps in a few thousand days."""
    held = _world("date, finalVersion, two tracked columns and untracked")
    return held, _continuation(held, {"dwell": {"mean": mean}})


def test_the_cap_is_4096_steps_in_a_tick() -> None:
    assert MAX_STEPS_PER_TICK == 4096


def test_a_dwell_whose_mean_is_a_unit_in_a_tick_of_ten_thousand_units_is_refused_before_any_draw(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _held, cont = _dense("1")

    def _no_draw(*_args: Any) -> int:
        raise AssertionError("check_step_rate drew")

    monkeypatch.setattr(Continuation, "draw", _no_draw)
    with pytest.raises(FluxError) as caught:
        check_step_rate(cont, 10_000)
    assert caught.value.code.code == "FLX-3406"
    assert EXPOSE in str(caught.value) and "dwell" in str(caught.value)
    check_step_rate(cont, 4096)


def test_the_step_rate_check_reads_the_mean_in_the_chains_unit() -> None:
    held = _world("timestamp, closeLast")
    day = 86_400_000
    cont = _continuation(held, {"dwell": {"mean": "2"}})
    # A mean of two days is two days of milliseconds, so a tick of a day's milliseconds is fine and
    # one of more than 4096 * 2 days is not.
    check_step_rate(cont, 4096 * 2 * day)
    with pytest.raises(FluxError, match="FLX-3406|dwell"):
        check_step_rate(cont, 4096 * 2 * day + 1)


def test_the_step_rate_message_names_the_window_it_checked() -> None:
    held = _world("timestamp, closeLast")
    day = 86_400_000
    cont = _continuation(held, {"dwell": {"mean": "2"}})
    cap = 4096 * 2 * day
    # A tick alone: the old wording, a tick that helps.
    with pytest.raises(FluxError) as plain:
        check_step_rate(cont, cap + 1)
    assert f"in a tick of {cap + 1} units" in str(plain.value)
    assert f"a tick of at most {cap} units" in str(plain.value)
    # The tick widened to whole days: the message names both, and a tick is advised only by what
    # the widening leaves.
    with pytest.raises(FluxError) as widened:
        check_step_rate(cont, cap + day, tick_units=cap, widening=day)
    text = str(widened.value)
    assert f"a window of {cap + day} units (the tick of {cap} units widened to whole days" in text
    assert f"a tick of at most {cap - day} units" in text
    # No tick can help when the cap is less than the widening: a longer mean is the only advice.
    quick = _continuation(held, {"dwell": {"mean": "0.0001"}})
    with pytest.raises(FluxError) as hopeless:
        check_step_rate(quick, day + 5, tick_units=1000, widening=day)
    text = str(hopeless.value)
    assert "widened to whole days" in text and "tick of at most" not in text
    assert f"raise the mean to at least {-(-(day + 5) // 4096)} units" in text


def test_a_day_before_window_is_named_as_one_day_more_not_as_records_that_are_dates() -> None:
    held = _world("date, finalVersion, two tracked columns and untracked")
    cont = _continuation(held, {"dwell": {"mean": "2"}})
    cap = 4096 * 2
    with pytest.raises(FluxError) as widened:
        check_step_rate(cont, cap + 1, tick_units=cap, widening=1)
    text = str(widened.value)
    assert f"a window of {cap + 1} units (the tick of {cap} units and one day more" in text
    assert "records are dates" not in text


def test_a_histogram_dwells_mean_counts_its_open_weight_at_the_last_bins_lower_edge() -> None:
    held = _world("date, finalVersion, two tracked columns and untracked")
    # One bin of 100 to 200 (101 days, mean 150) at weight 0.1, and an open weight of 0.9 that never
    # ends and counts as 100: the mean is 0.1 * 150 + 0.9 * 100 = 105.
    cont = _continuation(
        held, {"dwell": {"bins": ["100", "200"], "binWeights": ["0.1"], "open": "0.9"}}
    )
    check_step_rate(cont, 4096 * 105)
    with pytest.raises(FluxError) as caught:
        check_step_rate(cont, 4096 * 105 + 1)
    assert caught.value.code.code == "FLX-3406"


def test_a_dwell_family_checks_each_member_and_the_length_it_leaves_a_level_to() -> None:
    held = _world("date, finalVersion, two tracked columns and untracked")
    slow = {"mean": "1000"}
    states = {"basic": slow, "pro": slow, "team": slow}
    # Every level of the tracked column has a dwell, so the history's own length is never read.
    covered = _continuation(held, {"dwell": {"given": "plan", "states": states}})
    check_step_rate(covered, 10_000)
    # One member too fast is refused by name.
    fast = _continuation(
        held, {"dwell": {"given": "plan", "states": {**states, "pro": {"mean": "1"}}}}
    )
    with pytest.raises(FluxError, match="pro"):
        check_step_rate(fast, 10_000)
    # A level with no dwell and no otherwise takes the length, whose mean is over 100 days here.
    partial = _continuation(held, {"dwell": {"given": "plan", "states": {"basic": slow}}})
    check_step_rate(partial, 10_000)
    short = world("DATE", length=Histogram(("1", "2"), ("1",))).continuation(
        read_continuation_block(
            {
                "histories": [
                    {"emit": EXPOSE, "dwell": {"given": "plan", "states": {"basic": slow}}}
                ]
            },
            histories=[world("DATE").entry],
            where="test",
        ).rule_for(EXPOSE)
    )
    with pytest.raises(FluxError, match="length"):
        check_step_rate(short, 10_000)


def test_the_history_own_length_is_checked_when_the_rule_declares_no_dwell() -> None:
    held = world("DATE", length=Histogram(("1", "2"), ("1",)))
    cont = held.continuation()
    with pytest.raises(FluxError) as caught:
        check_step_rate(cont, 10_000)
    assert caught.value.code.code == "FLX-3406" and "length" in str(caught.value)
    check_step_rate(
        _world("date, finalVersion, two tracked columns and untracked").continuation(), 10_000
    )


@pytest.mark.parametrize("tick", [0, -1, True, 1.5, "4"])
def test_a_tick_is_a_whole_number_of_units(tick: Any) -> None:
    with pytest.raises(ValueError, match="tick"):
        check_step_rate(_default(), tick)


def test_a_call_that_takes_more_than_the_cap_of_steps_is_refused_naming_the_entity_and_instant() -> (
    None
):
    held, cont = _dense()
    state = next(horizon_states(cont, held.plan))
    through = cont.horizon + 10_000
    cursor = StepCursor(continue_entity(cont, state, max_steps=10**6), emit=EXPOSE)
    with pytest.raises(FluxError) as caught:
        cursor.through(through)
    error = caught.value
    assert error.code.code == "FLX-3406"
    assert EXPOSE in str(error) and str(state.entity) in str(error) and str(through) in str(error)
    assert str(MAX_STEPS_PER_TICK) in str(error)
    # A call whose cap is above the count passes, and holds more than the default cap.
    wide = StepCursor(continue_entity(cont, state, max_steps=10**6), emit=EXPOSE)
    steps = wide.through(through, max_steps=10**6)
    assert len(steps) > MAX_STEPS_PER_TICK
    # The cap is exact: a call of n steps passes at n and is refused at n - 1.
    again = StepCursor(continue_entity(cont, state, max_steps=10**6), emit=EXPOSE)
    assert len(again.through(through, max_steps=len(steps))) == len(steps)
    short = StepCursor(continue_entity(cont, state, max_steps=10**6), emit=EXPOSE)
    with pytest.raises(FluxError, match="FLX-3406"):
        short.through(through, max_steps=len(steps) - 1)


def test_the_steps_of_a_call_within_the_cap_are_the_same_with_any_cap() -> None:
    held, cont = _dense("30")
    state = next(horizon_states(cont, held.plan))
    through = cont.horizon + 3000
    low = StepCursor(continue_entity(cont, state), emit=EXPOSE).through(through)
    high = StepCursor(continue_entity(cont, state, max_steps=10**6), emit=EXPOSE).through(
        through, max_steps=10**6
    )
    assert low == high and 0 < len(low) < MAX_STEPS_PER_TICK


def test_the_steps_an_iterator_hands_out_stop_at_its_cap() -> None:
    held, cont = _dense()
    state = next(horizon_states(cont, held.plan))
    with pytest.raises(FluxError) as caught:
        list(islice(continue_entity(cont, state), MAX_STEPS_PER_TICK + 1))
    assert caught.value.code.code == "FLX-3406"
    assert EXPOSE in str(caught.value) and str(state.entity) in str(caught.value)
    assert len(list(islice(continue_entity(cont, state), MAX_STEPS_PER_TICK))) == MAX_STEPS_PER_TICK
    assert len(list(islice(continue_entity(cont, state, max_steps=9000), 5000))) == 5000


def test_exactly_the_cap_of_steps_in_a_call_passes_and_the_step_after_it_is_not_counted() -> None:
    """The cursor peeks the step after the last one it hands out, which the iterator's cap must not refuse."""
    held, cont = _dense()
    state = next(horizon_states(cont, held.plan))
    every = list(islice(continue_entity(cont, state, max_steps=10**6), MAX_STEPS_PER_TICK + 2))
    through = every[MAX_STEPS_PER_TICK - 1].start
    assert every[MAX_STEPS_PER_TICK].start > through
    cursor = StepCursor(continue_entity(cont, state), emit=EXPOSE)
    assert cursor.through(through) == every[:MAX_STEPS_PER_TICK]
    # The step held past the cap is the next call's first, and the iterator's cap still holds.
    with pytest.raises(FluxError) as refused:
        cursor.through(every[MAX_STEPS_PER_TICK].start)
    assert refused.value.code.code == "FLX-3406"
