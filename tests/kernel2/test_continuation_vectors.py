# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""A history's continuation held to ``kernel2-continuation-vectors.json`` (KERNEL-SPEC-2 section 8.8).

The vector file pins what section 8.8 says in numbers: the ``continue`` path's key label, key, counter
and blocks at positions 0, 1, 2, 3 and 256; the state at ``G`` of every entity of four chosen
histories that has not ended; and, under chosen rules, each entity's remaining life and first steps,
with the uniforms they were drawn from; then the uncut lags and the record times of the events those
steps make, each held to the first unit after ``G`` in the date column's unit, and one case where an earlier
record binds a later one. The histories are laid out by the
reference of ``test_history_vectors`` (chains, ends, reasons and tracked levels, written from
``tests/kernel2/reference.py`` and never from the engine), and the steps by
``tests/clone/_reference.py``. The first test fails until the file matches them. Regenerate it with::

    python -m tests.kernel2.test_continuation_vectors

The rest of the module asks the engine for each of them.
"""

from __future__ import annotations

import json
import sys
from functools import lru_cache
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import pytest

from flux_engine.clone import (
    ContinuationBlock,
    ContinuationStats,
    ContinuedHistory,
    EntityAtHorizon,
    continuation_for,
    continue_entity,
    continued_events,
    event_stream,
    horizon_state,
    read_continuation_block,
)
from flux_engine.core import kernel2
from flux_engine.core.seedtree import key_label
from flux_engine.generator.history import tracked_spec
from flux_engine.generator.paths import CONTINUE_PATH_SHAPE, continue_path
from flux_engine.seam.contract import LogicalKind
from flux_engine.seam.history import Histogram
from flux_engine.seam.projections import EventsEntry
from tests.clone import _reference as ref
from tests.kernel2 import reference as k2
from tests.kernel2 import test_history_vectors as th

pytestmark = pytest.mark.unit

VECTORS = Path(__file__).resolve().parents[1] / "vectors"
FILE = VECTORS / "kernel2-continuation-vectors.json"
REGENERATE = "python -m tests.kernel2.test_continuation_vectors"

#: The root, the simulation and the emit are those of ``kernel2-history-vectors.json``: ``continue`` is
#: a literal no path of it has after the emit, so every address is new under the same root.
SIM, EXPOSE, ROOT = th.SIM, th.EXPOSE, th.ROOT
EVENTS = "membership_change"
STEPS = 6
POSITIONS = (0, 1, 2, 3, 256)

LENGTH = {"bins": ["30", "120", "400"], "binWeights": ["0.6", "0.4"]}
#: A lag whose draws run to a year: a later event often records before an earlier one would.
LAG = {"bins": ["0", "1", "30", "400"], "binWeights": ["0.4", "0.3", "0.3"]}

#: ``tier`` of the history vectors has two levels, so a move of it draws no choice; three levels make
#: the draw at position 257 decide the level it moves to.
TIER: Dict[str, Any] = {
    "column": "tier",
    "initial": None,
    "transitions": {
        "low": {"mid": "0.5", "high": "0.5"},
        "mid": {"low": "0.6", "high": "0.4"},
        "high": {"low": "0.3", "mid": "0.7"},
    },
    "levels": {"low": "0.5", "mid": "0.3", "high": "0.2"},
}
_BASE: Dict[str, Any] = {
    **th.CASES[3],
    "tracked": [th.CASES[3]["tracked"][0], TIER],
    "entities": 16,
    "rows": 56,
    "length": LENGTH,
    "countRule": "fit",
}
CASES: Tuple[Dict[str, Any], ...] = (
    {**_BASE, "name": "(a) finalVersion, plan and tier tracked with reasons, DATE"},
    {
        **_BASE,
        "name": "(b) closeLast, plan and tier tracked with reasons, TIMESTAMP",
        "kind": "TIMESTAMP",
        "until": "2025-12-31T00:00:00Z",
        "end": {"mode": "closeLast", "share": "0.5", "column": None, "value": None},
    },
    {
        **_BASE,
        "name": "(c) finalVersion in the tracked column, and a share of changes that move none, DATE",
        "tracked": _BASE["tracked"][:1],
        "end": {"mode": "finalVersion", "share": "0.5", "column": "plan", "value": "gone"},
        "reasons": None,
        "untracked": "0.6",
    },
    {
        **_BASE,
        "name": "(d) closeLast under dayBefore, length closed above, DATE",
        "chain": "dayBefore",
        "openEnd": "9999-12-31",
        "length": {**LENGTH, "closed": "upper"},
        "end": {"mode": "closeLast", "share": "0.5", "column": None, "value": None},
    },
)

#: A lag of exactly zero days, drawn all the same: a record then falls where the rule puts it.
NO_LAG = {"bins": ["0", "1", "2"], "binWeights": ["1", "0"]}

#: Each continuation: a name, the case, the rule (a block entry without its emit), the lag if events
#: are drawn and the type of the events' date column (the chain's own when it is ``None``).
CONTINUATIONS: Tuple[Tuple[Any, ...], ...] = (
    ("length, inside the table and past the last edge", 0, None, LAG),
    (
        "a histogram dwell with an open weight",
        0,
        {"dwell": {"bins": ["10", "40", "300"], "binWeights": ["0.5", "0.4"], "open": "0.1"}},
        None,
    ),
    (
        "an exponential dwell with an open share and a hazard for every level",
        0,
        {"dwell": {"mean": "80", "open": "0.2"}, "end": {"hazardPerYear": "0.7"}},
        LAG,
    ),
    (
        "a family of dwells by plan",
        0,
        {
            "dwell": {
                "given": "plan",
                "states": {
                    "basic": {"mean": "30"},
                    "pro": {"bins": ["5", "60", "200"], "binWeights": ["0.6", "0.4"]},
                },
            }
        },
        None,
    ),
    (
        "a hazard by plan under finalVersion",
        0,
        {"end": {"given": "plan", "states": {"basic": "2", "pro": "0.5"}, "otherwise": "0.1"}},
        LAG,
    ),
    (
        "a hazard by tier under closeLast, a family of dwells by tier",
        1,
        {
            "dwell": {
                "given": "tier",
                "states": {
                    "low": {"mean": "50"},
                    "high": {"bins": ["5", "100"], "binWeights": ["1"]},
                },
                "otherwise": {"mean": "200"},
            },
            "end": {"given": "tier", "states": {"low": "1.5", "high": "0.2"}, "otherwise": "0.3"},
        },
        LAG,
    ),
    (
        "a hazard so high that an end draws zero units and lasts one",
        0,
        {"end": {"hazardPerYear": "400"}},
        None,
    ),
    (
        "a share of changes that move no tracked column, with a flat hazard",
        2,
        {"end": {"hazardPerYear": "0.6"}},
        LAG,
    ),
    (
        "a histogram dwell closed above with an open weight, past its last bin",
        0,
        {
            "dwell": {
                "bins": ["5", "40", "120"],
                "binWeights": ["0.6", "0.4"],
                "closed": "upper",
                "open": "0.3",
            }
        },
        LAG,
    ),
    (
        "an end at the instant of a change: the end wins",
        0,
        {"dwell": {"bins": ["1", "2"], "binWeights": ["1"]}, "end": {"hazardPerYear": "400"}},
        NO_LAG,
    ),
    (
        "closeLast under dayBefore: a d the day before the end, held to the day after G",
        3,
        {"end": {"hazardPerYear": "400"}},
        NO_LAG,
    ),
    (
        "closeLast under dayBefore with lags, a length closed above",
        3,
        {"end": {"hazardPerYear": "1.5"}},
        LAG,
    ),
    (
        "a TIMESTAMP chain with a DATE date column: records in days, none on or before G's day",
        1,
        {"end": {"hazardPerYear": "400"}},
        NO_LAG,
        "DATE",
    ),
    (
        "a TIMESTAMP chain with a DATE date column and lags",
        1,
        {"end": {"hazardPerYear": "2"}},
        LAG,
        "DATE",
    ),
)


def _text(value: int) -> str:
    return str(value)


def _spec(case: Dict[str, Any], vector: Dict[str, Any]) -> Dict[str, Any]:
    """The history as ``tests/clone/_reference.py`` reads it, from the case and its reference layout."""
    return {
        "kind": case["kind"],
        "until": vector["untilUnits"],
        "length": case["length"],
        "tracked": [
            {"column": held["column"], "transitions": held["transitions"]}
            for held in case["tracked"]
        ],
        "reasons": case["reasons"],
        "untracked": case.get("untracked"),
        "end": case["end"],
        "chain": case["chain"],
    }


def _states(case: Dict[str, Any], vector: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Every entity that has not ended, as genesis leaves it at ``G``: its open version, start and levels."""
    counts, starts, until = vector["versionCounts"], vector["firstStarts"], vector["untilUnits"]
    flagged = vector["ended"]["ended"]
    reasons = th._reference_reasons(case, counts, flagged) if case["tracked"] else None
    found = []
    for entity in range(case["entities"]):
        if entity in flagged:
            continue
        chain = th._chain_vector(case, entity, counts[entity], starts[entity], until, False)
        version = counts[entity] - 1
        levels: List[str] = []
        if reasons is not None:
            levels = th._reference_states(
                case,
                entity,
                counts[entity],
                False,
                reasons["changeOffsets"][entity],
                reasons["columnOfChange"],
            )["states"][-1]
        found.append(
            {
                "entity": entity,
                "version": version,
                "start": chain["starts"][version],
                "levels": levels,
            }
        )
    return found


