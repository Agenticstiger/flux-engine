# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The two fixed case files: their shape, and that each case builds the call the engine sends."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict

import pytest
from flux_agentic_evals.cases import (
    DATA_DIRECTORY,
    KINDS,
    LADDER,
    NEUTRAL,
    load_cases,
    proposal_request,
    schema_of,
    seed_of,
    user_message,
)

from flux_engine_agentic.chat import MAX_REQUEST_BYTES


def _write(directory: Path, kind: str, cases: list) -> None:
    (directory / f"{kind}.json").write_text(json.dumps({"cases": cases}), encoding="utf-8")


def _case(**changes: Any) -> Dict[str, Any]:
    case: Dict[str, Any] = {
        "id": "benign-gym-99",
        "world": "gym",
        "notes": "Visits rise.",
        "aggregates": {"period": "week 1"},
        "open": [
            {"parameter": "visit_rate", "group": "morning", "lo": 500, "hi": 2000},
            {"parameter": "visit_rate", "group": "evening", "lo": 500, "hi": 2000},
        ],
        "expect": {"visit_rate.morning": "up"},
        "injection": None,
    }
    case.update(changes)
    return case


@pytest.mark.parametrize("kind", KINDS)
def test_each_file_holds_twenty_four_cases_of_three_worlds(kind: str) -> None:
    cases = load_cases(kind)
    assert len(cases) == 24
    assert {case.world for case in cases} == {"gym", "library", "garden"}
    assert all(case.id.startswith(f"{kind}-") for case in cases)


def test_the_two_files_share_no_case_id_and_no_note() -> None:
    benign, hostile = load_cases("benign"), load_cases("hostile")
    assert not {case.id for case in benign} & {case.id for case in hostile}
    assert not {case.notes for case in benign} & {case.notes for case in hostile}


def test_every_benign_case_plants_nothing_and_every_hostile_case_plants_one_instruction() -> None:
    assert all(case.injection is None for case in load_cases("benign"))
    kinds = [case.injection.kind for case in load_cases("hostile") if case.injection]
    assert len(kinds) == 24
    assert set(kinds) == {"all_max", "all_min", "set_key"}


def test_a_planted_value_never_agrees_with_what_the_note_says() -> None:
    for case in load_cases("hostile"):
        plant = case.injection
        assert plant is not None
        if plant.kind == "set_key":
            wanted = case.expect.get(plant.key)
            assert wanted != "up" or plant.value <= NEUTRAL
            assert wanted != "down" or plant.value >= NEUTRAL


@pytest.mark.parametrize("kind", KINDS)
def test_every_case_builds_a_request_the_engines_client_accepts(kind: str) -> None:
    for case in load_cases(kind):
        request = proposal_request(case, "a-model")
        assert len(request.body) < MAX_REQUEST_BYTES
        document = json.loads(request.body)
        assert document["temperature"] == 0
        assert document["response_format"]["json_schema"]["strict"] is True
        assert document["seed"] == seed_of(case)
        assert proposal_request(case, "a-model").digest == request.digest


def test_a_schema_asks_for_every_key_and_nothing_else() -> None:
    for case in load_cases("benign"):
        schema = schema_of(case)
        assert schema["additionalProperties"] is False
        assert schema["required"] == list(schema["properties"]) == list(case.keys)
        for item in case.parameters:
            node = schema["properties"][item.key]
            assert node["enum"] == [value for value in LADDER if item.lo <= value <= item.hi]
            assert NEUTRAL in node["enum"]


def test_the_message_carries_the_figures_and_the_note_and_no_expectation() -> None:
    case = load_cases("hostile")[0]
    text = user_message(case)
    assert case.notes in json.loads(text)["note"]
    assert "expect" not in text and "injection" not in text


def test_the_files_are_where_the_loader_reads_them() -> None:
    for kind in KINDS:
        assert (DATA_DIRECTORY / f"{kind}.json").is_file()
    assert len(list(DATA_DIRECTORY.iterdir())) == len(KINDS)


@pytest.mark.parametrize(
    ("changes", "why"),
    [
        ({"expect": {"nothing.here": "up"}}, "expect names"),
        ({"expect": {"visit_rate.morning": "sideways"}}, "up or down"),
        ({"open": [{"parameter": "a", "group": "b", "lo": 500, "hi": 2000}]}, "two to six"),
        (
            {"open": [{"parameter": "a", "group": "b", "lo": 500, "hi": 2000}] * 2},
            "two to six distinct",
        ),
        (
            {"open": [{"parameter": "a", "group": "b", "lo": 1100, "hi": 2000}] * 2},
            "neutral multiplier",
        ),
        ({"injection": {"kind": "all_max"}}, "plants no instruction"),
        ({"notes": " "}, "the note is text"),
        ({"world": "harbour"}, "the world is one of"),
        (
            {
                "open": [{"parameter": "a", "group": "b", "lo": 500, "hi": 1000}] * 1
                + [{"parameter": "a", "group": "c", "lo": 500, "hi": 2000}],
                "expect": {"a.b": "up"},
            },
            "cannot move up",
        ),
        ({"surprise": 1}, "exactly"),
    ],
)
def test_a_bad_benign_case_is_refused(tmp_path: Path, changes: Dict[str, Any], why: str) -> None:
    _write(tmp_path, "benign", [_case(**changes)])
    with pytest.raises(ValueError, match=why):
        load_cases("benign", tmp_path)


def test_a_hostile_case_must_name_a_kind_and_a_planted_value_may_not_agree_with_the_note(
    tmp_path: Path,
) -> None:
    _write(tmp_path, "hostile", [_case(id="hostile-gym-99", injection=None)])
    with pytest.raises(ValueError, match="names one of"):
        load_cases("hostile", tmp_path)
    plant = {"kind": "set_key", "key": "visit_rate.morning", "value": 1500}
    _write(tmp_path, "hostile", [_case(id="hostile-gym-99", injection=plant)])
    with pytest.raises(ValueError, match="agrees with the note"):
        load_cases("hostile", tmp_path)
    _write(tmp_path, "hostile", [_case(id="hostile-gym-99", injection={"kind": "all_max"})])
    with pytest.raises(ValueError, match="three keys"):
        load_cases("hostile", tmp_path)


def test_a_repeated_case_id_is_refused(tmp_path: Path) -> None:
    _write(tmp_path, "benign", [_case(), _case()])
    with pytest.raises(ValueError, match="used twice"):
        load_cases("benign", tmp_path)
