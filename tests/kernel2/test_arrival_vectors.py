# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The new entities of a continued history held to ``kernel2-arrival-vectors.json`` (KERNEL-SPEC-2 section 8.8).

The file pins the ``arrive`` path (its key label, key, counter and blocks at positions 0, 1, 2 and
256) and, for four rates over the histories of ``kernel2-continuation-vectors.json``, the first
candidates: the uniforms they are drawn from, the milliseconds after ``G``, the start, whether each is
kept, the genesis entity whose parent it takes, its first levels and, for one that is kept, its first
steps. The numbers come from ``tests/clone/_reference.py``, written from the section and never from
the engine. Regenerate the file with::

    python -m tests.kernel2.test_arrival_vectors
"""

from __future__ import annotations

import json
import sys
from decimal import Decimal
from fractions import Fraction
from itertools import islice
from typing import Any, Dict, Tuple

import numpy as np
import pytest

from flux_engine.clone import (
    COUNTER,
    IDENTIFIER,
    ArrivalRate,
    Arrivals,
    KeyRule,
    advance,
    continued_key,
    event_stream,
)
from flux_engine.core import kernel2
from flux_engine.core.rng import uniform53
from flux_engine.core.seedtree import key_label
from flux_engine.generator.paths import ARRIVE_PATH_SHAPE, CellStreams, arrive_path
from flux_engine.generator.relations import IdentifierKey
from flux_engine.seam.history import Histogram
from flux_engine.seam.projections import EventsEntry
from tests.clone import _reference as ref
from tests.kernel2 import reference as k2
from tests.kernel2 import test_continuation_vectors as tc
from tests.kernel2 import test_history_vectors as th

pytestmark = pytest.mark.unit

FILE = tc.VECTORS / "kernel2-arrival-vectors.json"
REGENERATE = "python -m tests.kernel2.test_arrival_vectors"
POSITIONS = (0, 1, 2, 256, 257)
CANDIDATES = 14
STEPS = 3
#: A column of the history's emit that nothing but its own cell decides, drawn at row ``N + m``.
CELL = {"column": "channel", "levels": {"desk": "0.5", "phone": "0.3", "web": "0.2"}}
#: The permutation key and the length of an identifier the natural key could be laid out with.
IDENTIFIER_KEY = bytes(range(32))
IDENTIFIER_LENGTH = 12

WEEK = ["1", "0.8", "0.6", "0.6", "0.9", "0.3", "0.1"]
YEAR = ["0.5", "0.6", "0.7", "0.8", "0.9", "1", "1.25", "1", "0.9", "0.8", "0.7", "0.6"]
#: Office hours on working days, and a tenth of that rate at every other hour.
HOURS = ["1" if day < 5 and 8 <= hour < 18 else "0.1" for day in range(7) for hour in range(24)]

DWELL: Dict[str, Any] = {"dwell": {"mean": "80", "open": "0.2"}, "end": {"hazardPerYear": "0.7"}}
#: Each rate: a name, the history's place in the continuation vectors, the rule and the multiplier.
RATES: Tuple[Tuple[str, int, Dict[str, Any], str], ...] = (
    ("one rate, DATE", 0, {**DWELL, "arrivals": {"perDay": "0.4"}}, "1"),
    (
        "month and dayOfWeek, DATE",
        2,
        {"arrivals": {"perDay": "1.5", "month": YEAR, "dayOfWeek": WEEK}},
        "1",
    ),
    (
        "dayOfWeek and hourOfWeek, TIMESTAMP",
        1,
        {**DWELL, "arrivals": {"perDay": "30", "dayOfWeek": WEEK, "hourOfWeek": HOURS}},
        "1",
    ),
    ("one rate under an envelope 2.5 times it, TIMESTAMP", 1, {"arrivals": {"perDay": "3"}}, "2.5"),
)


def _row_vector(rows: int, entities: int, candidate: int) -> Dict[str, Any]:
    """What is addressed by a candidate's row ``N + m`` and by its place ``E + m``."""
    row, place = rows + candidate, entities + candidate
    path = ("sim", tc.SIM, "gen", tc.EXPOSE, "row", row, CELL["column"])
    cell = k2.philox_block((row, 0, 0, 0), th._stream_key(path, (5,)))[0] >> 11
    weights = {level: Decimal(weight) for level, weight in CELL["levels"].items()}
    image = k2.permute(IDENTIFIER_KEY, 16**IDENTIFIER_LENGTH, place)
    return {
        "row": row,
        "cell": {"uniform53": str(cell), "level": k2.categorical(cell, weights)},
        "place": place,
        "intKey": place + 1,
        "identifier": format(image, f"0{IDENTIFIER_LENGTH}x"),
        "lagUniform53": str(ref.draw(tc.ROOT, tc.SIM, tc.EVENTS, place, 0, 0)),
    }