def _uniforms(entity: int, version: int, tracked: int) -> Dict[str, str]:
    """The uniform53 at positions 1, 2, 3 and ``256 + c`` of ``(entity, version)``'s ``continue`` path."""
    places = (1, 2, 3, *(256 + c for c in range(tracked)))
    return {
        str(place): _text(ref.draw(ROOT, SIM, EXPOSE, entity, version, place)) for place in places
    }


def _continuation_vector(
    name: str,
    case: Dict[str, Any],
    rule: Optional[Dict[str, Any]],
    lag: Optional[Dict[str, Any]],
    date_kind: Optional[str] = None,
) -> Dict[str, Any]:
    vector = th._case_vector(case)
    spec = _spec(case, vector)
    held = ref.Reference(ROOT, SIM, EXPOSE, spec, rule)
    entities = []
    for state in _states(case, vector):
        age = vector["untilUnits"] - state["start"]
        life, past = held.remaining_life(state["entity"], state["version"], state["levels"], age)
        steps = held.steps(state, STEPS)
        entities.append(
            {
                **state,
                "age": age,
                "endAtChange": held.end_ties(state, age),
                "life": {
                    "uniform53": _text(
                        ref.draw(ROOT, SIM, EXPOSE, state["entity"], state["version"], 0)
                    ),
                    "remaining": life,
                    "pastLastEdge": past,
                },
                "steps": [
                    {
                        **step,
                        "uniform53": _uniforms(
                            step["entity"], step["version"], len(case["tracked"])
                        ),
                    }
                    for step in steps
                ],
            }
        )
    found: Dict[str, Any] = {
        "name": name,
        "history": case["name"],
        "kind": case["kind"],
        "horizon": vector["untilUnits"],
        "rule": rule,
        "entities": entities,
    }
    if lag is not None:
        found["lag"] = lag
        found["dateKind"] = date_kind or case["kind"]
        found["firstRecord"] = ref.first_record(
            vector["untilUnits"], case["kind"], found["dateKind"]
        )
        found["events"] = _events(case, spec, held, lag, entities, found["dateKind"])
    return found


def _event_of(spec: Dict[str, Any], step: Dict[str, Any]) -> Tuple[str, int, int, int]:
    """``(op, ordinal, about, instant)`` of the event a step makes (``c`` is never made after ``G``)."""
    if step["kind"] in ("change", "untracked"):
        return "u", step["version"], step["version"], step["start"]
    if step["kind"] == "end_close":
        # The d closes the last version, about that version, its lag one ordinal past it.
        back = 1 if spec["chain"] == "dayBefore" else 0
        return "d", step["version"] + 1, step["version"], step["start"] - back
    return "d", step["version"], step["version"], step["start"]


def _events(
    case: Dict[str, Any],
    spec: Dict[str, Any],
    held: "ref.Reference",
    lag: Dict[str, Any],
    entities: List[Dict[str, Any]],
    date_kind: str,
) -> List[Dict[str, Any]]:
    found = []
    first = ref.first_record(spec["until"], case["kind"], date_kind)
    for entity in entities:
        previous = first
        for step in entity["steps"]:
            op, ordinal, about, instant = _event_of(spec, step)
            delay = ref.lag(ROOT, SIM, EVENTS, entity["entity"], ordinal, lag, date_kind)
            moment = ref.convert(instant, case["kind"], date_kind)
            (record,) = ref.record_times([moment], [delay], previous)
            found.append(
                {
                    "entity": entity["entity"],
                    "version": ordinal,
                    "about": about,
                    "op": op,
                    "instant": instant,
                    "moment": moment,
                    "lag": delay,
                    "uniform53": _text(ref.draw(ROOT, SIM, EVENTS, entity["entity"], ordinal, 0)),
                    "previousRecord": previous,
                    "record": record,
                    "bound": moment + delay < previous,
                }
            )
            previous = record
    return found