def _rate_vector(name: str, index: int, rule: Dict[str, Any], multiplier: str) -> Dict[str, Any]:
    case = tc.CASES[index]
    vector = th._case_vector(case)
    held = ref.Reference(tc.ROOT, tc.SIM, tc.EXPOSE, tc._spec(case, vector), rule)
    initial = [th._initial_levels(tracked) for tracked in case["tracked"]]
    through = vector["untilUnits"]
    while len(held.candidates(through, Fraction(multiplier))) < CANDIDATES:
        through += ref.day_of(case["kind"])
    found = []
    for item in held.candidates(through, Fraction(multiplier))[:CANDIDATES]:
        number = item["candidate"]
        uniforms = {
            str(p): str(ref.arrive_draw(tc.ROOT, tc.SIM, tc.EXPOSE, number, p))
            for p in (0, 1, 2, *(256 + c for c in range(len(initial))))
        }
        made: Dict[str, Any] = {
            **item,
            "uniform53": uniforms,
            "parentOfEntity": int(uniforms["2"]) * case["entities"] // ref.TWO_53,
            "levels": held.first_levels(number, initial),
            **_row_vector(case["rows"], case["entities"], number),
        }
        if item["kept"]:
            state = {
                "entity": case["entities"] + number,
                "version": 0,
                "start": item["start"],
                "levels": made["levels"],
                "arrives": True,
            }
            made["steps"] = held.steps(state, STEPS)
        found.append(made)
    return {
        "name": name,
        "history": case["name"],
        "horizon": vector["untilUnits"],
        "entities": case["entities"],
        "rule": rule,
        "multiplier": multiplier,
        "candidates": found,
    }


def _path_vectors() -> Dict[str, Any]:
    path = ("sim", tc.SIM, "gen", tc.EXPOSE, "arrive", 41)
    key = th._stream_key(path, (5,))
    blocks = []
    for position in POSITIONS:
        words = k2.philox_block((41, 0, position, 0), key)
        blocks.append(
            {
                "position": position,
                "counter": [format(word, "016x") for word in (41, 0, position, 0)],
                "block": [format(word, "016x") for word in words],
                "uniform53": str(k2.uniform53(words[0])),
            }
        )
    return {"shape": th._path_vector("arrive", path, (5,), False), "blocks": blocks}


def _edges() -> Dict[str, Any]:
    """The first gap that rounds to 0 at the largest envelope, and the days candidates about a midnight start on."""
    rate, number = Fraction(10**6, ref.DAY_MS), 0
    while ref.exponential_units(uniform := _gap_draw(number), rate) > 0:
        number += 1
    offsets = [1, ref.DAY_MS - 1, ref.DAY_MS, ref.DAY_MS + 1, 2 * ref.DAY_MS]
    return {
        "gap": {"perDay": "1000000", "candidate": number, "uniform53": str(uniform), "gapMs": 1},
        "starts": [
            {"offsetMs": offset, "daysAfterG": ref.start_of(0, offset, ref.DAY_MS)}
            for offset in offsets
        ],
    }


def _gap_draw(candidate: int) -> int:
    return ref.arrive_draw(tc.ROOT, tc.SIM, tc.EXPOSE, candidate, 0)