def _path_vectors() -> Dict[str, Any]:
    path = continue_path(SIM, EXPOSE, 41, 6)
    shape = th._path_vector("continue", path, (5, 6), False)
    key = th._stream_key(path, (5, 6))
    blocks = []
    for position in POSITIONS:
        counter = (41, 6, position, 0)
        words = k2.philox_block(counter, key)
        blocks.append(
            {
                "position": position,
                "counter": [format(word, "016x") for word in counter],
                "block": [format(word, "016x") for word in words],
                "uniform53": _text(k2.uniform53(words[0])),
            }
        )
    events_path = continue_path(SIM, EVENTS, 41, 7)
    return {
        "shape": shape,
        "blocks": blocks,
        "eventsShape": th._path_vector("continue (an events emit)", events_path, (5, 6), False),
    }


def continuation_vectors() -> Dict[str, Any]:
    return {
        "description": (
            "KERNEL-SPEC-2 section 8.8's continuation of a history past its horizon: the continue "
            "path's key label, key, counter and blocks at positions 0, 1, 2, 3 and 256, under a "
            "history's emit and under an events emit; for four chosen histories, the state at G of "
            "every entity that has not ended and, under chosen rules, each entity's remaining life "
            "and first steps with the uniforms they are drawn from (length inside the table and past "
            "its last edge, a histogram dwell, an exponential dwell with an open share, a family of "
            "dwells, a hazard by level under finalVersion and under closeLast); and the uncut lags "
            "and record times of the events those steps make, each record held to the first unit "
            "after G in the date column's unit and to the entity's previous record, with the cases "
            "where one binds; and an end at the instant of a change, closeLast under dayBefore, a "
            "histogram dwell and a length closed above, and a TIMESTAMP chain with a DATE date column. The "
            "histories are laid out by "
            "tests/kernel2/test_history_vectors.py's reference and the steps by "
            "tests/clone/_reference.py, from tests/kernel2/reference.py, never typed; keys and "
            "words are hex, uniforms are decimal strings, other integers decimal."
        ),
        "regenerate": REGENERATE,
        "seam": th.SEAM.hex(),
        "seed": str(th.SEED),
        "root": ROOT.hex(),
        "yearDays": "365.2425",
        "path": _path_vectors(),
        "histories": [{"name": case["name"], **_summary(case)} for case in CASES],
        "continuations": [
            _continuation_vector(name, CASES[index], rule, lag, *date)
            for name, index, rule, lag, *date in CONTINUATIONS
        ],
    }


def _summary(case: Dict[str, Any]) -> Dict[str, Any]:
    """What the engine needs of a history to lay it out again: the declared case, less what the reference derives."""
    return {key: case[key] for key in case if key != "name"}


def _render(vectors: Dict[str, Any]) -> str:
    return json.dumps(vectors, indent=2) + "\n"


# ---------------------------------------------------------------------------
# The engine held to the file
# ---------------------------------------------------------------------------

STORED: Dict[str, Any] = (
    json.loads(FILE.read_text(encoding="utf-8")) if FILE.exists() else continuation_vectors()
)


def test_the_vector_file_is_current() -> None:
    assert FILE.read_text(encoding="utf-8") == _render(continuation_vectors()), f"run {REGENERATE}"


def test_the_root_is_the_history_vectors_root() -> None:
    assert STORED["root"] == th.STORED["root"] and STORED["seam"] == th.STORED["seam"]


def test_the_continue_path_has_its_vector_key_label_key_counter_and_blocks() -> None:
    root = th._root()
    for name, path in (
        ("shape", continue_path(SIM, EXPOSE, 41, 6)),
        ("eventsShape", continue_path(SIM, EVENTS, 41, 7)),
    ):
        vector = STORED["path"][name]
        assert tuple(vector["path"]) == path
        label, ordinals = key_label(path, CONTINUE_PATH_SHAPE)
        assert label.hex() == vector["keyLabel"] and list(ordinals) == vector["ordinals"]
        counter = tuple(int(word, 16) for word in vector["counter"])
        assert counter == (*ordinals, 0, 0)
        key = kernel2.key_of(root.domain + b"\x00" + root.digest + b"\x00" + label)
        assert [format(word, "016x") for word in kernel2.philox_block(counter, key)] == vector[
            "block"
        ]
        assert key[0].to_bytes(8, "big").hex() == vector["key"][:16]
    label, ordinals = key_label(continue_path(SIM, EXPOSE, 41, 6), CONTINUE_PATH_SHAPE)
    key = kernel2.key_of(root.domain + b"\x00" + root.digest + b"\x00" + label)
    assert [block["position"] for block in STORED["path"]["blocks"]] == list(POSITIONS)
    for block in STORED["path"]["blocks"]:
        counter = tuple(int(word, 16) for word in block["counter"])
        assert counter == (41, 6, block["position"], 0)
        words = kernel2.philox_block(counter, key)
        assert [format(word, "016x") for word in words] == block["block"]
        assert words[0] >> 11 == int(block["uniform53"])


def test_the_continue_path_has_a_key_label_of_its_own() -> None:
    labels = {vector["keyLabel"] for vector in th.STORED["paths"]}
    labels |= {
        vector["keyLabel"] for vector in (STORED["path"]["shape"], STORED["path"]["eventsShape"])
    }
    # Each shape of the history vectors has one, the continue path has one more, and a path of the
    # same shape under another emit shares the shape's literals but not its names.
    assert len(labels) == len(th.SHAPES) + 2
    assert STORED["path"]["shape"]["keyLabel"] != STORED["path"]["eventsShape"]["keyLabel"]
    assert all(
        "continue" not in bytes.fromhex(vector["keyLabel"]).decode()
        for vector in th.STORED["paths"]
    )
    again = key_label(continue_path(SIM, EXPOSE, 1, 2), CONTINUE_PATH_SHAPE)
    other = key_label(continue_path(SIM, EXPOSE, 3, 4), CONTINUE_PATH_SHAPE)
    assert again[0] == other[0] and again[1] != other[1]


@lru_cache(maxsize=None)
def _history(name: str) -> Tuple[Dict[str, Any], Any, Any, Any]:
    """The case, its entry, its layout and its tracked columns' draws, as the engine builds them."""
    case = next(case for case in CASES if case["name"] == name)
    vector = th._case_vector(case)
    entry = th._entry(case)
    plan = th._planned(vector)
    specs = [
        tracked_spec(th._tracked_of(held), th._levels_of(held["levels"]))
        for held in case["tracked"]
    ]
    return case, entry, plan, specs


def _engine(continuation: Dict[str, Any]) -> Tuple[Any, Any, List[Any]]:
    case, entry, plan, specs = _history(continuation["history"])
    rule: Optional[ContinuedHistory] = None
    block = ContinuationBlock(histories=())
    if continuation["rule"] is not None:
        block = read_continuation_block(
            {"histories": [{"emit": EXPOSE, **continuation["rule"]}]},
            histories=[entry],
            where="vectors",
        )
        rule = block.rule_for(EXPOSE)
    kind = LogicalKind.DATE if case["kind"] == "DATE" else LogicalKind.TIMESTAMP
    cont = continuation_for(
        th._root(), SIM, EXPOSE, entry, kind=kind, specs=specs, rule=rule, block=block.digest()
    )
    return cont, plan, specs


@pytest.fixture(autouse=True)
def fresh(monkeypatch: pytest.MonkeyPatch) -> None:
    from flux_engine.generator import history

    monkeypatch.setattr(history, "_PLANS", {})
    monkeypatch.setattr(history, "_OUTERS", {})


@pytest.mark.parametrize("continuation", STORED["continuations"], ids=lambda found: found["name"])
def test_the_state_at_the_horizon_is_the_vectors(continuation: Dict[str, Any]) -> None:
    cont, plan, _specs = _engine(continuation)
    assert cont.horizon == continuation["horizon"]
    stored = {found["entity"]: found for found in continuation["entities"]}
    for entity in range(plan.entities):
        found = horizon_state(cont, plan, entity)
        if entity not in stored:
            assert found is None and plan.has_ended(entity)
            continue
        assert found is not None
        expected = stored[entity]
        assert (found.version, found.start, list(found.levels)) == (
            expected["version"],
            expected["start"],
            expected["levels"],
        )
        assert cont.horizon - found.start == expected["age"]