def arrival_vectors() -> Dict[str, Any]:
    return {
        "description": (
            "KERNEL-SPEC-2 section 8.8's new entities of a continued history: the arrive path's key "
            "label, key, counter and blocks at positions 0, 1, 2, 256 and 257; and, for four rates "
            "over the histories of kernel2-continuation-vectors.json, the first candidates with the "
            "uniforms they are drawn from, their milliseconds after G, the unit they start on, "
            "whether each is kept, the genesis entity whose parent each takes, its first levels and, "
            "for one that is kept, its first steps; and what its row N + m and its place E + m address: a "
            "cell's uniform and level, the INT key and the identifier of the place, and the uniform of the "
            "lag of its first event. Computed by tests/clone/_reference.py from "
            "tests/kernel2/reference.py, never typed; words are hex and uniforms decimal strings."
        ),
        "regenerate": REGENERATE,
        "root": tc.ROOT.hex(),
        "path": _path_vectors(),
        "edges": _edges(),
        "cell": CELL,
        "identifier": {"key": IDENTIFIER_KEY.hex(), "length": IDENTIFIER_LENGTH},
        "rates": [_rate_vector(*rate) for rate in RATES],
    }


def _render(vectors: Dict[str, Any]) -> str:
    return json.dumps(vectors, indent=2) + "\n"


STORED: Dict[str, Any] = (
    json.loads(FILE.read_text(encoding="utf-8")) if FILE.exists() else arrival_vectors()
)


@pytest.fixture(autouse=True)
def fresh(monkeypatch: pytest.MonkeyPatch) -> None:
    from flux_engine.generator import history

    monkeypatch.setattr(history, "_PLANS", {})
    monkeypatch.setattr(history, "_OUTERS", {})


def test_the_vector_file_is_current() -> None:
    assert FILE.read_text(encoding="utf-8") == _render(arrival_vectors()), f"run {REGENERATE}"


def test_the_arrive_path_has_its_vector_key_label_key_counter_and_blocks() -> None:
    root, vector = th._root(), STORED["path"]["shape"]
    path = arrive_path(tc.SIM, tc.EXPOSE, 41)
    assert tuple(vector["path"]) == path
    label, ordinals = key_label(path, ARRIVE_PATH_SHAPE)
    assert label.hex() == vector["keyLabel"]
    # One ordinal, so the counter's second word is 0.
    assert vector["ordinals"] == [41] and tuple(ordinals) == (41, 0)
    key = kernel2.key_of(root.domain + b"\x00" + root.digest + b"\x00" + label)
    assert key[0].to_bytes(8, "big").hex() == vector["key"][:16]
    assert [block["position"] for block in STORED["path"]["blocks"]] == list(POSITIONS)
    for block in STORED["path"]["blocks"]:
        counter = tuple(int(word, 16) for word in block["counter"])
        words = kernel2.philox_block(counter, key)
        assert [format(word, "016x") for word in words] == block["block"]
        assert words[0] >> 11 == int(block["uniform53"])


def test_the_arrive_path_has_a_key_label_of_its_own() -> None:
    others = {vector["keyLabel"] for vector in th.STORED["paths"]}
    others |= {tc.STORED["path"][name]["keyLabel"] for name in ("shape", "eventsShape")}
    assert STORED["path"]["shape"]["keyLabel"] not in others


@pytest.mark.parametrize("rate", STORED["rates"], ids=[rate["name"] for rate in STORED["rates"]])
def test_the_engine_gives_each_candidate_of_the_file(rate: Dict[str, Any]) -> None:
    cont, _plan, _specs = tc._engine({"history": rate["history"], "rule": rate["rule"]})
    assert cont.rule is not None and cont.rule.arrivals is not None
    arrivals = Arrivals(
        cont,
        cont.rule.arrivals,
        entities=rate["entities"],
        multiplier=Fraction(rate["multiplier"]),
    )
    last = rate["candidates"][-1]
    arrivals.draw_through(last["start"])
    day = 1 if cont.day == ref.DAY_MS else ref.DAY_MS
    kept = {held.candidate: held for held in arrivals.accepted}
    for item in rate["candidates"]:
        number = item["candidate"]
        for position, uniform in item["uniform53"].items():
            assert arrivals.draw(number, int(position)) == int(uniform)
        assert arrivals.count_through(rate["horizon"] * day + item["offsetMs"]) >= number + 1
        assert arrivals.count_through(rate["horizon"] * day + item["offsetMs"] - 1) <= number
        assert list(arrivals.levels(number)) == item["levels"]
        assert (number in kept) is item["kept"]
        if not item["kept"]:
            continue
        assert kept[number].start == item["start"]
        cursor, steps = arrivals.cursor(kept[number]), []
        for _ in item["steps"]:
            step, cursor = advance(cont, cursor)
            assert step is not None
            steps.append(
                {
                    "entity": step.entity,
                    "version": step.version,
                    "start": step.start,
                    "levels": list(step.levels),
                    "reason": step.reason,
                    "kind": step.kind,
                }
            )
        assert steps == item["steps"]