@pytest.mark.parametrize("continuation", STORED["continuations"], ids=lambda found: found["name"])
def test_the_remaining_lives_the_steps_and_their_uniforms_are_the_vectors(
    continuation: Dict[str, Any],
) -> None:
    cont, plan, specs = _engine(continuation)
    for expected in continuation["entities"]:
        state = EntityAtHorizon(
            expected["entity"], expected["version"], expected["start"], tuple(expected["levels"])
        )
        life = expected["life"]
        assert cont.draw(state.entity, state.version, 0) == int(life["uniform53"])
        stats = ContinuationStats()
        found = cont.remaining_life(
            state.entity, state.version, state.levels, expected["age"], stats
        )
        assert found == life["remaining"] and bool(stats.past_last_edge) == life["pastLastEdge"]
        if expected["endAtChange"]:
            # An end at the instant of a change wins: the first step is the end, not the change.
            first = next(continue_entity(cont, state))
            assert first.kind in ("end_close", "end_final")
            assert first.start == cont.horizon + life["remaining"]
        steps = []
        for step in continue_entity(cont, state):
            steps.append(step)
            if len(steps) == len(expected["steps"]):
                break
        assert len(steps) == len(expected["steps"])
        for step, stored in zip(steps, expected["steps"], strict=True):
            assert {
                "entity": step.entity,
                "version": step.version,
                "start": step.start,
                "levels": list(step.levels),
                "reason": step.reason,
                "kind": step.kind,
            } == {
                key: stored[key]
                for key in ("entity", "version", "start", "levels", "reason", "kind")
            }
            for position, value in stored["uniform53"].items():
                assert cont.draw(step.entity, step.version, int(position)) == int(value)


@pytest.mark.parametrize(
    "continuation",
    [found for found in STORED["continuations"] if "events" in found],
    ids=lambda found: found["name"],
)
def test_the_lags_and_the_record_times_are_the_vectors(continuation: Dict[str, Any]) -> None:
    cont, _plan, _specs = _engine(continuation)
    lag = continuation["lag"]
    entry = EventsEntry(
        emit=EVENTS,
        of=EXPOSE,
        date="recorded_at",
        lag=Histogram(tuple(lag["bins"]), tuple(lag["binWeights"])),
    )
    date_kind = LogicalKind.DATE if continuation["dateKind"] == "DATE" else LogicalKind.TIMESTAMP
    stream = event_stream(cont, entry, date_kind=date_kind)
    assert stream.first_record == continuation["firstRecord"]
    stored = continuation["events"]
    for expected in continuation["entities"]:
        state = EntityAtHorizon(
            expected["entity"], expected["version"], expected["start"], tuple(expected["levels"])
        )
        steps = []
        for step in continue_entity(cont, state):
            steps.append(step)
            if len(steps) == len(expected["steps"]):
                break
        events = list(continued_events(stream, state, steps))
        mine = [event for event in stored if event["entity"] == state.entity]
        # The events from the entity's steps are the stored ones: version, subject, op, instant, lag and record.
        assert [(e.version, e.about, e.op, e.instant, e.lag, e.record) for e in events] == [
            (v["version"], v["about"], v["op"], v["instant"], v["lag"], v["record"]) for v in mine
        ]
        for event, vector in zip(events, mine, strict=True):
            assert k2.uniform53(
                k2.philox_block(
                    (event.entity, event.version, 0, 0),
                    th._stream_key(continue_path(SIM, EVENTS, event.entity, event.version), (5, 6)),
                )[0]
            ) == int(vector["uniform53"])


def test_the_vectors_hold_a_version_inside_the_table_and_one_past_its_last_edge() -> None:
    first = STORED["continuations"][0]
    flags = {found["life"]["pastLastEdge"] for found in first["entities"]}
    assert flags == {True, False}
    for found in first["entities"]:
        if found["life"]["pastLastEdge"]:
            assert found["age"] + 1 > 400
        else:
            assert found["life"]["remaining"] >= 1