def test_a_gap_is_at_least_a_millisecond_and_a_midnight_is_its_own_day() -> None:
    edges, (rate, *_) = STORED["edges"], STORED["rates"]
    cont, _plan, _specs = tc._engine({"history": rate["history"], "rule": rate["rule"]})
    arrivals = Arrivals(cont, ArrivalRate(edges["gap"]["perDay"]), entities=rate["entities"])
    number = edges["gap"]["candidate"]
    assert arrivals.draw(number, 0) == int(edges["gap"]["uniform53"])
    offsets = np.concatenate([chunk for _, chunk in islice(arrivals._draw_chunks(), 6)])
    assert offsets.shape[0] > number > 0
    assert int(offsets[number] - offsets[number - 1]) == edges["gap"]["gapMs"]
    found = arrivals._starts(np.array([item["offsetMs"] for item in edges["starts"]]))
    assert (found - cont.horizon).tolist() == [item["daysAfterG"] for item in edges["starts"]]


@pytest.mark.parametrize("rate", STORED["rates"], ids=[rate["name"] for rate in STORED["rates"]])
def test_the_engine_addresses_each_candidates_row_and_place_as_the_file(
    rate: Dict[str, Any],
) -> None:
    """The parent it takes, a cell at ``N + m``, the natural key at ``E + m`` and its ``c``'s lag."""
    cont, _plan, _specs = tc._engine({"history": rate["history"], "rule": rate["rule"]})
    assert cont.rule is not None and cont.rule.arrivals is not None
    entities = rate["entities"]
    arrivals = Arrivals(cont, cont.rule.arrivals, entities=entities)
    cells = CellStreams(th._root(), tc.SIM, tc.EXPOSE)
    held = STORED["identifier"]
    key = IdentifierKey(bytes.fromhex(held["key"]), held["length"], False, entities, True)
    texts = KeyRule(tc.EXPOSE, IDENTIFIER, ("member",), entities, key)
    numbers = KeyRule(tc.EXPOSE, COUNTER, ("member",), entities)
    lag = Histogram(tuple(tc.LAG["bins"]), tuple(tc.LAG["binWeights"]))
    entry = EventsEntry(emit=tc.EVENTS, of=tc.EXPOSE, date="recorded_at", lag=lag)
    stream = event_stream(cont, entry, date_kind=cont.kind)
    assert stream.table is not None
    for item in rate["candidates"]:
        number = item["candidate"]
        assert arrivals.parent_entity(number) == item["parentOfEntity"]
        drawn = uniform53(cells.stream_at(item["row"], STORED["cell"]["column"]))
        assert drawn == int(item["cell"]["uniform53"])
        assert continued_key(numbers, number) == (item["intKey"],)
        assert continued_key(texts, number) == (item["identifier"],)
        assert stream.lag_of(item["place"], 0) == stream.table.value(int(item["lagUniform53"]))


def test_the_file_holds_a_candidate_that_is_kept_and_one_that_is_not_where_the_rate_varies() -> (
    None
):
    held = {rate["name"]: {item["kept"] for item in rate["candidates"]} for rate in STORED["rates"]}
    assert held["one rate, DATE"] == {True}
    assert all(found == {True, False} for name, found in held.items() if name != "one rate, DATE")


def main() -> int:
    FILE.write_text(_render(arrival_vectors()), encoding="utf-8")
    print(f"wrote {FILE}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