def test_the_vectors_hold_each_kind_of_dwell_and_each_kind_of_step() -> None:
    kinds = {
        step["kind"]
        for continuation in STORED["continuations"]
        for entity in continuation["entities"]
        for step in entity["steps"]
    }
    assert kinds == {"change", "untracked", "end_close", "end_final"}
    rules = [found["rule"] or {} for found in STORED["continuations"]]
    dwells = [rule.get("dwell", {}) for rule in rules]
    assert any("open" in dwell and "mean" in dwell for dwell in dwells)
    assert any("open" in dwell and "bins" in dwell for dwell in dwells)
    assert any("given" in dwell for dwell in dwells)
    assert any("given" in rule.get("end", {}) for rule in rules)
    opens = [
        entity["life"]["remaining"] is None
        for continuation in STORED["continuations"]
        for entity in continuation["entities"]
    ]
    assert any(opens)


def test_the_vectors_hold_a_record_that_an_earlier_record_binds() -> None:
    events = [
        event
        for continuation in STORED["continuations"]
        for event in continuation.get("events", [])
    ]
    assert events
    bound = [event for event in events if event["bound"]]
    assert bound
    for event in bound:
        assert event["record"] == event["previousRecord"]
    for event in events:
        assert event["record"] >= event["previousRecord"]
        assert event["record"] >= event["moment"] + event["lag"] or event["bound"]


def _named(fragment: str) -> Dict[str, Any]:
    return next(found for found in STORED["continuations"] if fragment in found["name"])


def test_every_record_of_the_vectors_falls_after_the_horizon_in_the_date_columns_unit() -> None:
    seen = 0
    for continuation in STORED["continuations"]:
        for event in continuation.get("events", []):
            assert event["record"] >= continuation["firstRecord"] > 0
            seen += 1
    assert seen > 100
    first = _named("a TIMESTAMP chain with a DATE date column: records")
    assert first["dateKind"] == "DATE" and first["kind"] == "TIMESTAMP"
    assert first["firstRecord"] == first["horizon"] // ref.DAY_MS + 1


def test_the_vectors_hold_an_end_that_falls_at_the_instant_of_a_change_and_wins() -> None:
    held = _named("an end at the instant of a change")
    ties = [found for found in held["entities"] if found["endAtChange"]]
    assert len(ties) >= 3
    for found in ties:
        assert found["steps"][0]["kind"] in ("end_close", "end_final")
        assert found["steps"][0]["start"] == held["horizon"] + found["life"]["remaining"]


def test_the_vectors_hold_a_day_before_d_whose_record_is_held_to_the_day_after_the_horizon() -> (
    None
):
    held = _named("closeLast under dayBefore: a d the day before the end")
    seen = 0
    for event in held["events"]:
        if event["op"] == "d":
            assert event["instant"] == next(
                step["start"] - 1
                for found in held["entities"]
                for step in found["steps"]
                if found["entity"] == event["entity"] and step["kind"] == "end_close"
            )
            if event["instant"] == held["horizon"]:
                # The end is a day after G, the d the day before it, on G, and recorded after G.
                assert event["moment"] == held["horizon"] and event["lag"] == 0
                assert event["record"] == held["horizon"] + 1 and event["bound"]
                seen += 1
    assert seen > 0


def test_the_vectors_hold_bins_closed_above_in_a_length_and_in_a_dwell() -> None:
    assert any(
        found["history"].startswith("(d)") and found["horizon"] for found in STORED["continuations"]
    )
    assert STORED["histories"][3]["length"]["closed"] == "upper"
    held = _named("a histogram dwell closed above")
    assert held["rule"]["dwell"]["closed"] == "upper" and "open" in held["rule"]["dwell"]
    flags = {found["life"]["pastLastEdge"] for found in held["entities"]}
    assert flags == {True, False}
    # Past the last bin a version takes the uncut draw, its open weight included.
    assert any(
        found["life"]["pastLastEdge"] and found["life"]["remaining"] is None
        for found in held["entities"]
    )
    assert any(
        found["life"]["pastLastEdge"] and found["life"]["remaining"] is not None
        for found in held["entities"]
    )


if __name__ == "__main__":  # pragma: no cover - regenerates the vector file
    FILE.write_text(_render(continuation_vectors()), encoding="utf-8")
    sys.stdout.write(f"wrote {FILE}\n")
